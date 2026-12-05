"""取一篇文献的「可读全文」，供 agent 做翻译与总结。

为什么不直接读归档的 PDF：出版社与 EuropePMC 的 `pdf=render` 版本常把部分正文段落
渲染成图像，只留下行内的参考文献号与图号在文本层。这种 PDF 抽出来的 Results 可能
几乎是空的，拿去做「全文翻译」会整段漏内容，而且表面上看不出来。

所以优先级是：
  1. JATS / GROBID TEI 解析出的结构化全文（复用研究线的 `modules/parser/fetch`，带磁盘缓存）
  2. 退回 PDF 抽取的文本（并明确告知调用方质量可能有损）

`pdf_section_recall` 逐章节给出「JATS 的句子有多少能在 PDF 文本层里找到」，用来发现
「PDF 丢了正文」这种情况——不能用字符总数比，参考文献列表会把丢掉的正文补平。
"""
from __future__ import annotations

import re
from pathlib import Path

from core.frozen import REPO_ROOT

from . import pdfs

#: 某个正文章节在 PDF 文本层里的句子召回率低于此值时，判定这一节被渲染成了图像
SECTION_RECALL_FLOOR = 0.7
#: 参与检查的正文章节（title/abstract/caption 不算，它们几乎总是完好的）
BODY_SECTIONS = ("intro", "results", "discussion", "conclusion", "methods")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("­", "").replace("‐", "-")).lower()


def section_recall(doc, pdf_text: str) -> dict:
    """逐章节算「JATS 的句子有多少能在 PDF 文本层里找到」。

    不能用字符总数比：出版社 PDF 多出参考文献列表、页眉页脚与作者单位，正好把丢掉的
    正文段落补平。实测某篇 PNAS 的字符总数是结构化全文的 110%，而 Results 丢了 77%。
    """
    pdfn = _norm(pdf_text)
    if not pdfn:
        return {}
    hit: dict[str, list[int]] = {}
    for s in doc.sentences():
        t = _norm(s["text"])
        if len(t) < 40:                       # 太短的句子容易偶然命中，不计入
            continue
        h = hit.setdefault(s["section"], [0, 0])
        h[0] += t[:60] in pdfn
        h[1] += 1
    return {sec: {"found": h[0], "total": h[1], "recall": round(h[0] / h[1], 3)}
            for sec, h in hit.items() if h[1]}


def _parsed(doi: str | None, *, refresh: bool = False, network: bool = True):
    """拿研究线解析好的 ParsedDoc。network=False 时只读磁盘缓存，不打外部接口。"""
    if not doi:
        return None
    from modules.parser.fetch import fetch_document, load_cached

    if not refresh and (cached := load_cached(doi)):
        return cached if cached.has_body() else None
    if not network:
        return None
    try:
        doc = fetch_document({"doi": doi}, refresh=refresh)
    except Exception:
        return None
    return doc if doc.has_body() else None


def cached_body(doi: str | None) -> str:
    """只读缓存的结构化全文，给全文索引用（索引路径不该隐式联网）。"""
    doc = _parsed(doi, network=False)
    return doc.text if doc else ""


def render(doc, item: dict) -> str:
    """ParsedDoc → 按章节分段的 Markdown，供 agent 通读。"""
    out = [f"# {doc.title or item.get('title') or item['citekey']}", ""]
    out += [f"- DOI: {item.get('doi')}",
            f"- 期刊 / 年份: {item.get('journal')} {item.get('year') or ''}".rstrip(),
            f"- 作者: {', '.join(item.get('authors') or []) or '（未取到）'}",
            f"- 解析方式: {doc.fulltext_kind}（置信度 {doc.parse_confidence}）",
            f"- 段落 {len(doc.paragraphs())} 个 / 句子 {len(doc.sentences())} 句", ""]
    if doc.flags:
        out += [f"- 解析标记: {', '.join(doc.flags)}", ""]
    last = None
    for p in doc.paragraphs():
        if p["section"] != last:
            out += ["", f"## {p['section']}", ""]
            last = p["section"]
        out.append(p["text"])
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def out_path(citekey: str) -> Path:
    return REPO_ROOT / "work" / "fulltext" / f"{citekey}.md"


def get(store, key: str, *, refresh: bool = False, out: str | Path | None = None) -> dict:
    """取可读全文并落盘，返回来源与质量信息。"""
    from .library import LitError

    item = store.get_item(key)
    if item is None:
        raise LitError(f"库里没有 {key}")
    warnings: list[str] = []
    doc = _parsed(item.get("doi"), refresh=refresh)
    pdf_p = pdfs.abs_(item.get("pdf"))
    pdf_txt = store.pdf_text(item["citekey"], pdf_p if pdf_p and pdf_p.is_file() else None)

    recall = None
    if doc is not None:
        text, source, kind = render(doc, item), doc.fulltext_kind, doc.fulltext_kind
        recall = section_recall(doc, pdf_txt)
        lost = {sec: r for sec, r in recall.items()
                if sec in BODY_SECTIONS and r["recall"] < SECTION_RECALL_FLOOR}
        if lost:
            detail = "；".join(f"{sec} 只有 {r['found']}/{r['total']} 句（{r['recall']:.0%}）"
                              for sec, r in sorted(lost.items(), key=lambda kv: kv[1]["recall"]))
            warnings.append(
                f"归档 PDF 的文本层缺正文：{detail}。这份 PDF 把部分段落渲染成了图像，"
                f"摘要却完好，扫一眼看不出来。翻译必须用这里给出的 {kind} 全文，不要读 PDF。")
    elif pdf_txt:
        text = (f"# {item.get('title') or item['citekey']}\n\n"
                f"- DOI: {item.get('doi')}\n- 来源: 归档 PDF 抽取（没有可用的 JATS/TEI 全文）\n\n"
                + re.sub(r"\n{3,}", "\n\n", pdf_txt))
        source, kind = "pdf", "pdf"
        warnings.append("没有结构化全文，只能用 PDF 抽取的文本；若正文有缺失请核对原刊页面。")
    else:
        raise LitError(f"{item['citekey']} 既没有结构化全文也没有可读 PDF")

    p = Path(out) if out else out_path(item["citekey"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return {"citekey": item["citekey"], "source": source, "kind": kind, "path": pdfs.rel(p),
            "chars": len(text), "pdf_chars": len(pdf_txt), "pdf_section_recall": recall,
            "sections": _sections(doc) if doc else None, "warnings": warnings}


def _sections(doc) -> dict:
    out: dict = {}
    for s in doc.sentences():
        out[s["section"]] = out.get(s["section"], 0) + 1
    return out
