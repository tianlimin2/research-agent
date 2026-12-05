"""全库静态合规校验。`ra lit check` 的 findings 一律带稳定的 code，便于脚本消费。

code 一览：
  lit.duplicate_doi        同一个 DOI 有多条记录
  lit.preprint_has_if      预印本或非期刊文献被填了 IF / 分区（防伪规则）
  lit.missing_pdf          条目指向的 PDF 文件不在
  lit.missing_note         条目没有对应的笔记文件
  lit.note_without_citekey notes/ 下有笔记但 frontmatter 缺 citekey
  lit.note_unreadable      笔记的 frontmatter 不是合法 YAML
  lit.no_category          条目没有分类
  lit.no_title_zh          条目没有中文标题
  lit.stale_base           Literature.base 或 references.bib 与库内不一致
  lit.untranslated         笔记正文还是骨架，没有译文与总结

非期刊文献的指标留空不靠这里兜：它是 lit_items.non_journal 这一列的存储层不变量
（put_item 时算好，取指标的 JOIN 直接跳过这些行），这里只负责发现历史脏数据。
"""
from __future__ import annotations

import yaml

from . import bib, config, notes, obsidian, pdfs
from .store import LitStore

_METRIC_VALUES = ("jcr_if", "jcr_if5", "jcr_q", "cas_tier", "cas_top", "soaring_tier")


def _f(code: str, msg: str, **extra) -> dict:
    return {"code": code, "message": msg} | extra


def run(store: LitStore) -> dict:
    findings: list[dict] = []
    synced = store.sync_notes()          # 先把 Obsidian 里的改动吃进来，再校验
    for pr in synced["problems"]:
        findings.append(_f("lit.note_without_citekey" if "citekey" in pr["error"] else "lit.note_unreadable",
                           f"{pr['note']}: {pr['error']}", note=pr["note"]))
    items = store.items()

    by_doi: dict[str, list[str]] = {}
    for it in items:
        if it.get("doi"):
            by_doi.setdefault(it["doi"], []).append(it["citekey"])
    for doi, keys in by_doi.items():
        if len(keys) > 1:
            findings.append(_f("lit.duplicate_doi", f"DOI {doi} 对应 {len(keys)} 条记录：{', '.join(keys)}",
                               doi=doi, citekeys=keys))

    for it in items:
        key = it["citekey"]
        if it.get("non_journal"):
            filled = [f for f in _METRIC_VALUES if it.get(f) not in (None, "", False)]
            if filled:
                findings.append(_f("lit.preprint_has_if",
                                   f"{key} 是{it.get('item_type') or '非期刊'}文献，却有官方指标字段 "
                                   f"{', '.join(filled)}；按防伪规则必须留空",
                                   citekey=key, fields=filled))
        if it.get("pdf") and not pdfs.abs_(it["pdf"]).is_file():
            findings.append(_f("lit.missing_pdf", f"{key} 指向的 PDF 不在：{it['pdf']}",
                               citekey=key, path=it["pdf"]))
        note_p = pdfs.abs_(it.get("note"))
        if not it.get("note") or not (note_p and note_p.exists()):
            findings.append(_f("lit.missing_note", f"{key} 没有笔记文件", citekey=key))
        elif notes.SKELETON_MARKER in note_p.read_text(encoding="utf-8"):
            findings.append(_f("lit.untranslated", f"{key} 的笔记还是骨架，没有译文与总结", citekey=key))
        if not it.get("category"):
            findings.append(_f("lit.no_category", f"{key} 没有分类", citekey=key))
        if not it.get("title_zh"):
            findings.append(_f("lit.no_title_zh", f"{key} 没有中文标题", citekey=key))

    cats = config.categories(store.categories())
    base_now = config.base_file().read_text(encoding="utf-8") if config.base_file().exists() else ""
    want = obsidian.build_base(cats)
    if yaml.safe_load(base_now or "{}") != want:
        findings.append(_f("lit.stale_base", "Literature.base 与库内分类不一致，跑 `ra lit sync-base`"))
    bib_now = config.bib_file().read_text(encoding="utf-8") if config.bib_file().exists() else ""
    want_bib = "".join(bib.to_bibtex(i) for i in sorted(items, key=lambda i: i["citekey"]))
    if want_bib and want_bib not in bib_now:
        findings.append(_f("lit.stale_base", "references.bib 与库内条目不一致，跑 `ra lit export-bib`"))

    errors = [f for f in findings if f["code"] in ("lit.duplicate_doi", "lit.preprint_has_if",
                                                   "lit.note_without_citekey", "lit.note_unreadable")]
    return {
        "ok": not errors,
        "errors": [f["message"] for f in errors],
        "warnings": [f["message"] for f in findings if f not in errors],
        "findings": findings,
        "stats": {"items": len(items), "findings": len(findings), "blocking": len(errors),
                  "synced_from_notes": len(synced["changed"])} | store.stats(),
    }
