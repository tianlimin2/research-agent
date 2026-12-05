"""从 Zotero 迁移：桌面端本地 API（127.0.0.1:23119）或导出的 .bib。

本地 API 需要在 Zotero 的 设置 → 高级 里打开
「允许本机其他应用与 Zotero 通信」(Allow other applications on this computer to communicate with Zotero)。
localhost 的请求不走磁盘缓存。
"""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from modules.retriever.sources import norm_doi

from .ids import norm_issn
from .meta import blank_item

LOCAL_API = "http://127.0.0.1:23119/api/users/0"
_TYPES = {
    "journalArticle": "journal-article", "preprint": "preprint", "book": "book",
    "bookSection": "book-chapter", "conferencePaper": "proceedings-article", "thesis": "thesis",
    "report": "report", "dataset": "dataset", "manuscript": "preprint",
}


class ZoteroUnavailable(RuntimeError):
    pass


def _get(path: str, params: dict | None = None) -> list | dict:
    try:
        r = httpx.get(f"{LOCAL_API}{path}", params=params or {}, timeout=20.0)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise ZoteroUnavailable(
            "连不上 Zotero 本地 API（127.0.0.1:23119）。请确认 Zotero 正在运行，并在 "
            "设置 → 高级 里勾选「允许本机其他应用与 Zotero 通信」。"
            f"原始错误：{e!r}") from e
    return r.json()


def collections() -> list[dict]:
    data = _get("/collections", {"format": "json", "limit": 200})
    return [{"key": c["key"], "name": c["data"]["name"]} for c in data]


def fetch_items(limit: int = 500, collection: str | None = None) -> list[dict]:
    path = f"/collections/{collection}/items" if collection else "/items"
    out, start = [], 0
    while True:
        batch = _get(path, {"format": "json", "limit": 100, "start": start})
        if not batch:
            break
        out.extend(batch)
        start += len(batch)
        if len(batch) < 100 or len(out) >= limit:
            break
    return out[:limit]


def _creators(data: dict) -> list[str]:
    out = []
    for c in data.get("creators") or []:
        if c.get("creatorType") not in (None, "author"):
            continue
        name = " ".join(x for x in (c.get("firstName"), c.get("lastName")) if x) or c.get("name")
        if name:
            out.append(name.strip())
    return out


def _pmid(extra: str | None) -> str | None:
    m = re.search(r"\bPMID:?\s*(\d{4,9})", extra or "", re.I)
    return m.group(1) if m else None


def _arxiv(data: dict) -> str | None:
    txt = " ".join(str(data.get(k) or "") for k in ("archiveID", "repository", "extra", "url"))
    m = re.search(r"(?:arxiv[:/\s]*)((?:\d{4}\.\d{4,5})|[a-z-]+/\d{7})", txt, re.I)
    return m.group(1) if m else None


def to_item(z: dict, storage: Path | None = None) -> dict | None:
    """Zotero item JSON → 规范条目。附件、笔记等子条目返回 None。"""
    d = z.get("data") or {}
    if d.get("itemType") in (None, "attachment", "note", "annotation"):
        return None
    year = re.search(r"(19|20)\d{2}", str(d.get("date") or ""))
    item = blank_item() | {
        "doi": norm_doi(d.get("DOI")),
        "pmid": _pmid(d.get("extra")),
        "arxiv": _arxiv(d),
        "title": re.sub(r"\s+", " ", d.get("title") or "").strip() or None,
        "year": int(year.group(0)) if year else None,
        "journal": (d.get("publicationTitle") or d.get("repository") or d.get("bookTitle")
                    or d.get("proceedingsTitle") or d.get("publisher") or None),
        "issn_l": norm_issn(d.get("ISSN")),
        "item_type": _TYPES.get(d.get("itemType"), "journal-article"),
        "authors": _creators(d),
        "tags": [t["tag"] for t in d.get("tags") or [] if t.get("tag")],
        "collections": d.get("collections") or [],
        "meta": {"zotero_key": d.get("key"), "volume": d.get("volume"), "issue": d.get("issue"),
                 "pages": d.get("pages"), "publisher": d.get("publisher"),
                 "abstract": re.sub(r"\s+", " ", d.get("abstractNote") or "").strip() or None,
                 "url": d.get("url"), "extra": d.get("extra")},
    }
    if not item["doi"] and not item["title"]:
        return None
    if storage:
        item["meta"]["zotero_pdf"] = _find_pdf(d.get("key"), storage)
    return item


def _find_pdf(key: str | None, storage: Path) -> str | None:
    """Zotero 把附件放在 <data dir>/storage/<attachment key>/，这里按父条目 key 粗找。"""
    if not key or not storage.is_dir():
        return None
    d = storage / key
    if d.is_dir():
        for p in d.glob("*.pdf"):
            return str(p)
    return None


def default_storage() -> Path:
    return Path.home() / "Zotero" / "storage"


def from_local(limit: int = 500, collection: str | None = None,
               storage: Path | None = None) -> list[dict]:
    st = storage if storage is not None else default_storage()
    items = []
    for z in fetch_items(limit=limit, collection=collection):
        if it := to_item(z, st):
            items.append(it)
    return items


def from_bib(path: str | Path) -> list[dict]:
    from .bib import read_bib, strip_latex

    out = []
    for it in read_bib(path):
        it["title"] = strip_latex(it.get("title"))
        it["journal"] = strip_latex(it.get("journal"))
        out.append(it)
    return out
