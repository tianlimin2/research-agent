"""统一 CLI：ra <命令>。每个模块另有 python -m modules.<模块> 的独立入口。

这是给 agent（Claude Code、Codex 等）用的工具集：确定性的活由命令完成，
需要阅读和判断的活以任务形式交给 agent（ra task next / ra task submit）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _dump(obj) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()


def _doc_for(doi: str, kb):
    from modules.parser import fetch_document

    doc = kb.get_document(doi)
    if doc is None:
        doc = fetch_document({"doi": doi})
        kb.put_document(doc)
    return doc


def _headless() -> bool:
    from modules.agent import runtime

    return runtime.headless_available()


def _print_pending(kb) -> None:
    from modules.agent import queue

    pend = queue.list_tasks(kb, "pending")
    if pend:
        print(f"\n待 agent 完成的任务 {len(pend)} 个。用 `ra task next` 取任务，`ra task submit <id> <文件>` 提交。",
              file=sys.stderr)


# ---------------- 流水线 ----------------
def cmd_run(a):
    from modules import pipeline
    from modules.common import trace
    from modules.kb.store import KB

    kb = KB()
    with trace.run("pipeline") as t:
        s = pipeline.run(a.question, kb=kb, queries=a.query, top_k=a.top, process_top=a.process, translate=a.translate)
    print(f"检索 query：{'; '.join(s['queries'])}")
    for i in s["ingested"]:
        print(f"- {i['doi']}  {i['status']}  {i['detail']}  任务 {i['tasks'] or []}")
    if s["headless_results"]:
        ok = sum(r["ok"] for r in s["headless_results"])
        print(f"无头 agent 完成 {ok}/{len(s['headless_results'])} 个任务。`ra report \"{a.question}\"` 查看报告。")
    _print_pending(kb)
    print(f"trace: {t.path}", file=sys.stderr)


def cmd_ingest(a):
    from modules import pipeline
    from modules.common import trace
    from modules.kb.store import KB

    kb = KB()
    with trace.run("ingest"):
        for doi in a.doi:
            r = pipeline.ingest(kb, {"doi": doi.lower()}, a.question, translate=a.translate, sections=a.section,
                                refresh=a.refresh)
            print(f"- {r.doi}  {r.status}  {r.detail}  任务 {r.tasks or []}")
    _print_pending(kb)


def cmd_report(a):
    from modules import pipeline
    from modules.agent import queue
    from modules.kb.store import KB

    kb = KB()
    qid = pipeline.query_id(a.question)
    dois = [c["doi"] for c in kb.cards() if c["relevance"]["to_query"] == qid]
    dois += [t["args"]["doi"] for t in queue.list_tasks(kb, "pending")
             if t["kind"] == "card" and t["args"].get("query_id") == qid and t["args"]["doi"] not in dois]
    md = pipeline.report_markdown(kb, a.question, dois)
    if a.out:
        Path(a.out).write_text(md, encoding="utf-8")
        print(f"报告：{a.out}")
    else:
        print(md)


# ---------------- 任务队列 ----------------
def cmd_task(a):
    from modules.agent import queue
    from modules.common import trace
    from modules.kb.store import KB

    kb = KB()
    if a.task_cmd == "list":
        for t in queue.list_tasks(kb, None if a.status == "all" else a.status):
            err = f"  （已退回 {t['attempts']} 次）" if t["attempts"] else ""
            print(f"#{t['id']:<4} {t['status']:8s} {queue.HANDLERS[t['kind']].title(t['args'])}{err}")
    elif a.task_cmd in ("next", "show"):
        t = queue.next_task(kb) if a.task_cmd == "next" else queue.get(kb, a.id)
        if t is None:
            print("没有待办任务。")
            return
        text = queue.render(kb, t["id"])
        if a.print:
            print(text)
            return
        # 任务常含整篇原文，写文件让 agent 用文件工具读，避免终端输出被截断
        from core.frozen import REPO_ROOT

        d = REPO_ROOT / "work" / "tasks"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"task-{t['id']}.md"
        path.write_text(text, encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)
        print(f"任务 #{t['id']} · {queue.HANDLERS[t['kind']].title(t['args'])}"
              + (f"（已退回 {t['attempts']} 次）" if t["attempts"] else ""))
        print(f"完整说明与输入：{rel}（{len(text)} 字）")
        print(f"把结果 JSON 写到 work/tasks/task-{t['id']}.json，然后：ra task submit {t['id']} work/tasks/task-{t['id']}.json")
    elif a.task_cmd == "submit":
        raw = sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")
        from modules.agent.executors import ExecutorError, extract_json

        try:
            out = json.loads(raw)
        except json.JSONDecodeError:
            try:
                out = extract_json(raw)
            except ExecutorError as e:
                sys.exit(f"提交内容不是 JSON：{e}")
        with trace.run("task-submit"):
            r = queue.submit(kb, a.id, out)
        _dump(r)
        if not r["ok"]:
            sys.exit(1)
        _print_pending(kb)
    elif a.task_cmd == "result":
        t = queue.get(kb, a.id)
        if a.markdown and t["kind"] == "deep" and t["result"]:
            from modules.summarizer import deep_to_markdown

            print(deep_to_markdown(kb.get_document(t["args"]["doi"]), t["result"]))
        else:
            _dump(t["result"])
    elif a.task_cmd == "run":
        if not _headless():
            sys.exit("当前是 agent-loop 模式，没有无头执行器。加 --executor claude-code，或由会话里的 agent 处理。")
        with trace.run("task-run"):
            _dump(queue.run_pending(kb, kinds=tuple(a.kind) if a.kind else None, limit=a.limit))


# ---------------- 单模块 ----------------
def cmd_summarize(a):
    from modules.agent import queue
    from modules.common import trace
    from modules.kb.store import KB

    kb = KB()
    _doc_for(a.doi, kb)
    args = {"doi": a.doi.lower(), "query": a.query}
    if a.level == "card":
        args["query_id"] = None
    tid = queue.enqueue(kb, a.level, args)
    if not _headless():
        print(f"已排出任务 #{tid}。`ra task show {tid}` 查看，完成后 `ra task submit {tid} <文件>`。")
        return
    with trace.run(f"summarize-{a.level}"):
        queue.run_pending(kb, kinds=(a.level, "relate"))
    t = queue.get(kb, tid)
    if a.level == "deep" and t["result"]:
        from modules.summarizer import deep_to_markdown

        print(deep_to_markdown(kb.get_document(t["args"]["doi"]), t["result"]))
    elif a.level == "card":
        _dump(kb.get_card(a.doi.lower()))
    else:
        _dump(t["result"])


def cmd_translate(a):
    from modules.agent import queue
    from modules.common import trace
    from modules.kb.store import KB
    from modules.translator import to_markdown

    kb = KB()
    doc = _doc_for(a.doi, kb)
    if a.export:
        md = to_markdown(doc, kb.translations(doc.doi))
        if a.out:
            Path(a.out).write_text(md, encoding="utf-8")
            print(f"双语对照：{a.out}")
        else:
            print(md)
        return
    tid = queue.enqueue(kb, "terms", {"doi": doc.doi, "sections": a.section})
    if not _headless():
        print(f"已排出抽术语任务 #{tid}；提交后会自动排出逐段翻译任务。全部完成后 `ra translate {doc.doi} --export`。")
        return
    with trace.run("translate"):
        queue.run_pending(kb, kinds=("terms", "translate"))
    print(to_markdown(doc, kb.translations(doc.doi)))


# ---------------- 知识库 ----------------
def cmd_kb(a):
    from modules.common.config import harness_version
    from modules.kb.store import KB

    kb = KB()
    if a.kb_cmd == "search":
        for c in kb.search(a.query, a.limit):
            print(f"{c['_score']:.2f}  {c['doi']}  {c['title'][:80]}\n      {c['key_result']['value']}")
    elif a.kb_cmd == "card":
        _dump(kb.get_card(a.doi))
    elif a.kb_cmd == "queue":
        for it in kb.queue(kind=a.kind):
            print(f"#{it['id']} [{it['kind']}] {it['doi'] or ''} {json.dumps(it['payload'], ensure_ascii=False)[:200]}")
    elif a.kb_cmd == "resolve":
        kb.resolve(a.id, a.resolution)
    elif a.kb_cmd == "failures":
        for f in kb.failures(a.limit):
            print(f"#{f['id']} {f['stage']} {f['doi']} {f['harness_version']}\n   " + "\n   ".join(f["errors"][:4]))
    elif a.kb_cmd == "glossary":
        for g in kb.glossary(a.status):
            t = "（不译）" if g["do_not_translate"] else g["zh"]
            print(f"{g['status']:9s} v{g['version']}  {g['en']} → {t}")
    elif a.kb_cmd == "lock":
        old = kb.glossary_get(a.en) or {"en": a.en, "note": None, "first_seen": None}
        new = {**old, "zh": None if a.keep_english else (a.zh or old.get("zh")), "status": "locked",
               "do_not_translate": bool(a.keep_english)}
        new.pop("version", None)
        _dump(kb.glossary_put(new, actor="human"))
    elif a.kb_cmd == "reject":
        old = kb.glossary_get(a.en)
        if not old:
            sys.exit(f"没有词条 {a.en}")
        new = {**old, "status": "rejected"}
        new.pop("version", None)
        _dump(kb.glossary_put(new, actor="human"))
    elif a.kb_cmd == "rework":
        card = kb.get_card(a.doi)
        if not card:
            sys.exit(f"没有 {a.doi} 的卡片")
        before = card[a.field]
        after = json.loads(a.value)
        card[a.field] = after
        kb.put_card(card)  # 人工修改同样要过校验器
        kb.record_rework(a.doi, a.field, before, after, a.note)
        print("已记录返工")
    elif a.kb_cmd == "stale":
        for d in kb.stale_cards(harness_version()):
            print(d)
    elif a.kb_cmd == "stats":
        _dump({"harness_version": harness_version(), "cards": len(kb.cards()),
               "open_queue": len(kb.queue()), "rework_per_10_cards": kb.rework_stats()})


# ---------------- 评测 ----------------
def cmd_eval(a):
    from core import runner

    if a.eval_cmd == "run":
        if not _headless():
            sys.exit("评测需要无头 agent：加 --executor claude-code（裁判固定为独立的无头 agent）。")
        suites = [a.suite] if a.suite else list(runner.SUITES)
        for s in suites:
            if not runner.load_cases(a.split, s):
                print(f"{s}: eval/{a.split}/{s}.jsonl 为空，跳过", file=sys.stderr)
                continue
            r = runner.run_repeated(s, a.split, a.repeats, allow_holdout=a.allow_holdout)
            if a.record:
                runner.record(r, note=a.note)
            for k, v in r["metrics"].items():
                target, sign = runner.TARGETS[k]
                ok = v is not None and sign * (v - target) >= 0
                print(f"{'✓' if ok else '✗'} {k:36s} {v}  (噪声 {r['noise'][k]}, 目标 {'≥' if sign > 0 else '≤'} {target}, n={r['n']})")
            if a.verbose:
                _dump(r["per_case"][0])
    elif a.eval_cmd == "snapshot":
        from modules.parser import fetch_document

        for split in ("dev", "holdout"):
            d = runner.EVAL_DIR / split / "docs"
            for c in runner.load_cases(split, "summary"):
                p = d / f"{c['id']}.json"
                if p.exists() and not a.refresh:
                    continue
                doc = fetch_document({"doi": c["doi"]}, refresh=a.refresh)
                d.mkdir(parents=True, exist_ok=True)
                p.write_text(doc.to_json(), encoding="utf-8")
                print(f"{split}/{c['id']}: {doc.fulltext_kind} {len(doc.spans)} spans")
    elif a.eval_cmd == "history":
        for r in runner.history(a.metric):
            print(f"{r['ts']} {r['split']:7s} {r['harness_version']} {r['metric']:36s} {r['value']} ±{r['noise']} n={r['n']} {r.get('note') or ''}")
    elif a.eval_cmd == "audit":
        p = Path(a.file)
        rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        for r in rows:
            if "human_agrees" in r:
                continue
            print("\n" + json.dumps(r["payload"], ensure_ascii=False, indent=1))
            print(f"judge 判定：{json.dumps(r['judge'], ensure_ascii=False)}")
            ans = input("同意 judge 吗？[y/n/q] ").strip().lower()
            if ans == "q":
                break
            r["human_agrees"] = ans == "y"
        p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        s = runner.summarize_judge_audit(p)
        print(s)
        if s["judge_accuracy"] is not None:
            runner.record({"metrics": {"judge.accuracy": round(s["judge_accuracy"], 4)}, "noise": {}, "values": {},
                           "harness_version": rows[0].get("harness_version"), "split": "audit",
                           "n": s["reviewed"], "repeats": 1}, note=p.name)


# ---------------- RSI ----------------
def cmd_rsi(a):
    from rsi import controller

    if a.rsi_cmd in ("propose", "evaluate", "round") and not _headless():
        sys.exit("RSI 需要无头 agent：加 --executor claude-code。")
    if a.rsi_cmd == "propose":
        from modules.kb.store import KB

        print(controller.propose(a.metric, kb=KB()))
    elif a.rsi_cmd == "evaluate":
        _dump(controller.evaluate(a.id))
    elif a.rsi_cmd == "merge":
        print(controller.merge(a.id, commit=not a.no_commit))
    elif a.rsi_cmd == "round":
        from modules.kb.store import KB

        _dump(controller.round_(a.metric, n=a.n, kb=KB()))
    elif a.rsi_cmd == "list":
        for d in sorted(controller.PROPOSALS.glob("*/proposal.json")):
            p = json.loads(d.read_text(encoding="utf-8"))
            print(f"{p['id']}  {p['status']:9s} {p['metric']:34s} {p['target_file']}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ra", description="研究 agent 的工具集：文献检索 / 解析 / 翻译 / 总结 / 入库")
    ap.add_argument("--executor", choices=["agent-loop", "claude-code", "command"],
                    help="覆盖 routing.yaml 的执行方式（agent-loop：任务交给会话里的 agent；claude-code：无头 claude -p）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="研究问题 → 检索 → 解析 → 排出卡片任务（无头模式下直接完成）")
    r.add_argument("question")
    r.add_argument("--query", action="append", help="英文检索 query（agent-loop 下由 agent 自己写），可重复")
    r.add_argument("--top", type=int, default=20, help="检索保留多少篇")
    r.add_argument("--process", type=int, default=10, help="对排名前几篇做全文解析并排出卡片任务")
    r.add_argument("--translate", action="store_true")
    r.set_defaults(fn=cmd_run)

    g = sub.add_parser("search", help="M1：检索（等同 python -m modules.retriever）")
    g.add_argument("rest", nargs=argparse.REMAINDER)
    g.set_defaults(fn=lambda a: __import__("modules.retriever.__main__", fromlist=["main"]).main(a.rest))

    i = sub.add_parser("ingest", help="获取解析指定 DOI 并排出卡片任务")
    i.add_argument("doi", nargs="+")
    i.add_argument("--question", help="研究问题（用于卡片的相关性打分和报告归组）")
    i.add_argument("--translate", action="store_true")
    i.add_argument("--section", action="append")
    i.add_argument("--refresh", action="store_true")
    i.set_defaults(fn=cmd_ingest)

    rp = sub.add_parser("report", help="按研究问题汇总已入库的卡片")
    rp.add_argument("question")
    rp.add_argument("--out")
    rp.set_defaults(fn=cmd_report)

    tk = sub.add_parser("task", help="智力任务队列（agent 用）")
    ts = tk.add_subparsers(dest="task_cmd", required=True)
    x = ts.add_parser("list"); x.add_argument("--status", default="pending", choices=["pending", "done", "failed", "all"])
    x = ts.add_parser("next", help="取下一个待办任务，完整说明写到 work/tasks/task-<id>.md")
    x.add_argument("--print", action="store_true", help="直接打印完整说明")
    x = ts.add_parser("show"); x.add_argument("id", type=int); x.add_argument("--print", action="store_true")
    x = ts.add_parser("submit", help="提交任务结果（JSON 文件，或 - 读 stdin）"); x.add_argument("id", type=int); x.add_argument("file")
    x = ts.add_parser("result"); x.add_argument("id", type=int); x.add_argument("--markdown", action="store_true")
    x = ts.add_parser("run", help="把待办任务交给无头 agent 跑完"); x.add_argument("--kind", action="append"); x.add_argument("--limit", type=int)
    tk.set_defaults(fn=cmd_task)

    s = sub.add_parser("summarize", help="M4：一句话 / 卡片 / 深度笔记")
    s.add_argument("doi")
    s.add_argument("--level", choices=["oneline", "card", "deep"], default="card")
    s.add_argument("--query")
    s.set_defaults(fn=cmd_summarize)

    t = sub.add_parser("translate", help="M3：段级双语对照")
    t.add_argument("doi")
    t.add_argument("--section", action="append", help="只翻译这些章节（abstract/methods/results/...），可重复")
    t.add_argument("--export", action="store_true", help="导出已完成的双语对照")
    t.add_argument("--out")
    t.set_defaults(fn=cmd_translate)

    k = sub.add_parser("kb", help="M5：知识库")
    ks = k.add_subparsers(dest="kb_cmd", required=True)
    x = ks.add_parser("search"); x.add_argument("query"); x.add_argument("--limit", type=int, default=10)
    x = ks.add_parser("card"); x.add_argument("doi")
    x = ks.add_parser("queue"); x.add_argument("--kind")
    x = ks.add_parser("resolve"); x.add_argument("id", type=int); x.add_argument("resolution")
    x = ks.add_parser("failures"); x.add_argument("--limit", type=int, default=20)
    x = ks.add_parser("glossary"); x.add_argument("--status", choices=["locked", "candidate", "rejected"])
    x = ks.add_parser("lock", help="人工锁定词条"); x.add_argument("en"); x.add_argument("--zh"); x.add_argument("--keep-english", action="store_true")
    x = ks.add_parser("reject", help="人工否决词条"); x.add_argument("en")
    x = ks.add_parser("rework", help="人工修正卡片字段并记录返工")
    x.add_argument("doi"); x.add_argument("field", choices=["question", "method", "key_result", "limitation"])
    x.add_argument("value", help='JSON，如 \'{"value": "...", "spans": ["s12"]}\''); x.add_argument("--note")
    ks.add_parser("stale", help="列出由旧版 harness 生成、需要重跑的卡片")
    ks.add_parser("stats")
    k.set_defaults(fn=cmd_kb)

    lt = sub.add_parser("lit", help="文献管理：入库归档 / 期刊指标 / 全文检索 / 阅读状态 / Obsidian 视图")
    lt.add_argument("rest", nargs=argparse.REMAINDER)
    lt.set_defaults(fn=lambda a: sys.exit(__import__("modules.lit.cli", fromlist=["main"]).main(a.rest)))

    e = sub.add_parser("eval", help="M6：评测")
    es = e.add_subparsers(dest="eval_cmd", required=True)
    x = es.add_parser("run")
    x.add_argument("--suite", choices=["retrieval", "translation", "summary"])
    x.add_argument("--split", choices=["dev", "holdout"], default="dev")
    x.add_argument("--repeats", type=int, default=3)
    x.add_argument("--record", action="store_true", help="写入 eval/scores.jsonl")
    x.add_argument("--allow-holdout", action="store_true")
    x.add_argument("--note")
    x.add_argument("-v", "--verbose", action="store_true")
    x = es.add_parser("snapshot", help="为 summary 用例抓取并冻结原文快照"); x.add_argument("--refresh", action="store_true")
    x = es.add_parser("history"); x.add_argument("--metric")
    x = es.add_parser("audit", help="人工复核 judge 抽样"); x.add_argument("file")
    e.set_defaults(fn=cmd_eval)

    q = sub.add_parser("rsi", help="RSI 回路")
    qs = q.add_subparsers(dest="rsi_cmd", required=True)
    x = qs.add_parser("propose"); x.add_argument("--metric")
    x = qs.add_parser("evaluate"); x.add_argument("id")
    x = qs.add_parser("merge"); x.add_argument("id"); x.add_argument("--no-commit", action="store_true")
    x = qs.add_parser("round"); x.add_argument("--metric"); x.add_argument("-n", type=int, default=1)
    qs.add_parser("list")
    q.set_defaults(fn=cmd_rsi)
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if a.executor:
        os.environ["RA_EXECUTOR"] = a.executor
    a.fn(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
