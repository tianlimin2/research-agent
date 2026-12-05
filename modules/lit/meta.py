"""元数据解析：DOI / PMID / arXiv / PDF 首页 / BibTeX → 规范条目。

来源优先级：Crossref（权威类型与 ISSN）→ PubMed（生物医学刊名与作者）→ OpenAlex（兜底与 ISSN-L）
→ arXiv（预印本）。各源只补自己缺的字段，不互相覆盖已有值。

注意：Crossref 与 OpenAlex 都鼓励带联系邮箱以获得更高配额，但只有用户在
`ra lit configure --mailto` 里明确配过才会发送，默认只发送通用 User-Agent。
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from xml.etree import ElementTree as ET

from modules.common import http
from modules.retriever.sources import ARXIV, EUTILS, norm_doi, openalex_by_doi

from . import config
from .ids import norm_issn

CROSSREF = "https://api.crossref.org/works"
OPENALEX_SOURCES = "https://api.openalex.org/sources"

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")
_ARXIV_RE = re.compile(r"arxiv[:\s]*((?:\d{4}\.\d{4,5})(?:v\d+)?|[a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)", re.I)
_STOP = {"the", "a", "an", "of", "on", "in", "for", "and", "to", "with", "by", "from", "at", "is", "are",
         "as", "via", "into", "its", "their", "using", "towards", "toward"}


def _mailto() -> dict:
    m = config.load().get("mailto")
    return {"mailto": m} if m else {}


def _clean(s: str | None) -> str | None:
    if not s:
        return None
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip() or None


def _ascii(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore")
                  .decode().lower())


def blank_item() -> dict:
    return {k: None for k in ("doi", "pmid", "arxiv", "openalex", "title", "title_zh", "year",
                              "journal", "issn_l", "item_type")} | {"authors": [], "meta": {}}


def _fill(item: dict, **kw) -> dict:
    """只补空字段，不覆盖已有值。"""
    for k, v in kw.items():
        if v in (None, "", [], {}):
            continue
        if item.get(k) in (None, "", [], {}):
            item[k] = v
    return item


# ---------------- Crossref ----------------
def crossref(doi: str) -> dict | None:
    try:
        data = http.get_json(f"{CROSSREF}/{doi}", _mailto())
    except Exception:
        return None
    return data.get("message")


def from_crossref(m: dict) -> dict:
    issn_l = None
    for t in m.get("issn-type") or []:
        if t.get("type") == "print":
            issn_l = norm_issn(t.get("value"))
            break
    if not issn_l and m.get("ISSN"):
        issn_l = norm_issn(m["ISSN"][0])
    parts = ((m.get("issued") or {}).get("date-parts") or [[None]])[0]
    item_type = m.get("type")
    if item_type == "posted-content":
        item_type = "preprint"
    return blank_item() | {
        "doi": norm_doi(m.get("DOI")),
        "title": _clean((m.get("title") or [None])[0]),
        "year": parts[0] if parts and isinstance(parts[0], int) else None,
        "journal": _clean((m.get("container-title") or [None])[0]) or _clean(m.get("institution", [{}])[0].get("name")
                                                                            if m.get("institution") else None),
        "issn_l": issn_l,
        "item_type": item_type,
        "authors": [" ".join(x for x in (a.get("given"), a.get("family")) if x).strip()
                    for a in m.get("author") or [] if a.get("family") or a.get("given")],
        "meta": {"author_parts": [{"given": _clean(a.get("given")), "family": _clean(a.get("family"))}
                                  for a in m.get("author") or [] if a.get("family")],
                 "publisher": _clean(m.get("publisher")), "volume": m.get("volume"), "issue": m.get("issue"),
                 "pages": m.get("page"), "abstract": _clean(m.get("abstract")),
                 "issn": [norm_issn(i) for i in m.get("ISSN") or [] if norm_issn(i)],
                 "subtype": m.get("subtype"), "crossref_type": m.get("type"),
                 "journal_abbrev": _clean((m.get("short-container-title") or [None])[0])},
    }


# ---------------- PubMed ----------------
def pubmed_by_pmid(pmid: str) -> dict | None:
    try:
        xml = http.get(f"{EUTILS}/efetch.fcgi", {"db": "pubmed", "id": pmid, "retmode": "xml"})
        root = ET.fromstring(xml)
    except Exception:
        return None
    art = root.find(".//PubmedArticle")
    if art is None:
        return None
    j = art.find(".//Journal")
    year = art.findtext(".//PubDate/Year") or (art.findtext(".//PubDate/MedlineDate") or "")[:4]
    ids = {e.get("IdType"): (e.text or "").strip() for e in art.findall(".//ArticleId")}
    issns = {e.get("IssnType"): norm_issn(e.text) for e in (j.findall("ISSN") if j is not None else [])}
    authors, parts = [], []
    for a in art.findall(".//Author"):
        name = " ".join(x for x in (a.findtext("ForeName"), a.findtext("LastName")) if x)
        if name.strip():
            authors.append(name.strip())
            if a.findtext("LastName"):
                parts.append({"given": a.findtext("ForeName"), "family": a.findtext("LastName")})
    return blank_item() | {
        "doi": norm_doi(ids.get("doi")), "pmid": pmid,
        "title": _clean(" ".join(art.find(".//ArticleTitle").itertext())
                        if art.find(".//ArticleTitle") is not None else None),
        "year": int(year) if year.isdigit() else None,
        "journal": _clean(art.findtext(".//Journal/Title")),
        "issn_l": issns.get("Print") or issns.get("Electronic"),
        "item_type": "journal-article", "authors": authors,
        "meta": {"author_parts": parts, "journal_abbrev": _clean(art.findtext(".//ISOAbbreviation")),
                 "issn": [v for v in issns.values() if v],
                 "abstract": _clean(" ".join(e.text or "" for e in art.findall(".//AbstractText")))},
    }


# ---------------- arXiv ----------------
_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def arxiv_by_id(aid: str) -> dict | None:
    base = re.sub(r"v\d+$", "", aid.strip())
    try:
        root = ET.fromstring(http.get(ARXIV, {"id_list": base, "max_results": 1}))
    except Exception:
        return None
    e = root.find("a:entry", _ATOM)
    if e is None or e.findtext("a:title", "", _ATOM).strip() in ("", "Error"):
        return None
    pub = e.findtext("a:published", "", _ATOM)[:4]
    return blank_item() | {
        "doi": norm_doi(e.findtext("arxiv:doi", None, _ATOM)) or f"10.48550/arxiv.{base}".lower(),
        "arxiv": base, "title": _clean(e.findtext("a:title", "", _ATOM)),
        "year": int(pub) if pub.isdigit() else None, "journal": "arXiv", "item_type": "preprint",
        "authors": [_clean(a.findtext("a:name", "", _ATOM)) for a in e.findall("a:author", _ATOM)],
        "meta": {"abstract": _clean(e.findtext("a:summary", "", _ATOM)),
                 "primary_category": (e.find("arxiv:primary_category", _ATOM) or {}).get("term")
                 if e.find("arxiv:primary_category", _ATOM) is not None else None},
    }


# ---------------- ISSN-L ----------------
def issn_l_for(item: dict) -> tuple[str | None, dict]:
    """用 OpenAlex /sources 锁定唯一 ISSN-L、标准刊名与缩写别名，防同名缩写误匹配。"""
    detail: dict = {}
    issns = [i for i in (item.get("meta") or {}).get("issn", []) if i]
    if item.get("issn_l"):
        issns = [item["issn_l"], *issns]
    for issn in dict.fromkeys(issns):
        try:
            data = http.get_json(f"{OPENALEX_SOURCES}/issn:{issn}", _mailto())
        except Exception:
            continue
        if data.get("issn_l"):
            detail = {"openalex_source": (data.get("id") or "").rsplit("/", 1)[-1],
                      "display_name": data.get("display_name"),
                      "abbreviated_title": data.get("abbreviated_title"),
                      "alternate_titles": data.get("alternate_titles") or [],
                      "issn": data.get("issn") or [], "publisher": data.get("host_organization_name")}
            return norm_issn(data["issn_l"]), detail
    if name := item.get("journal"):
        try:
            data = http.get_json(OPENALEX_SOURCES, _mailto() | {"search": name, "per-page": 5})
        except Exception:
            return item.get("issn_l"), detail
        for s in data.get("results") or []:
            names = {(s.get("display_name") or "").lower(), (s.get("abbreviated_title") or "").lower()}
            names |= {a.lower() for a in s.get("alternate_titles") or []}
            if name.lower() in names and s.get("issn_l"):
                detail = {"openalex_source": (s.get("id") or "").rsplit("/", 1)[-1],
                          "display_name": s.get("display_name"),
                          "abbreviated_title": s.get("abbreviated_title"),
                          "alternate_titles": s.get("alternate_titles") or [],
                          "issn": s.get("issn") or [], "publisher": s.get("host_organization_name")}
                return norm_issn(s["issn_l"]), detail
    return item.get("issn_l"), detail


# ---------------- 统一解析 ----------------
def resolve(*, doi: str | None = None, pmid: str | None = None, arxiv: str | None = None,
            seed: dict | None = None, lock_issn: bool = True) -> dict:
    """至少给一个标识。返回规范条目，meta.sources 记录命中的源。"""
    item = blank_item() | (seed or {})
    sources: list[str] = []
    doi = norm_doi(doi) or item.get("doi")
    if arxiv or (doi or "").startswith("10.48550/arxiv."):
        aid = arxiv or doi.split("arxiv.", 1)[-1]
        if r := arxiv_by_id(aid):
            _fill(item, **{k: v for k, v in r.items() if k != "meta"})
            item["meta"] = (r["meta"] or {}) | (item.get("meta") or {})
            sources.append("arxiv")
            doi = doi or item.get("doi")
    if doi:
        if m := crossref(doi):
            r = from_crossref(m)
            _fill(item, **{k: v for k, v in r.items() if k != "meta"})
            item["meta"] = (r["meta"] or {}) | (item.get("meta") or {})
            sources.append("crossref")
    if pmid or item.get("pmid"):
        if r := pubmed_by_pmid(pmid or item["pmid"]):
            _fill(item, **{k: v for k, v in r.items() if k != "meta"})
            item["meta"] = (r["meta"] or {}) | (item.get("meta") or {})
            sources.append("pubmed")
    if item.get("doi") and (not item.get("title") or not item.get("journal") or not item.get("pmid")):
        if r := openalex_by_doi(item["doi"]):
            _fill(item, title=r.get("title"), year=r.get("year"), journal=r.get("venue"),
                  pmid=r.get("pmid"), openalex=r.get("openalex_id"))
            sources.append("openalex")
    if not item.get("item_type"):
        item["item_type"] = "preprint" if _is_preprint_venue(item.get("journal")) else "journal-article"
    if lock_issn and not _is_preprint_venue(item.get("journal")):
        issn_l, detail = issn_l_for(item)
        item["issn_l"] = issn_l
        if detail:
            item["meta"] = (item.get("meta") or {}) | {"journal_source": detail}
    item["meta"] = (item.get("meta") or {}) | {"sources": sources}
    return item


def _is_preprint_venue(venue: str | None) -> bool:
    v = (venue or "").lower()
    return any(p in v for p in config.PREPRINT_VENUES)


# ---------------- citekey ----------------
def citekey_for(item: dict, taken=lambda k: False) -> str:
    """<第一作者姓><年><标题首个实词>，重名加 a/b/c。"""
    authors = item.get("authors") or []
    family = _ascii(authors[0].split()[-1]) if authors and authors[0].split() else ""
    year = str(item.get("year") or "")
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9-]*", item.get("title") or "")
             if w.lower() not in _STOP]
    word = _ascii(words[0]) if words else ""
    stem = f"{family or 'anon'}{year}{word}" or "item"
    if not taken(stem):
        return stem
    for suffix in "abcdefghijklmnopqrstuvwxyz":
        if not taken(stem + suffix):
            return stem + suffix
    return f"{stem}{int(__import__('time').time())}"


# ---------------- PDF 首页嗅探 ----------------
def sniff_ids(pdf: str | Path, pages: int = 3) -> dict:
    """从 PDF 前几页正文里找 DOI 与 arXiv 号，用于 `ra lit add --pdf` 不给 DOI 的情形。"""
    try:
        import pymupdf as fitz            # pymupdf >= 1.24 的新名字，避免 fitz 的 FutureWarning
    except ImportError:                   # pragma: no cover
        import fitz

    out: dict = {}
    with fitz.open(pdf) as doc:
        text = "\n".join(doc[i].get_text() for i in range(min(pages, doc.page_count)))
    if m := _ARXIV_RE.search(text):
        out["arxiv"] = re.sub(r"v\d+$", "", m.group(1))
    for m in _DOI_RE.finditer(text):
        d = norm_doi(m.group(0).rstrip(".,;)"))
        # 参考文献里的 DOI 也会命中，取最早出现的那个（通常在首页页眉或脚注）
        if d and not d.startswith("10.48550/"):
            out["doi"] = d
            break
    return out


def pdf_text(pdf: str | Path, max_chars: int = 400_000) -> str:
    try:
        import pymupdf as fitz            # pymupdf >= 1.24 的新名字，避免 fitz 的 FutureWarning
    except ImportError:                   # pragma: no cover
        import fitz

    with fitz.open(pdf) as doc:
        parts, n = [], 0
        for page in doc:
            t = page.get_text()
            parts.append(t)
            n += len(t)
            if n >= max_chars:
                break
    return re.sub(r"\n{3,}", "\n\n", "".join(parts))[:max_chars]


# ---------------- BibTeX 读取 ----------------
_BIB_ENTRY = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.S)


def parse_bibtex(text: str) -> list[dict]:
    """够用的 BibTeX 读取：取 entry 类型、key 与字段。不展开 @string 宏。"""
    out = []
    for m in _BIB_ENTRY.finditer(text):
        kind, key = m.group(1).lower(), m.group(2)
        if kind in ("comment", "preamble", "string"):
            continue
        body, depth, i = [], 1, m.end()
        while i < len(text) and depth:
            c = text[i]
            depth += (c == "{") - (c == "}")
            if depth:
                body.append(c)
            i += 1
        fields = {}
        for fm in re.finditer(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|[^,}\s][^,}]*)", "".join(body)):
            v = fm.group(2).strip()
            if v[:1] in "{\"":
                v = v[1:-1]
            fields[fm.group(1).lower()] = re.sub(r"\s+", " ", re.sub(r"[{}]", "", v)).strip()
        out.append({"type": kind, "key": key, "fields": fields})
    return out


_BIB_TYPES = {"article": "journal-article", "inproceedings": "proceedings-article",
              "incollection": "book-chapter", "inbook": "book-chapter", "book": "book",
              "phdthesis": "thesis", "mastersthesis": "thesis", "techreport": "report",
              "misc": "preprint", "unpublished": "preprint"}


def from_bibtex_entry(e: dict) -> dict:
    f = e["fields"]
    year = re.sub(r"\D", "", f.get("year", ""))[:4]
    authors = [re.sub(r"\s+", " ", a).strip() for a in re.split(r"\s+and\s+", f.get("author", "")) if a.strip()]
    authors = [f"{a.split(',', 1)[1].strip()} {a.split(',', 1)[0].strip()}".strip() if "," in a else a
               for a in authors]
    return blank_item() | {
        "doi": norm_doi(f.get("doi")), "pmid": f.get("pmid"),
        "arxiv": (f.get("eprint") if (f.get("archiveprefix") or "").lower() == "arxiv" else None),
        "title": _clean(f.get("title")), "year": int(year) if year else None,
        "journal": _clean(f.get("journal") or f.get("booktitle") or f.get("publisher")),
        "issn_l": norm_issn(f.get("issn")), "item_type": _BIB_TYPES.get(e["type"], "journal-article"),
        "authors": authors,
        "meta": {"bibtex_key": e["key"], "volume": f.get("volume"), "issue": f.get("number"),
                 "pages": f.get("pages"), "publisher": _clean(f.get("publisher")),
                 "abstract": _clean(f.get("abstract")), "url": f.get("url"),
                 "keywords": [k.strip() for k in re.split(r"[;,]", f.get("keywords", "")) if k.strip()]},
    }
