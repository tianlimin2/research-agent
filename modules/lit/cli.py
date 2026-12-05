"""`ra lit <子命令>`（也可 `python -m modules.lit`）。

全仓统一约定：每个子命令只向 stdout 输出**单个 JSON 对象**，含
  ok / errors / warnings / findings / stats
退出码：0 通过，1 业务错误，2 输入有误。
诊断信息走 stderr，不污染 stdout 的 JSON。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ENVELOPE = {"ok": True, "errors": [], "warnings": [], "findings": [], "stats": {}}


def _env(**kw) -> dict:
    return dict(ENVELOPE) | kw


def _out(obj: dict, code: int = 0) -> int:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()
    return code


def _fail(errors, *, code: int = 1, **kw) -> int:
    msgs = [errors] if isinstance(errors, str) else list(errors)
    return _out(_env(ok=False, errors=msgs, **kw), code)


def _csv(v: str | None) -> list[str] | None:
    return None if v is None else [x.strip() for x in v.split(",") if x.strip()]


def _store():
    from .store import LitStore

    return LitStore()


def _sync_warnings(synced: dict | None) -> list[str]:
    """把「从 notes/ 自动吃进来的改动」变成人看得懂的 warning，不让它静默发生。"""
    if not synced:
        return []
    out = []
    if n := synced.get("synced_from_notes"):
        out.append(f"已从 notes/ 同步 {len(n)} 篇在 Obsidian 里改过的条目：{', '.join(n[:5])}"
                   + ("…" if len(n) > 5 else ""))
    for pr in synced.get("note_problems") or []:
        out.append(f"{pr['note']}: {pr['error']}")
    if m := synced.get("missing_note"):
        out.append(f"{len(m)} 条记录的笔记文件不在了：{', '.join(m[:5])}")
    return out


# ---------------- 子命令 ----------------
def c_status(a) -> int:
    from . import config
    from .store import LitStore

    st = _store()
    synced = st.sync_notes()
    return _out(_env(stats=st.stats(), config=config.status(),
                     warnings=_sync_warnings({"synced_from_notes": synced["changed"],
                                              "note_problems": synced["problems"],
                                              "missing_note": synced["missing_note"]}),
                     paths={"lit_dir": str(config.lit_dir()), "notes": str(config.notes_dir()),
                            "papers": str(config.papers_dir()), "base": str(config.base_file()),
                            "bib": str(config.bib_file()), "kb": str(st.path),
                            "explain": str(config.explain_dir())},
                     categories=config.categories(st.categories())))


def c_configure(a) -> int:
    from . import config

    if not any((a.easyscholar_key, a.openalex_key, a.mailto, a.categories)):
        return _fail("没有要写入的配置项", code=2)
    p = config.save(easyscholar_key=a.easyscholar_key, openalex_key=a.openalex_key, mailto=a.mailto,
                    categories=_csv(a.categories))
    return _out(_env(stats={"path": str(p), "mode": "0600"}, config=config.status(),
                     warnings=["密钥存在仓库外，不进 Git；本命令不回显密钥内容"]))


def c_add(a) -> int:
    from . import library

    r = library.add(_store(), doi=a.doi, pmid=a.pmid, arxiv=a.arxiv, pdf=a.pdf, bib_file=a.bib,
                    category=a.category, title_zh=a.title_zh, tags=a.tag or None,
                    collections=a.collection or None, rating=a.rating, move_pdf=a.move,
                    refresh_meta=a.refresh_meta, fetch_pdf=a.fetch_pdf)
    it = r["item"]
    return _out(_env(warnings=r["warnings"], item=it, note=r["note"], refreshed=r["refreshed"],
                     stats={"citekey": it["citekey"], "read": it["read"], "category": it.get("category"),
                            "pdf": it.get("pdf"), "jcr_if": it.get("jcr_if"), "jcr_q": it.get("jcr_q"),
                            "cas_tier": it.get("cas_tier"), "metrics_source": it.get("metrics_source")}))


def c_note(a) -> int:
    from . import library

    r = library.write_note(_store(), a.citekey, kind=a.kind, title_zh=a.title_zh,
                           body=a.body, file=a.file, append=a.append)
    return _out(_env(item=r["item"], note=r["note"], refreshed=r["refreshed"],
                     stats={"kind": r["kind"], "my_notes_bytes": r["human_notes_bytes"],
                            "read": r["item"]["read"]}))


def c_update(a) -> int:
    from . import library

    r = library.update(_store(), a.citekey, status=a.status, rating=a.rating, category=a.category,
                       tags=_csv(a.tags), add_tags=a.tag or None, collections=_csv(a.collections),
                       title_zh=a.title_zh)
    return _out(_env(warnings=r["warnings"], item=r["item"], refreshed=r["refreshed"],
                     stats={"changed": r["changed"], "read": r["item"]["read"],
                            "category": r["item"].get("category"), "pdf": r["item"].get("pdf")}))


def c_remove(a) -> int:
    from . import library

    if not a.yes:
        return _fail("移出文献库会连带处理笔记与 PDF，确认请加 --yes", code=2)
    r = library.remove(_store(), a.citekey, trash=not a.delete_files)
    return _out(_env(refreshed=r["refreshed"],
                     warnings=["笔记与 PDF 已移到 papers/.trash/，可手动恢复"] if r["trashed"] else [],
                     stats={"citekey": r["citekey"], "title_zh": r["title_zh"],
                            "trashed": r["trashed"], "deleted": r["deleted"]}))


def c_search(a) -> int:
    from . import library

    r = library.search(_store(), a.query, category=a.category, jcr_q=a.jcr_q, if_min=a.if_min,
                       cas_tier=a.cas_tier, cas_rank=a.cas_rank, cas_top=a.cas_top,
                       read={"read": True, "unread": False}.get(a.status), tag=a.tag,
                       sort=a.sort, limit=a.limit)
    brief = [{"citekey": h["citekey"], "title_zh": h.get("title_zh"), "title": h.get("title"),
              "year": h.get("year"), "journal": h.get("journal"), "jcr_if": h.get("jcr_if"),
              "jcr_q": h.get("jcr_q"), "jci": h.get("jci"), "cas_tier": h.get("cas_tier"),
              "cas_rank": h.get("cas_rank"), "cas_top": h.get("cas_top"),
              "soaring_tier": h.get("soaring_tier"), "soaring_top": h.get("soaring_top"),
              "warning": h.get("warning"), "category": h.get("category"), "read": h["read"],
              "pdf": h.get("pdf"), "note": h.get("note"), "score": h["_score"],
              "has_research_card": h["has_research_card"]} for h in r["hits"]]
    return _out(_env(findings=brief, warnings=_sync_warnings(r.get("synced")),
                     stats={"total": r["total"], "returned": len(brief),
                            "query": r["query"], "sort": r["sort"]}))


def c_get(a) -> int:
    from . import library

    r = library.get(_store(), a.citekey, with_note=not a.no_body)
    return _out(_env(**r, stats={"citekey": r["item"]["citekey"], "read": r["item"]["read"],
                                 "pdf_exists": r.get("pdf_exists"), "pdf_pages": r.get("pdf_pages"),
                                 "my_notes_bytes": len((r.get("my_notes") or "").encode())}))


def c_fulltext(a) -> int:
    from . import fulltext

    st = _store()
    r = fulltext.get(st, a.citekey, refresh=a.refresh, out=a.out)
    st.index_item_from_files(r["citekey"])          # 顺手把英文索引换成完整全文
    return _out(_env(warnings=r.pop("warnings"), **r,
                     stats={"source": r["source"], "chars": r["chars"],
                            "pdf_section_recall": r["pdf_section_recall"], "path": r["path"]}))


def c_metrics(a) -> int:
    from . import meta, metrics

    st = _store()
    if a.raw:
        from . import config

        key = config.load().get("easyscholar_key")
        if not key:
            return _fail("没配 EasyScholar 密钥，--raw 无从取数：先跑 `ra lit configure --easyscholar-key ...`")
        if not a.journal:
            return _fail("--raw 需要 --journal", code=2)
        return _out(_env(raw=metrics.easyscholar_raw(a.journal, key),
                         warnings=["raw 是 EasyScholar 原样返回，字段名以此为准；"
                                   "若与默认别名表不符，在 ~/.config/research-agent/lit.json 里加 "
                                   "easyscholar_fields 覆盖"]))
    if a.doi:
        item = meta.resolve(doi=a.doi)
    elif a.journal:
        item = meta.blank_item() | {"journal": a.journal, "item_type": "journal-article"}
        issn_l, detail = meta.issn_l_for(item)
        item["issn_l"] = issn_l
        if detail:
            item["meta"] = {"journal_source": detail}
    else:
        return _fail("要给 --journal 或 --doi", code=2)
    m = metrics.fetch(item, st, force=a.force)
    return _out(_env(journal=item.get("journal"), issn_l=item.get("issn_l"),
                     item_type=item.get("item_type"), metrics=m,
                     warnings=["非期刊文献按防伪规则不给官方指标"] if metrics.is_non_journal(item) else [],
                     stats={k: m.get(k) for k in ("jcr_if", "jcr_q", "cas_tier", "cas_top",
                                                  "soaring_tier", "warning", "metrics_source")}))


def c_import_jcr(a) -> int:
    from . import metrics

    rows = metrics.read_jcr_csv(a.csv)
    n = _store().import_jcr(rows, a.edition)
    return _out(_env(stats={"rows": n, "edition": a.edition, "journals": len({r["name"] for r in rows})},
                     warnings=["官方 JCR 是最高优先级数据源，跑 `ra lit enrich --scope all` 让它覆盖已有指标"]))


def c_enrich(a) -> int:
    from . import library

    r = library.enrich(_store(), scope=a.scope, force=a.force)
    return _out(_env(findings=r["enriched"], warnings=[f["error"] for f in r["failed"]],
                     skipped=r["skipped"], refreshed=r["refreshed"],
                     stats={"enriched": len(r["enriched"]), "skipped": len(r["skipped"]),
                            "failed": len(r["failed"])}))


def c_import_zotero(a) -> int:
    from . import library, zotero

    st = _store()
    items = zotero.from_bib(a.bib) if a.bib else zotero.from_local(limit=a.limit, collection=a.collection)
    added, skipped, failed = [], [], []
    for it in items:
        try:
            r = library.add(st, doi=it.get("doi"), pmid=it.get("pmid"), arxiv=it.get("arxiv"),
                            category=a.category, tags=it.get("tags") or None,
                            collections=it.get("collections") or None,
                            pdf=(it.get("meta") or {}).get("zotero_pdf") if a.copy_pdf else None)
            added.append({"citekey": r["item"]["citekey"], "title": r["item"].get("title")})
        except library.LitError as e:
            (skipped if "已在库中" in str(e) else failed).append(
                {"title": it.get("title"), "doi": it.get("doi"), "error": str(e)})
    return _out(_env(findings=added, warnings=[f["error"] for f in failed], skipped=skipped,
                     stats={"source": "bib" if a.bib else "local-api", "seen": len(items),
                            "added": len(added), "skipped": len(skipped), "failed": len(failed)},
                     refreshed=library.refresh(st)))


def c_cite(a) -> int:
    from . import bib

    st = _store()
    items, missing = [], []
    for k in a.citekey:
        it = st.get_item(k)
        (items.append(it) if it else missing.append(k))
    if missing:
        return _fail([f"库里没有 {k}" for k in missing])
    text = bib.format_items(items, a.format)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    return _out(_env(format=a.format, text=text, out=a.out,
                     stats={"items": len(items), "chars": len(text)}))


def c_export_bib(a) -> int:
    from . import bib

    p, n = bib.export(_store(), a.out)
    return _out(_env(stats={"path": str(p), "entries": n}))


def c_sync_base(a) -> int:
    from . import library

    return _out(_env(refreshed=library.refresh(_store())))


def c_dedupe(a) -> int:
    from . import dedupe

    st = _store()
    if a.apply:
        r = dedupe.apply(st)
        return _out(_env(findings=r["merged"], refreshed=r["refreshed"],
                         stats={"groups": len(r["merged"]), "removed": len(r["removed"])}))
    pv = dedupe.preview(st)
    return _out(_env(findings=pv, stats={"groups": len(pv)},
                     warnings=["这是预览，加 --apply 执行无损合并"] if pv else []))


def c_reindex(a) -> int:
    from . import library

    r = library.reindex(_store())
    return _out(_env(findings=r["problems"], orphans=r["orphans"], refreshed=r["refreshed"],
                     warnings=[p["error"] for p in r["problems"]], stats=r["stats"]))


def c_check(a) -> int:
    from . import check as health

    r = health.run(_store())
    return _out(r, 0 if r["ok"] else 1)


def c_explain(a) -> int:
    from . import explain

    if a.verify_all:
        r = explain.verify_all()
        return _out(_env(ok=r["ok"], findings=r["files"], stats={"failed": r["failed"]}),
                    0 if r["ok"] else 1)
    if a.show:
        doc = explain.load(a.show)
        return _out(_env(doc=doc)) if doc else _fail(f"没有 {a.show} 的证据笔记")
    if not a.file:
        return _fail("要给 --file（证据笔记 JSON）、--show <citekey> 或 --verify-all", code=2)
    doc = json.loads(Path(a.file).read_text(encoding="utf-8"))
    st = _store()
    if not doc.get("pdf"):
        it = st.get_item(doc.get("citekey", ""))
        if it is None or not it.get("pdf"):
            return _fail(f"{doc.get('citekey')} 没有归档 PDF，无法核验页码")
        doc["pdf"] = it["pdf"]
    r = explain.write(doc, strict=not a.no_strict)
    return _out(_env(ok=r["ok"], errors=r["errors"], findings=r["findings"],
                     written=r.get("written"), stats=r.get("stats", {})),
                0 if r["ok"] else 1)


# ---------------- parser ----------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ra lit", description="文献管理：入库归档、期刊指标、全文检索、阅读状态、Obsidian 视图")
    sub = ap.add_subparsers(dest="lit_cmd", required=True)

    x = sub.add_parser("status", help="文献库统计、分类计数与配置状态")
    x.set_defaults(fn=c_status)

    x = sub.add_parser("configure", help="写入 API 密钥（仓库外，权限 0600）")
    x.add_argument("--easyscholar-key")
    x.add_argument("--openalex-key")
    x.add_argument("--mailto", help="给 Crossref/OpenAlex 的联系邮箱；不配就不发送")
    x.add_argument("--categories", help="逗号分隔，整体替换默认分类列表")
    x.set_defaults(fn=c_configure)

    x = sub.add_parser("add", help="新增文献；PDF 自动按英文原题重命名归入分类目录，一律默认未读")
    x.add_argument("--doi")
    x.add_argument("--pmid")
    x.add_argument("--arxiv")
    x.add_argument("--pdf", help="本地 PDF；不给标识时从首页嗅探 DOI/arXiv")
    x.add_argument("--bib", help="单条 BibTeX 文件")
    x.add_argument("--category")
    x.add_argument("--title-zh")
    x.add_argument("--tag", action="append")
    x.add_argument("--collection", action="append")
    x.add_argument("--rating", type=int)
    x.add_argument("--move", action="store_true", help="移动而非复制 PDF")
    x.add_argument("--fetch-pdf", action="store_true",
                   help="没给 --pdf 时自动下载开放获取全文（复用研究线的 OA 判定，不绕付费墙）")
    x.add_argument("--refresh-meta", action="store_true", help="条目已存在时重取元数据")
    x.set_defaults(fn=c_add)

    x = sub.add_parser("note", help="把全文翻译与总结写进中文笔记（## 我的笔记 受字节级保护）")
    x.add_argument("citekey")
    x.add_argument("--kind", default="translation",
                   choices=["translation", "summary", "both", "extend"])
    x.add_argument("--title-zh")
    x.add_argument("--file", help="Markdown 正文文件")
    x.add_argument("--body", help="直接给正文（少量内容时用）")
    x.add_argument("--append", action="store_true", help="追加到现有正文后面，用于后续追问")
    x.set_defaults(fn=c_note)

    x = sub.add_parser("update", help="改阅读状态 / 分类（自动搬 PDF）/ 星级 / 标签 / 中文标题")
    x.add_argument("citekey")
    x.add_argument("--status", choices=["read", "unread"])
    x.add_argument("--rating", type=int)
    x.add_argument("--category")
    x.add_argument("--tags", help="逗号分隔，整体替换")
    x.add_argument("--tag", action="append", help="追加单个标签，可重复")
    x.add_argument("--collections", help="逗号分隔，整体替换")
    x.add_argument("--title-zh")
    x.set_defaults(fn=c_update)

    x = sub.add_parser("remove", help="把一篇移出文献库（笔记与 PDF 默认移到 papers/.trash/）")
    x.add_argument("citekey")
    x.add_argument("--yes", action="store_true", help="确认执行")
    x.add_argument("--delete-files", action="store_true", help="真删文件，不进 .trash/")
    x.set_defaults(fn=c_remove)

    x = sub.add_parser("search", help="中英文全文检索 + 分类/IF/分区组合过滤")
    x.add_argument("query", nargs="?")
    x.add_argument("--category")
    x.add_argument("--jcr-q", dest="jcr_q", help="Q1/Q2/Q3/Q4")
    x.add_argument("--if-min", dest="if_min", type=float)
    x.add_argument("--cas-tier", dest="cas_tier", help="中科院分区的子串匹配，如「化学」或「1区」")
    x.add_argument("--cas-rank", dest="cas_rank", type=int, choices=[1, 2, 3, 4],
                   help="按中科院分区号精确筛（接口返回的是『综合性期刊1区』这种串，用这个更可靠）")
    x.add_argument("--cas-top", dest="cas_top", action="store_true")
    x.add_argument("--status", choices=["read", "unread"])
    x.add_argument("--tag")
    x.add_argument("--sort", default="score",
                   choices=["score", "if", "jci", "year", "added", "citekey", "cas"])
    x.add_argument("--limit", type=int, default=20)
    x.set_defaults(fn=c_search)

    x = sub.add_parser("get", help="读单篇完整元数据与笔记（支持 citekey / 中文标题 / DOI）")
    x.add_argument("citekey")
    x.add_argument("--no-body", action="store_true", help="不返回笔记正文")
    x.set_defaults(fn=c_get)

    x = sub.add_parser("fulltext", help="取可读全文（优先 JATS/TEI，退回 PDF），供翻译与总结通读")
    x.add_argument("citekey")
    x.add_argument("--refresh", action="store_true", help="忽略缓存重新获取并解析")
    x.add_argument("--out", help="写到指定文件，默认 work/fulltext/<citekey>.md")
    x.set_defaults(fn=c_fulltext)

    x = sub.add_parser("metrics", help="不入库直接查期刊 IF 与多体系分区")
    x.add_argument("--journal")
    x.add_argument("--doi")
    x.add_argument("--force", action="store_true", help="忽略缓存重取")
    x.add_argument("--raw", action="store_true", help="打印 EasyScholar 原样返回，用于校正字段别名")
    x.set_defaults(fn=c_metrics)

    x = sub.add_parser("import-jcr", help="导入学校官方 JCR CSV（最高优先级覆盖）")
    x.add_argument("csv")
    x.add_argument("--edition", required=True, help="版本标识，如 2026")
    x.set_defaults(fn=c_import_jcr)

    x = sub.add_parser("enrich", help="批量补齐期刊指标")
    x.add_argument("--scope", default="missing", choices=["missing", "all"])
    x.add_argument("--force", action="store_true")
    x.set_defaults(fn=c_enrich)

    x = sub.add_parser("import-zotero", help="从 Zotero 本地 API 或导出的 .bib 批量迁移")
    x.add_argument("--bib", help="Zotero 导出的 .bib；不给则走本地 API")
    x.add_argument("--collection", help="只导入某个分组（本地 API 的 collection key）")
    x.add_argument("--category", help="统一归到这个分类")
    x.add_argument("--limit", type=int, default=500)
    x.add_argument("--copy-pdf", action="store_true", help="同时复制 Zotero storage 里的 PDF")
    x.set_defaults(fn=c_import_zotero)

    x = sub.add_parser("cite", help="格式化引用输出")
    x.add_argument("citekey", nargs="+")
    x.add_argument("--format", default="markdown", choices=["bibtex", "csl-json", "markdown"])
    x.add_argument("--out")
    x.set_defaults(fn=c_cite)

    x = sub.add_parser("export-bib", help="导出 references.bib")
    x.add_argument("--out")
    x.set_defaults(fn=c_export_bib)

    x = sub.add_parser("sync-base", help="刷新 Literature.base 与 references.bib")
    x.set_defaults(fn=c_sync_base)

    x = sub.add_parser("dedupe", help="查重（默认预览，--apply 执行无损合并）")
    x.add_argument("--apply", action="store_true")
    x.set_defaults(fn=c_dedupe)

    x = sub.add_parser("reindex", help="从 notes/ 与 papers/ 完整重建数据库与全文索引")
    x.set_defaults(fn=c_reindex)

    x = sub.add_parser("check", help="校验重复 DOI、缺失 PDF 与预印本指标合规性")
    x.set_defaults(fn=c_check)

    x = sub.add_parser("explain", help="证据笔记：写入前强校验页码与原文引文")
    x.add_argument("--file", help="证据笔记 JSON")
    x.add_argument("--show", help="打印某个 citekey 已有的证据笔记")
    x.add_argument("--verify-all", action="store_true", help="重跑全部证据笔记的引文校验")
    x.add_argument("--no-strict", action="store_true", help="校验不过也写盘（只用于人工排查）")
    x.set_defaults(fn=c_explain)
    return ap


def main(argv=None) -> int:
    from .library import LitError
    from .metrics import MetricsUnavailable
    from .notes import NotesModified
    from .store import DuplicateDOI
    from .zotero import ZoteroUnavailable

    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except (LitError, DuplicateDOI, MetricsUnavailable, NotesModified, ZoteroUnavailable,
            FileExistsError) as e:
        return _fail(str(e))
    except FileNotFoundError as e:
        return _fail(f"文件不在：{e}", code=2)
    except (ValueError, KeyError) as e:
        return _fail(repr(e), code=2)


if __name__ == "__main__":
    raise SystemExit(main())
