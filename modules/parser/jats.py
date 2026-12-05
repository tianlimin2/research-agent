"""JATS XML（Europe PMC / PMC OA）→ ParsedDoc。节点边界天然准确，置信度最高。"""
from __future__ import annotations

from lxml import etree

from .document import DocBuilder, ParsedDoc, clean_ws, normalize_section

# 段内这些元素的文字不进入正文（避免把公式标记、脚注编号拼进句子）
_SKIP_INLINE = {"table-wrap", "fig", "disp-formula", "fn", "xref-group"}


def _text(el) -> str:
    if el is None:
        return ""
    parts = []

    def walk(node):
        tag = etree.QName(node).localname if isinstance(node.tag, str) else None
        if tag in _SKIP_INLINE:
            if node.tail:
                parts.append(node.tail)
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
        if node is not el and node.tail:
            parts.append(node.tail)

    walk(el)
    return clean_ws("".join(parts))


def _first(root, xpath: str):
    r = root.xpath(xpath)
    return r[0] if r else None


def parse_jats(xml: bytes, doi: str | None = None, source: str = "europepmc") -> ParsedDoc:
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True)
    root = etree.fromstring(xml, parser)
    # 去命名空间前缀，xpath 写起来更简单
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]

    meta = _first(root, ".//article-meta")
    if doi is None:
        d = _first(root, ".//article-meta/article-id[@pub-id-type='doi']")
        doi = (d.text or "").strip().lower() if d is not None else ""
    title = _text(_first(root, ".//article-meta//article-title"))
    venue = _text(_first(root, ".//journal-meta//journal-title")) or None
    year = None
    for y in root.xpath(".//article-meta/pub-date/year"):
        if (y.text or "").strip().isdigit():
            year = int(y.text.strip())
            break

    b = DocBuilder(doi, title=title, year=year, venue=venue, source=source, fulltext_kind="jats", parse_confidence=0.95)

    if title:
        b.start_section("title", "Title")
        b.add_paragraph(title)

    for abstract in (meta.xpath("./abstract[not(@abstract-type)] | ./abstract[@abstract-type='summary']") if meta is not None else []):
        b.start_section("abstract", "Abstract")
        ps = abstract.xpath(".//p")
        for p in ps or [abstract]:
            b.add_paragraph(_text(p))
        break

    body = _first(root, ".//body")
    if body is not None:
        def walk_sec(sec, inherited: str | None):
            title_el = _first(sec, "./title")
            stitle = _text(title_el)
            kind = normalize_section(stitle, sec.get("sec-type"))
            if kind == "other" and inherited:
                kind = inherited
            b.start_section(kind, stitle)
            for child in sec:
                tag = child.tag if isinstance(child.tag, str) else ""
                if tag == "p":
                    b.add_paragraph(_text(child), kind)
                elif tag == "sec":
                    walk_sec(child, kind)
                    b.start_section(kind, stitle)

        loose = body.xpath("./p")
        if loose:
            b.start_section("intro", "")
            for p in loose:
                b.add_paragraph(_text(p))
        for sec in body.xpath("./sec"):
            walk_sec(sec, None)

    caps = root.xpath(".//fig | .//table-wrap")
    if caps:
        b.start_section("caption", "Figures and tables")
        for c in caps:
            label = _text(_first(c, "./label"))
            cap = _first(c, "./caption")
            txt = _text(cap)
            if txt:
                b.add_paragraph(f"{label}. {txt}" if label else txt, "caption")

    doc = b.build()
    for ref in root.xpath(".//ref-list/ref"):
        rdoi = _first(ref, ".//pub-id[@pub-id-type='doi']")
        doc.references.append(
            {
                "doi": (rdoi.text or "").strip().lower() if rdoi is not None else None,
                "title": _text(_first(ref, ".//article-title")) or None,
            }
        )
    if not doc.has_body():
        doc.flags.append("jats-without-body")
        doc.parse_confidence = 0.6
    return doc
