"""查重与无损合并。

判重依据（按可靠性）：DOI → PMID → arXiv → 归一化标题。合并时：
  - 保留先入库的 citekey（引用稳定性优先）
  - 元数据缺字段的一方被补齐，不覆盖已有值
  - tags / collections 取并集，rating 取较大，read 取「任一已读即已读」
  - `## 我的笔记` 做纯追加合并，被合并方的手写内容带来源标注附在后面，一个字节都不丢
"""
from __future__ import annotations

import re

from . import notes, pdfs
from .ids import norm_name
from .store import LitStore


def _title_key(item: dict) -> str:
    t = re.sub(r"[^a-z0-9一-鿿]+", " ", (item.get("title") or "").lower())
    return " ".join(t.split())[:120] or norm_name(item.get("title_zh"))


def groups(store: LitStore) -> list[list[dict]]:
    """返回每组重复条目（长度 ≥ 2），组内按入库时间排序。"""
    items = store.items(with_metrics=False)
    buckets: dict[tuple[str, str], list[dict]] = {}
    for it in items:
        for kind, val in (("doi", it.get("doi")), ("pmid", it.get("pmid")),
                          ("arxiv", it.get("arxiv")), ("title", _title_key(it))):
            if val:
                buckets.setdefault((kind, str(val).lower()), []).append(it)
    # 把通过任意一个键相连的条目并到一组（并查集）
    parent: dict[str, str] = {it["citekey"]: it["citekey"] for it in items}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for key, members in buckets.items():
        if len(members) > 1:
            for m in members[1:]:
                union(members[0]["citekey"], m["citekey"])
    out: dict[str, list[dict]] = {}
    by_key = {it["citekey"]: it for it in items}
    for k in parent:
        out.setdefault(find(k), []).append(by_key[k])
    return [sorted(g, key=lambda i: (i["added_at"] or 0, i["citekey"]))
            for g in out.values() if len(g) > 1]


def _why(a: dict, b: dict) -> list[str]:
    r = []
    for f in ("doi", "pmid", "arxiv"):
        if a.get(f) and a.get(f) == b.get(f):
            r.append(f"{f} 相同（{a[f]}）")
    if _title_key(a) and _title_key(a) == _title_key(b):
        r.append("标题归一化后相同")
    return r


def preview(store: LitStore) -> list[dict]:
    out = []
    for g in groups(store):
        keep, drop = g[0], g[1:]
        out.append({
            "keep": {"citekey": keep["citekey"], "title": keep.get("title"),
                     "title_zh": keep.get("title_zh"), "note": keep.get("note")},
            "merge": [{"citekey": d["citekey"], "title": d.get("title"), "note": d.get("note"),
                       "reasons": _why(keep, d),
                       "my_notes_bytes": len(notes.human_notes(pdfs.abs_(d["note"])).encode())
                       if d.get("note") and pdfs.abs_(d["note"]).exists() else 0} for d in drop],
        })
    return out


def apply(store: LitStore) -> dict:
    from .library import refresh
    from .store import METRIC_FIELDS

    merged, removed = [], []
    for g in groups(store):
        keep, drop = dict(g[0]), g[1:]
        human_extra = []
        for d in drop:
            for f, v in d.items():
                if f in ("citekey", "added_at", "updated_at"):
                    continue
                if keep.get(f) in (None, "", [], {}) and v not in (None, "", [], {}):
                    keep[f] = v
            keep["tags"] = list(dict.fromkeys((keep.get("tags") or []) + (d.get("tags") or [])))
            keep["collections"] = list(dict.fromkeys((keep.get("collections") or []) + (d.get("collections") or [])))
            keep["rating"] = max([x for x in (keep.get("rating"), d.get("rating")) if x is not None], default=None)
            keep["read"] = bool(keep.get("read")) or bool(d.get("read"))
            dp = pdfs.abs_(d.get("note"))
            if dp and dp.exists():
                h = notes.human_notes(dp)
                if h.strip():
                    human_extra.append(f"<!-- 由 {d['citekey']} 合并而来 -->\n{h.rstrip()}")
        keep_note = pdfs.abs_(keep.get("note"))
        # 先删被合并方：survivor 会继承它们的 DOI，不先删会撞 doi 唯一索引
        for d in drop:
            store.delete_item(d["citekey"])
            dp = pdfs.abs_(d.get("note"))
            if dp and dp.exists() and dp.resolve() != (keep_note.resolve() if keep_note else None):
                dp.unlink()
            removed.append(d["citekey"])
        if keep_note and keep_note.exists():
            existing = notes.human_notes(keep_note)
            human = existing
            if human_extra:
                human = (existing.rstrip("\n") + ("\n\n" if existing.strip() else "")
                         + "\n\n".join(human_extra) + "\n")
            m = {k: store.with_metrics(keep).get(k) for k in METRIC_FIELDS}
            notes.write_note(keep | m, body=None, human=human, path=keep_note, merge_human=True)
        stored = store.put_item(keep)
        store.index_item_from_files(stored["citekey"])
        merged.append({"keep": keep["citekey"], "merged": [d["citekey"] for d in drop],
                       "my_notes_carried": len(human_extra)})
    return {"merged": merged, "removed": removed, "refreshed": refresh(store)}
