"""文献库的操作编排：入库、写笔记、改状态、检索、补指标、重建索引、移出。

两条贯穿全文件的约定：
  - **读之前先对齐**：每个读路径开头调 `store.sync_notes()`，把用户在 Obsidian 里
    改过的 frontmatter（最常见的是勾选已读）增量吃进库，再查询。
  - **写之后先刷新**：每个改动数据的操作结束时调 `refresh()`，刷新 Literature.base
    与 references.bib，让 Obsidian 视图与引用库始终与库内一致。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from modules.retriever.sources import norm_doi

from . import bib, config, meta, metrics, notes, obsidian, pdfs
from .store import DuplicateDOI, LitStore, METRIC_FIELDS


class LitError(ValueError):
    """业务错误（输入合法但做不成），CLI 以 exit 1 返回。"""


def refresh(store: LitStore) -> dict:
    """刷新 Obsidian 视图与 BibTeX 引用库。"""
    o = obsidian.sync(store)
    p, n = bib.export(store)
    return {"base": o["base"], "views": o["views"], "bib": str(p), "bib_entries": n}


def align(store: LitStore) -> dict:
    """读之前把 notes/ 的改动对齐进库。返回值供 CLI 放进 warnings。"""
    r = store.sync_notes()
    out = {}
    if r["changed"]:
        out["synced_from_notes"] = r["changed"]
    if r["problems"]:
        out["note_problems"] = r["problems"]
    if r["missing_note"]:
        out["missing_note"] = r["missing_note"]
    return out


# ---------------- 入库 ----------------
def add(store: LitStore, *, doi: str | None = None, pmid: str | None = None, arxiv: str | None = None,
        pdf: str | None = None, bib_file: str | None = None, category: str | None = None,
        title_zh: str | None = None, tags: list[str] | None = None, collections: list[str] | None = None,
        rating: int | None = None, move_pdf: bool = False, refresh_meta: bool = False,
        fetch_pdf: bool = False) -> dict:
    """新增一个条目。PDF 自动按英文原题重命名归入 papers/<分类>/，一律默认未读。"""
    align(store)
    warnings: list[str] = []
    seed: dict = {}
    if bib_file:
        entries = bib.read_bib(bib_file)
        if not entries:
            raise LitError(f"{bib_file}: 没解析出 BibTeX 条目")
        if len(entries) > 1:
            warnings.append(f"{bib_file} 有 {len(entries)} 条，只取第一条；批量请用 import-zotero --bib")
        seed = entries[0]
        doi, pmid, arxiv = doi or seed.get("doi"), pmid or seed.get("pmid"), arxiv or seed.get("arxiv")
    if pdf and not (doi or pmid or arxiv):
        ids = meta.sniff_ids(pdf)
        doi, arxiv = ids.get("doi"), ids.get("arxiv")
        if not (doi or arxiv):
            raise LitError(f"{pdf}: 首页没找到 DOI 或 arXiv 号，请显式给 --doi/--pmid/--arxiv")
        warnings.append("从 PDF 首页识别到 " + ("DOI " + doi if doi else "arXiv " + arxiv))
    if not (doi or pmid or arxiv or seed):
        raise LitError("至少要给 --doi / --pmid / --arxiv / --pdf / --bib 之一")

    item = meta.resolve(doi=doi, pmid=pmid, arxiv=arxiv, seed=seed or None)
    if not item.get("title"):
        raise LitError(f"{doi or pmid or arxiv}: 没取到标题，元数据解析失败")

    existing = store.get_item(item.get("doi") or "") or (store.get_item(pmid) if pmid else None)
    if existing and not refresh_meta:
        raise LitError(f"已在库中：{existing['citekey']}（{existing.get('title_zh') or existing['title']}）。"
                       "要更新元数据加 --refresh-meta，要改分类用 `ra lit update`")

    citekey = existing["citekey"] if existing else meta.citekey_for(item, store.citekey_taken)
    old = existing or {}
    item |= {
        "citekey": citekey,
        "title_zh": title_zh or old.get("title_zh"),
        "category": category or old.get("category"),
        "tags": tags if tags is not None else old.get("tags") or [],
        "collections": collections if collections is not None else old.get("collections") or [],
        "rating": rating if rating is not None else old.get("rating"),
        "read": bool(old.get("read", False)),   # 新入库一律默认未读
    }
    if item["category"] is None:
        warnings.append("没给 --category，PDF 会放在 papers/未分类/，建议之后用 `ra lit update --category` 归类")

    if pdf is None and fetch_pdf and not old.get("pdf"):
        pdf, note = fetch_oa_pdf(item)
        warnings.append(note)
        move_pdf = move_pdf or pdf is not None     # 临时下载的文件直接移走
    if pdf:
        item["pdf"] = pdfs.rel(pdfs.store(pdf, item["title"], item["category"], move=move_pdf))
    elif old.get("pdf"):
        item["pdf"] = old["pdf"]
    elif found := pdfs.find(item["title"], item["category"]):
        item["pdf"] = pdfs.rel(found)
        warnings.append(f"复用已存在的 PDF：{found.name}")

    m = _metrics_or_warn(store, item, warnings)
    path = notes.note_path(item["title_zh"]) if item.get("title_zh") else \
        notes.note_path(item["title"])
    item["note"] = pdfs.rel(path)
    try:
        stored = store.put_item(item)
    except DuplicateDOI as e:
        raise LitError(str(e)) from e
    notes.write_note(stored | m, body=None, path=path)
    store.touch_note(citekey, path)
    store.index_item_from_files(citekey)
    return {"item": store.get_item(citekey), "note": pdfs.rel(path), "warnings": warnings,
            "refreshed": refresh(store)}


def fetch_oa_pdf(item: dict) -> tuple[str | None, str]:
    """复用研究线的 OA 判定去下载全文 PDF。只取开放获取，不绕付费墙。"""
    from modules.common import http
    from modules.parser.fetch import epmc_lookup
    from modules.retriever.sources import openalex_by_doi

    doi = item.get("doi")
    if not doi:
        return None, "没有 DOI，无法查开放获取全文"
    url = None
    try:
        if rec := epmc_lookup(doi):
            for u in (rec.get("fullTextUrlList") or {}).get("fullTextUrl", []):
                if u.get("documentStyle") == "pdf" and u.get("availabilityCode") == "OA":
                    url = u.get("url")
                    break
    except Exception:
        pass
    if not url:
        try:
            if oa := openalex_by_doi(doi):
                url = oa.get("oa_pdf_url")
        except Exception:
            pass
    if not url:
        return None, f"{doi}: 没找到开放获取 PDF（非 OA 的论文只能手动给 --pdf）"
    try:
        data = http.get(url)
    except Exception as e:
        return None, f"{url} 下载失败：{e!r}"
    if data[:4] != b"%PDF":
        return None, f"{url} 返回的不是 PDF（可能是落地页）"
    tmp = config.papers_dir() / ".incoming"
    tmp.mkdir(parents=True, exist_ok=True)
    p = tmp / "download.pdf"
    p.write_bytes(data)
    return str(p), f"已从 {url} 下载开放获取 PDF（{len(data) // 1024} KB）"


def _metrics_or_warn(store: LitStore, item: dict, warnings: list[str]) -> dict:
    if metrics.is_non_journal(item):
        return dict.fromkeys(METRIC_FIELDS)
    try:
        return metrics.fetch(item, store)
    except metrics.MetricsUnavailable as e:
        warnings.append(f"期刊指标未取到：{e}")
        return dict.fromkeys(METRIC_FIELDS)


# ---------------- 笔记 ----------------
def write_note(store: LitStore, key: str, *, kind: str, title_zh: str | None = None,
               body: str | None = None, file: str | None = None, append: bool = False) -> dict:
    """把全文翻译与总结写进中文笔记。`## 我的笔记` 受字节级保护。"""
    align(store)
    item = store.get_item(key)
    if item is None:
        raise LitError(f"库里没有 {key}")
    if file:
        body = Path(file).expanduser().read_text(encoding="utf-8")
    if body is None:
        raise LitError("要给 --file 或 --body")
    if title_zh:
        item["title_zh"] = title_zh
    if not item.get("title_zh"):
        raise LitError(f"{item['citekey']} 还没有中文标题，笔记文件名需要它：加 --title-zh")

    old_path = pdfs.abs_(item.get("note"))
    target = notes.note_path(item["title_zh"])
    if old_path and old_path.exists() and old_path.resolve() != target.resolve():
        target = notes.rename_note(old_path, item["title_zh"])
    if append and target.exists():
        body = notes.read_note(target)["body"].rstrip("\n") + "\n\n" + body.strip("\n")
    path = notes.write_note(item, body=body, path=target)
    stored = store.put_item(item | {"note": pdfs.rel(path)})
    store.touch_note(stored["citekey"], path)
    store.index_item_from_files(stored["citekey"])
    return {"item": store.get_item(stored["citekey"]), "note": pdfs.rel(path), "kind": kind,
            "human_notes_bytes": len(notes.human_notes(path).encode()), "refreshed": refresh(store)}


# ---------------- 改状态 ----------------
def update(store: LitStore, key: str, *, status: str | None = None, rating: int | None = None,
           category: str | None = None, tags: list[str] | None = None, add_tags: list[str] | None = None,
           collections: list[str] | None = None, title_zh: str | None = None) -> dict:
    align(store)
    item = store.get_item(key)
    if item is None:
        raise LitError(f"库里没有 {key}")
    warnings: list[str] = []
    changes: dict = {}
    if status is not None:
        if status not in ("read", "unread"):
            raise LitError("--status 只能是 read 或 unread")
        changes["read"] = status == "read"
    if rating is not None:
        if not 0 <= rating <= 5:
            raise LitError("--rating 取 0 到 5")
        changes["rating"] = rating
    if tags is not None:
        changes["tags"] = tags
    if add_tags:
        changes["tags"] = list(dict.fromkeys((changes.get("tags") or item.get("tags") or []) + add_tags))
    if collections is not None:
        changes["collections"] = collections
    if title_zh is not None:
        changes["title_zh"] = title_zh
    if category is not None and category != item.get("category"):
        changes["category"] = category
        if moved := pdfs.relocate(item.get("pdf"), item["title"], category):
            changes["pdf"] = pdfs.rel(moved)
        elif item.get("pdf"):
            warnings.append(f"PDF 文件不在：{item['pdf']}，只改了分类")
    if not changes:
        raise LitError("没有要改的字段")

    stored = store.update_item(item["citekey"], **changes)
    old_note = pdfs.abs_(item.get("note"))
    target = notes.note_path(stored["title_zh"]) if stored.get("title_zh") else old_note
    if old_note and old_note.exists() and target and old_note.resolve() != target.resolve():
        target = notes.rename_note(old_note, stored["title_zh"])
    if target:
        path = notes.write_note(stored, body=None, path=target)
        stored = store.update_item(stored["citekey"], note=pdfs.rel(path))
        store.touch_note(stored["citekey"], path)
    store.index_item_from_files(stored["citekey"])
    return {"item": store.get_item(stored["citekey"]), "changed": sorted(changes),
            "warnings": warnings, "refreshed": refresh(store)}


# ---------------- 移出 ----------------
def remove(store: LitStore, key: str, *, trash: bool = True) -> dict:
    """把一篇移出文献库。

    笔记文件必须一起处理：notes/ 是真相源，只删库里的行的话下一次 sync_notes 会把它加回来。
    默认把笔记与 PDF 移到 `papers/.trash/`，可恢复；trash=False 才真删。
    """
    align(store)
    item = store.get_item(key)
    if item is None:
        raise LitError(f"库里没有 {key}")
    moved, deleted = [], []
    bin_dir = config.papers_dir() / ".trash"
    for field in ("note", "pdf"):
        p = pdfs.abs_(item.get(field))
        if p is None or not p.exists():
            continue
        if trash:
            bin_dir.mkdir(parents=True, exist_ok=True)
            dst = bin_dir / p.name
            for i in range(2, 100):
                if not dst.exists():
                    break
                dst = bin_dir / f"{p.stem} ({i}){p.suffix}"
            shutil.move(str(p), dst)
            moved.append(pdfs.rel(dst))
        else:
            p.unlink()
            deleted.append(item[field])
    store.delete_item(item["citekey"])
    return {"citekey": item["citekey"], "title_zh": item.get("title_zh"), "trashed": moved,
            "deleted": deleted, "refreshed": refresh(store)}


# ---------------- 检索 ----------------
_SORTS = {"score": ("score", True), "if": ("jcr_if", True), "year": ("year", True),
          "added": ("added_at", True), "citekey": ("citekey", False),
          "cas": ("cas_rank", False), "jci": ("jci", True)}


def search(store: LitStore, query: str | None = None, *, category: str | None = None,
           jcr_q: str | None = None, if_min: float | None = None, cas_tier: str | None = None,
           cas_rank: int | None = None, cas_top: bool = False, read: bool | None = None,
           tag: str | None = None, sort: str = "score", limit: int = 20) -> dict:
    """中英文全文检索 + 分类 / IF / 分区组合过滤。覆盖译文、总结、手写笔记与英文 PDF 全文。

    过滤与排序下推到一条 SQL；只有 FTS 相关度排序需要在 Python 里排（分数来自 bm25）。
    """
    synced = align(store)
    scores: dict[str, float] = {}
    citekeys = None
    if query:
        scores = dict(store.fts_match(query))
        if not scores:
            return {"hits": [], "total": 0, "query": query, "sort": sort, "synced": synced}
        citekeys = list(scores)
    field, desc = _SORTS.get(sort, _SORTS["score"])
    rows = store.query(citekeys=citekeys, category=category, read=read, jcr_q=jcr_q, if_min=if_min,
                       cas_tier=cas_tier, cas_rank=cas_rank, cas_top=cas_top, tag=tag,
                       order_by="added_at" if field == "score" else field, desc=desc,
                       with_cards=True)
    if field == "score" and query:
        rows.sort(key=lambda i: (-scores.get(i["citekey"], 0.0), -(i.get("added_at") or 0)))
    out = [r | {"_score": round(scores.get(r["citekey"], 0.0), 4)} for r in rows]
    return {"hits": out[:limit], "total": len(out), "query": query, "sort": sort, "synced": synced}


def get(store: LitStore, key: str, *, with_note: bool = True) -> dict:
    align(store)
    item = store.get_item(key)
    if item is None:
        raise LitError(f"库里没有 {key}")
    out = {"item": item, "has_research_card": store.has_research_card(item.get("doi"))}
    p = pdfs.abs_(item.get("note"))
    if with_note and p and p.exists():
        n = notes.read_note(p)
        out |= {"note_path": pdfs.rel(p), "body": n["body"], "my_notes": n["human"]}
    if q := pdfs.abs_(item.get("pdf")):
        out["pdf_exists"] = q.is_file()
        out["pdf_pages"] = pdfs.page_count(q) if q.is_file() else None
    return out


# ---------------- 指标与索引维护 ----------------
def enrich(store: LitStore, *, scope: str = "missing", force: bool = False) -> dict:
    """批量补齐期刊指标。scope=missing 只补缺的，all 全部重取。"""
    align(store)
    done, skipped, failed = [], [], []
    for it in store.items():
        if it.get("non_journal"):
            skipped.append({"citekey": it["citekey"], "reason": "非期刊文献，指标按规则留空"})
            continue
        if scope == "missing" and it.get("jcr_if") is not None and it.get("jcr_q"):
            skipped.append({"citekey": it["citekey"], "reason": "已有指标"})
            continue
        try:
            m = metrics.fetch(it, store, force=force or scope == "all")
        except metrics.MetricsUnavailable as e:
            failed.append({"citekey": it["citekey"], "journal": it.get("journal"), "error": str(e)})
            continue
        done.append({"citekey": it["citekey"], "journal": it.get("journal"),
                     "jcr_if": m.get("jcr_if"), "jcr_q": m.get("jcr_q"), "cas_tier": m.get("cas_tier"),
                     "source": m.get("metrics_source")})
        if (p := pdfs.abs_(it.get("note"))) and p.exists():
            notes.write_note(it | m, body=None, path=p)
            store.touch_note(it["citekey"], p)
    return {"enriched": done, "skipped": skipped, "failed": failed, "refreshed": refresh(store)}


def reindex(store: LitStore) -> dict:
    """从 notes/ 与 papers/ 完整重建 lit_items 与 lit_fts（忽略 mtime 缓存，全部重读）。"""
    problems: list[dict] = []
    seen: list[str] = []
    for n in notes.scan_notes():
        fm, path = n["frontmatter"], n["path"]
        if n.get("error"):
            problems.append({"note": path.name, "error": n["error"]})
            continue
        key = fm.get("citekey")
        if not key:
            problems.append({"note": path.name, "error": "frontmatter 缺 citekey，跳过"})
            continue
        old = store.get_item(key, with_metrics=False)
        item = store.item_from_frontmatter(fm, path, old)
        if not (item.get("meta") or {}).get("author_parts") and item.get("authors"):
            problems.append({"note": path.name, "code": "lit.meta_rebuilt",
                             "error": "作者姓氏切分来自启发式（库里没有 Crossref 的 given/family）；"
                                      "引用需要精确切分时跑 `ra lit add --doi <doi> --refresh-meta`"})
        try:
            stored = store.put_item(item)
        except DuplicateDOI as e:
            problems.append({"note": path.name, "error": str(e)})
            continue
        store.touch_note(key, path)
        store.index_item_from_files(key)
        seen.append(key)
    orphan = [i["citekey"] for i in store.items(with_metrics=False) if i["citekey"] not in seen]
    return {"indexed": len(seen), "problems": problems, "orphans": orphan,
            "note": "orphans 是库里有、notes/ 里没有对应笔记的条目",
            "stats": store.stats(), "refreshed": refresh(store)}
