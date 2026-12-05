"""各检索源的薄适配层。每个函数返回统一的 Paper 元数据 dict 列表（按源内排名排序）。

Paper = {doi, title, year, venue, abstract, pmid, pmcid, openalex_id, arxiv_id,
         is_oa, oa_pdf_url, cited_by_count, sources}
预印本：bioRxiv/medRxiv 没有关键词检索 API，经由 Europe PMC（SRC:PPR）覆盖。
"""
from __future__ import annotations

import re
from xml.etree import ElementTree as ET

from modules.common import http

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
OPENALEX = "https://api.openalex.org/works"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
ARXIV = "https://export.arxiv.org/api/query"


def norm_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = doi.strip().lower()
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", d)
    return d or None


def _paper(**kw) -> dict:
    base = {k: None for k in ("doi", "title", "year", "venue", "abstract", "pmid", "pmcid", "openalex_id",
                              "arxiv_id", "oa_pdf_url", "cited_by_count")}
    base.update(is_oa=False, sources=[])
    base.update({k: v for k, v in kw.items() if v is not None})
    return base


# ---------------- Europe PMC ----------------
def europepmc(query: str, limit: int) -> list[dict]:
    data = http.get_json(EPMC, {"query": query, "format": "json", "resultType": "core", "pageSize": limit})
    out = []
    for r in data.get("resultList", {}).get("result", []):
        pdf = None
        for u in (r.get("fullTextUrlList") or {}).get("fullTextUrl", []):
            if u.get("documentStyle") == "pdf" and u.get("availabilityCode") == "OA":
                pdf = u.get("url")
                break
        out.append(_paper(
            doi=norm_doi(r.get("doi")), title=r.get("title"),
            year=int(r["pubYear"]) if str(r.get("pubYear", "")).isdigit() else None,
            venue=(r.get("journalInfo") or {}).get("journal", {}).get("title") or r.get("bookOrReportDetails", {}).get("publisher"),
            abstract=r.get("abstractText"), pmid=r.get("pmid"), pmcid=r.get("pmcid"),
            is_oa=r.get("isOpenAccess") == "Y", oa_pdf_url=pdf, cited_by_count=r.get("citedByCount"),
            sources=["europepmc"],
        ))
    return out


# ---------------- OpenAlex ----------------
def _oa_abstract(inv: dict | None) -> str | None:
    if not inv:
        return None
    pos = [(i, w) for w, idx in inv.items() for i in idx]
    return " ".join(w for _, w in sorted(pos))


def _openalex_record(w: dict) -> dict:
    loc = w.get("best_oa_location") or {}
    src = ((w.get("primary_location") or {}).get("source") or {})
    ids = w.get("ids") or {}
    return _paper(
        doi=norm_doi(w.get("doi")), title=w.get("title") or w.get("display_name"), year=w.get("publication_year"),
        venue=src.get("display_name"), abstract=_oa_abstract(w.get("abstract_inverted_index")),
        pmid=(ids.get("pmid") or "").rsplit("/", 1)[-1] or None,
        pmcid=(ids.get("pmcid") or "").rsplit("/", 1)[-1] or None,
        openalex_id=(w.get("id") or "").rsplit("/", 1)[-1] or None,
        is_oa=bool((w.get("open_access") or {}).get("is_oa")), oa_pdf_url=loc.get("pdf_url"),
        cited_by_count=w.get("cited_by_count"), sources=["openalex"],
    ) | {"_referenced_works": [r.rsplit("/", 1)[-1] for r in w.get("referenced_works") or []]}


# 数据集、勘误、同行评议记录等不是论文，不进候选
_NON_PAPER = {"dataset", "erratum", "paratext", "peer-review", "retraction", "supplementary-materials", "grant"}


def _papers_only(results: list[dict]) -> list[dict]:
    return [_openalex_record(w) for w in results if w.get("type") not in _NON_PAPER]


def openalex(query: str, limit: int) -> list[dict]:
    data = http.get_json(OPENALEX, {"search": query, "per-page": limit})
    return _papers_only(data.get("results", []))


def openalex_by_ids(ids: list[str]) -> list[dict]:
    if not ids:
        return []
    data = http.get_json(OPENALEX, {"filter": "openalex:" + "|".join(ids[:50]), "per-page": 50})
    return _papers_only(data.get("results", []))


def openalex_citing(openalex_id: str, limit: int) -> list[dict]:
    data = http.get_json(OPENALEX, {"filter": f"cites:{openalex_id}", "per-page": limit, "sort": "cited_by_count:desc"})
    return _papers_only(data.get("results", []))


def openalex_by_doi(doi: str) -> dict | None:
    try:
        return _openalex_record(http.get_json(f"{OPENALEX}/doi:{doi}"))
    except Exception:
        return None


# ---------------- PubMed ----------------
def pubmed(query: str, limit: int) -> list[dict]:
    ids = http.get_json(f"{EUTILS}/esearch.fcgi", {"db": "pubmed", "term": query, "retmax": limit, "retmode": "json", "sort": "relevance"})
    pmids = ids.get("esearchresult", {}).get("idlist", [])
    if not pmids:
        return []
    summ = http.get_json(f"{EUTILS}/esummary.fcgi", {"db": "pubmed", "id": ",".join(pmids), "retmode": "json"})
    res = summ.get("result", {})
    out = []
    for pmid in pmids:
        r = res.get(pmid) or {}
        aids = {a.get("idtype"): a.get("value") for a in r.get("articleids", [])}
        year = (r.get("pubdate") or "")[:4]
        out.append(_paper(
            doi=norm_doi(aids.get("doi")), title=r.get("title"), year=int(year) if year.isdigit() else None,
            venue=r.get("fulljournalname") or r.get("source"), pmid=pmid,
            pmcid=aids.get("pmc"), sources=["pubmed"],
        ))
    return out


# ---------------- arXiv ----------------
_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def arxiv(query: str, limit: int) -> list[dict]:
    q = " AND ".join(f"all:{t}" for t in re.findall(r"[\w\-]+", query)[:8]) or query
    xml = http.get(ARXIV, {"search_query": q, "max_results": limit, "sortBy": "relevance"})
    root = ET.fromstring(xml)
    out = []
    for e in root.findall("a:entry", _ATOM):
        aid = (e.findtext("a:id", "", _ATOM).rsplit("/abs/", 1)[-1])
        base = re.sub(r"v\d+$", "", aid)
        pdf = next((l.get("href") for l in e.findall("a:link", _ATOM) if l.get("title") == "pdf"), None)
        doi = norm_doi(e.findtext("arxiv:doi", None, _ATOM)) or f"10.48550/arxiv.{base}".lower()
        pub = e.findtext("a:published", "", _ATOM)[:4]
        out.append(_paper(
            doi=doi, title=re.sub(r"\s+", " ", e.findtext("a:title", "", _ATOM)).strip(),
            year=int(pub) if pub.isdigit() else None, venue="arXiv",
            abstract=re.sub(r"\s+", " ", e.findtext("a:summary", "", _ATOM)).strip(),
            arxiv_id=base, is_oa=True, oa_pdf_url=pdf, sources=["arxiv"],
        ))
    return out


SOURCES = {"europepmc": europepmc, "openalex": openalex, "pubmed": pubmed, "arxiv": arxiv}
