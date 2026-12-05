"""获取 + 解析：JATS 优先 → GROBID TEI → PyMuPDF 启发式 → 仅摘要。

全文获取边界：只处理开放获取（OA）全文。非 OA 论文退回到仅摘要，不尝试绕过付费墙。
"""
from __future__ import annotations

import hashlib
import json

from modules.common import http, trace
from modules.common.config import cache_dir

from .document import DocBuilder, ParsedDoc
from .jats import parse_jats
from .pdf import parse_pdf
from .tei import grobid_available, parse_tei, pdf_to_tei

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"


def _doc_cache(doi: str):
    d = cache_dir() / "docs"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha256(doi.lower().encode()).hexdigest()[:24] + ".json")


def load_cached(doi: str) -> ParsedDoc | None:
    p = _doc_cache(doi)
    if p.exists():
        return ParsedDoc.from_dict(json.loads(p.read_text(encoding="utf-8")))
    return None


def save_cached(doc: ParsedDoc) -> None:
    _doc_cache(doc.doi).write_text(doc.to_json(), encoding="utf-8")


def epmc_lookup(doi: str) -> dict | None:
    data = http.get_json(f"{EPMC}/search", {"query": f'DOI:"{doi}"', "resultType": "core", "format": "json", "pageSize": 1})
    res = data.get("resultList", {}).get("result", [])
    return res[0] if res else None


def abstract_only(meta: dict) -> ParsedDoc:
    b = DocBuilder(
        meta["doi"], title=meta.get("title") or "", year=meta.get("year"), venue=meta.get("venue"),
        source=(meta.get("sources") or ["metadata"])[0], fulltext_kind="abstract-only",
        # 摘要文本本身切分是准确的（置信度高），信息不全由卡片的 open_question 和 confidence 体现
        parse_confidence=0.9,
    )
    if meta.get("title"):
        b.start_section("title", "Title")
        b.add_paragraph(meta["title"])
    if meta.get("abstract"):
        b.start_section("abstract", "Abstract")
        b.add_paragraph(meta["abstract"])
    doc = b.build()
    doc.flags.append("abstract-only")
    return doc


def fetch_document(meta: dict, *, refresh: bool = False) -> ParsedDoc:
    doi = meta["doi"].lower()
    if not refresh and (cached := load_cached(doi)):
        return cached

    doc: ParsedDoc | None = None
    pmcid, is_oa = meta.get("pmcid"), meta.get("is_oa")
    if not pmcid and not doi.startswith("arxiv:"):
        try:
            rec = epmc_lookup(doi)
        except Exception as e:  # 外部源失败不应中断整条流水线
            trace.log("fetch_error", doi=doi, stage="epmc_lookup", error=repr(e))
            rec = None
        if rec:
            pmcid = rec.get("pmcid")
            is_oa = is_oa or rec.get("isOpenAccess") == "Y"
            meta.setdefault("abstract", rec.get("abstractText"))

    # 1. JATS
    if pmcid and is_oa:
        try:
            xml = http.get(f"{EPMC}/{pmcid}/fullTextXML")
            doc = parse_jats(xml, doi=doi)
            doc.source = "europepmc"
        except Exception as e:
            trace.log("fetch_error", doi=doi, stage="jats", error=repr(e))

    # 2/3. OA PDF → GROBID / PyMuPDF
    if doc is None and meta.get("oa_pdf_url"):
        try:
            pdf = http.get(meta["oa_pdf_url"])
            if pdf[:4] != b"%PDF":
                raise ValueError("下载内容不是 PDF")
            if grobid_available():
                doc = parse_tei(pdf_to_tei(pdf), doi=doi)
            else:
                doc = parse_pdf(pdf, doi=doi, title=meta.get("title") or "", year=meta.get("year"), venue=meta.get("venue"))
            doc.source = (meta.get("sources") or ["pdf"])[0]
        except Exception as e:
            trace.log("fetch_error", doi=doi, stage="pdf", error=repr(e))
            doc = None

    if doc is None or not doc.spans:
        doc = abstract_only(meta)

    # 元数据以检索结果为准补齐
    doc.title = doc.title or meta.get("title") or ""
    doc.year = doc.year or meta.get("year")
    doc.venue = doc.venue or meta.get("venue")
    trace.log("fetched", doi=doi, kind=doc.fulltext_kind, confidence=doc.parse_confidence,
              n_spans=len(doc.spans), flags=doc.flags)
    save_cached(doc)
    return doc
