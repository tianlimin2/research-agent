"""GROBID TEI → ParsedDoc。GROBID 通过 GROBID_URL 访问（docker 起一个即可）。"""
from __future__ import annotations

import os

from lxml import etree

from modules.common import http

from .document import DocBuilder, ParsedDoc, clean_ws, normalize_section

TEI_NS = {"t": "http://www.tei-c.org/ns/1.0"}


def grobid_url() -> str | None:
    return os.environ.get("GROBID_URL")  # 例如 http://localhost:8070


def grobid_available() -> bool:
    url = grobid_url()
    if not url:
        return False
    try:
        return http.get(f"{url}/api/isalive", use_cache=False, max_attempts=1).strip() == b"true"
    except Exception:
        return False


def pdf_to_tei(pdf: bytes) -> bytes:
    return http.post_file(
        f"{grobid_url()}/api/processFulltextDocument",
        "input",
        "paper.pdf",
        pdf,
        form={"consolidateHeader": "1", "segmentSentences": "0"},
    )


def _t(el) -> str:
    if el is None:
        return ""
    # 去掉 <ref> 内的引用编号文字之外保持原样
    return clean_ws("".join(el.itertext()))


def parse_tei(xml: bytes, doi: str, source: str = "grobid") -> ParsedDoc:
    root = etree.fromstring(xml, etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
    x = lambda path, el=root: el.xpath(path, namespaces=TEI_NS)  # noqa: E731
    title = _t(next(iter(x(".//t:teiHeader//t:titleStmt/t:title")), None))
    year = None
    for d in x(".//t:teiHeader//t:publicationStmt/t:date/@when") + x(".//t:sourceDesc//t:imprint/t:date/@when"):
        if d[:4].isdigit():
            year = int(d[:4])
            break
    venue = _t(next(iter(x(".//t:sourceDesc//t:monogr/t:title")), None)) or None

    b = DocBuilder(doi, title=title, year=year, venue=venue, source=source, fulltext_kind="tei", parse_confidence=0.8)
    if title:
        b.start_section("title", "Title")
        b.add_paragraph(title)
    for ab in x(".//t:profileDesc/t:abstract"):
        b.start_section("abstract", "Abstract")
        for p in x(".//t:p", ab) or [ab]:
            b.add_paragraph(_t(p))

    current = "intro"
    for div in x(".//t:text/t:body/t:div"):
        head = _t(next(iter(x("./t:head", div)), None))
        kind = normalize_section(head)
        if kind == "other":
            kind = current
        current = kind
        b.start_section(kind, head)
        for p in x("./t:p", div):
            b.add_paragraph(_t(p), kind)

    figs = x(".//t:text//t:figure")
    if figs:
        b.start_section("caption", "Figures and tables")
        for f in figs:
            label = _t(next(iter(x("./t:head", f)), None))
            desc = _t(next(iter(x("./t:figDesc", f)), None))
            if desc:
                b.add_paragraph(f"{label}. {desc}" if label else desc, "caption")

    doc = b.build()
    for bib in x(".//t:text/t:back//t:listBibl/t:biblStruct"):
        rdoi = next(iter(x(".//t:idno[@type='DOI']", bib)), None)
        rtitle = next(iter(x(".//t:analytic/t:title", bib)), None)
        doc.references.append({"doi": _t(rdoi).lower() or None, "title": _t(rtitle) or None})
    if not doc.has_body():
        doc.flags.append("tei-without-body")
        doc.parse_confidence = 0.4
    return doc
