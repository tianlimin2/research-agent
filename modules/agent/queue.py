"""任务队列：agent-loop 模式下，智力任务排在这里，由会话里的 agent 逐个完成。

  ra task next            取下一个待办任务，打印完整说明（任务要求 + 输入 + 输出 schema）
  ra task submit <id> f   提交 JSON；过校验器就入库并触发后续任务，不过就返回错误让 agent 重做

任务只存“重建它所需的参数”（如 doi），提交时从知识库重建 TaskSpec 再校验，
所以校验永远用冻结区的最新规则，agent 无法绕过。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable

from modules.common import trace
from modules.common.config import harness_version, task_config

from .spec import TaskSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, args TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  last_errors TEXT, result TEXT, created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS agent_tasks_status ON agent_tasks(status, id);
"""


@dataclass
class Handler:
    build: Callable[[dict, object], TaskSpec]          # (args, kb) -> TaskSpec
    accept: Callable[[object, dict, object], object]   # (result, args, kb) -> 摘要
    title: Callable[[dict], str]


def _doc(kb, doi):
    doc = kb.get_document(doi)
    if doc is None:
        raise LookupError(f"知识库里没有 {doi} 的原文，先 ra ingest {doi}")
    return doc


# ---------------- 各类任务 ----------------
def _card_build(args, kb):
    from modules.summarizer import card_spec

    return card_spec(_doc(kb, args["doi"]), query=args.get("query"), query_id=args.get("query_id"))


def _card_accept(result, args, kb):
    from modules.kb.relate import candidates
    from modules.summarizer import card_edges

    card, extras = result
    kb.put_card(card)
    kb.add_edges(card["doi"], card_edges(card, extras))
    if card["confidence"] < 0.5:
        kb.enqueue("low_confidence_card", {"doi": card["doi"], "confidence": card["confidence"]}, doi=card["doi"])
    cands = candidates(kb, card)
    follow = []
    if cands:
        follow.append(enqueue(kb, "relate", {"doi": card["doi"], "candidates": [c["doi"] for c in cands]}))
    return {"doi": card["doi"], "stored": True, "follow_up_tasks": follow}


def _relate_build(args, kb):
    from modules.kb.relate import relate_spec

    card = kb.get_card(args["doi"])
    cands = [c for c in (kb.get_card(d) for d in args["candidates"]) if c]
    return relate_spec(card, cands)


def _relate_accept(pairs, args, kb):
    from modules.kb.relate import accept_relations

    flagged = accept_relations(kb, kb.get_card(args["doi"]), pairs)
    return {"flagged_for_review": len(flagged)}


def _oneline_build(args, kb):
    from modules.summarizer import oneline_spec

    return oneline_spec(_doc(kb, args["doi"]), args.get("query"))


def _deep_build(args, kb):
    from modules.summarizer import deep_spec

    return deep_spec(_doc(kb, args["doi"]))


def _store_only(result, args, kb):
    return {"stored_in_task": True}


def _terms_build(args, kb):
    from modules.translator import terms_spec

    sec = tuple(args["sections"]) if args.get("sections") else None
    return terms_spec(_doc(kb, args["doi"]), sec)


def _terms_accept(terms, args, kb):
    from modules.translator import batches, sync_glossary

    sync_glossary(kb, terms, args["doi"])
    doc = _doc(kb, args["doi"])
    sec = tuple(args["sections"]) if args.get("sections") else None
    ids = [enqueue(kb, "translate", {"doi": args["doi"], "para_ids": [p["id"] for p in b]})
           for b in batches(doc.paragraphs(sec))]
    return {"glossary_synced": len(terms), "follow_up_tasks": ids}


def _usable_glossary(kb):
    return [g for g in kb.glossary() if g["status"] != "rejected"]


def _translate_build(args, kb):
    from modules.translator import translate_spec

    return translate_spec(_doc(kb, args["doi"]), args["para_ids"], _usable_glossary(kb))


def _translate_accept(zh, args, kb):
    from modules.translator import accept_translation

    units = accept_translation(_doc(kb, args["doi"]), zh, _usable_glossary(kb), kb)
    return {"translated_paragraphs": len(units)}


HANDLERS: dict[str, Handler] = {
    "card": Handler(_card_build, _card_accept, lambda a: f"结构化卡片 {a['doi']}"),
    "relate": Handler(_relate_build, _relate_accept, lambda a: f"与已有卡片比对 {a['doi']}"),
    "oneline": Handler(_oneline_build, _store_only, lambda a: f"一句话结论 {a['doi']}"),
    "deep": Handler(_deep_build, _store_only, lambda a: f"深度笔记 {a['doi']}"),
    "terms": Handler(_terms_build, _terms_accept, lambda a: f"抽术语 {a['doi']}"),
    "translate": Handler(_translate_build, _translate_accept,
                         lambda a: f"翻译 {a['doi']} {a['para_ids'][0]}–{a['para_ids'][-1]}"),
}


# ---------------- 队列操作 ----------------
def _init(kb):
    kb.db.executescript(SCHEMA)


def enqueue(kb, kind: str, args: dict) -> int:
    if kind not in HANDLERS:
        raise ValueError(f"未知任务类型 {kind}")
    _init(kb)
    a = json.dumps(args, ensure_ascii=False, sort_keys=True)
    row = kb.db.execute("SELECT id FROM agent_tasks WHERE kind=? AND args=? AND status='pending'", (kind, a)).fetchone()
    if row:
        return row["id"]
    with kb.db:
        return kb.db.execute("INSERT INTO agent_tasks (kind, args, created_at, updated_at) VALUES (?,?,?,?)",
                             (kind, a, time.time(), time.time())).lastrowid


def get(kb, task_id: int) -> dict:
    _init(kb)
    r = kb.db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
    if r is None:
        raise LookupError(f"没有任务 #{task_id}")
    d = dict(r)
    d["args"] = json.loads(d["args"])
    d["last_errors"] = json.loads(d["last_errors"]) if d["last_errors"] else []
    d["result"] = json.loads(d["result"]) if d["result"] else None
    return d


def list_tasks(kb, status: str | None = "pending") -> list[dict]:
    _init(kb)
    q = "SELECT id FROM agent_tasks" + (" WHERE status=?" if status else "") + " ORDER BY id"
    return [get(kb, r["id"]) for r in kb.db.execute(q, (status,) if status else ())]


def next_task(kb) -> dict | None:
    ts = list_tasks(kb, "pending")
    return ts[0] if ts else None


def render(kb, task_id: int) -> str:
    t = get(kb, task_id)
    spec = HANDLERS[t["kind"]].build(t["args"], kb)
    head = [f"# 任务 #{t['id']} · {HANDLERS[t['kind']].title(t['args'])}", "",
            f"完成后把 JSON 写进文件，然后运行：`ra task submit {t['id']} <文件>`（或用 `-` 从 stdin 读）。", ""]
    if t["last_errors"]:
        head += ["上一次提交没有通过校验，错误如下，请修正：", *[f"- {e}" for e in t["last_errors"]], ""]
    return "\n".join(head) + "\n" + spec.render()


def submit(kb, task_id: int, output: dict) -> dict:
    t = get(kb, task_id)
    if t["status"] != "pending":
        return {"ok": False, "errors": [f"任务 #{task_id} 状态为 {t['status']}，不能再提交"]}
    h = HANDLERS[t["kind"]]
    spec = h.build(t["args"], kb)
    errors = spec.check(output)
    now = time.time()
    if errors:
        attempts = t["attempts"] + 1
        failed = attempts > task_config(t["kind"]).get("retries", 2)
        with kb.db:
            kb.db.execute("UPDATE agent_tasks SET attempts=?, last_errors=?, status=?, updated_at=? WHERE id=?",
                          (attempts, json.dumps(errors, ensure_ascii=False), "failed" if failed else "pending", now, task_id))
        if failed:
            kb.add_failure(t["kind"], t["args"].get("doi"), harness_version(), errors, output)
        trace.log("agent_task_rejected", task_id=task_id, kind=t["kind"], errors=errors, failed=failed)
        return {"ok": False, "errors": errors, "attempts": attempts, "failed": failed}
    summary = h.accept(spec.finalize(output), t["args"], kb)
    with kb.db:
        kb.db.execute("UPDATE agent_tasks SET status='done', result=?, last_errors=NULL, updated_at=? WHERE id=?",
                      (json.dumps(output, ensure_ascii=False), now, task_id))
    trace.log("agent_task_done", task_id=task_id, kind=t["kind"], args=t["args"], summary=summary)
    return {"ok": True, **(summary or {})}


def run_pending(kb, *, kinds: tuple[str, ...] | None = None, limit: int | None = None) -> list[dict]:
    """有无头执行器时，把队列里的任务交给它跑完。"""
    from . import runtime

    done = []
    while (limit is None or len(done) < limit):
        pend = [t for t in list_tasks(kb, "pending") if not kinds or t["kind"] in kinds]
        if not pend:
            break
        t = pend[0]
        spec = HANDLERS[t["kind"]].build(t["args"], kb)
        try:
            result = runtime.run(spec)
        except runtime.ValidationFailed as e:
            with kb.db:
                kb.db.execute("UPDATE agent_tasks SET status='failed', last_errors=?, updated_at=? WHERE id=?",
                              (json.dumps(e.errors, ensure_ascii=False), time.time(), t["id"]))
            kb.add_failure(t["kind"], t["args"].get("doi"), harness_version(), e.errors, e.output)
            done.append({"id": t["id"], "ok": False, "errors": e.errors})
            continue
        summary = HANDLERS[t["kind"]].accept(result, t["args"], kb)
        with kb.db:
            kb.db.execute("UPDATE agent_tasks SET status='done', result=?, updated_at=? WHERE id=?",
                          (json.dumps(result, ensure_ascii=False, default=str), time.time(), t["id"]))
        done.append({"id": t["id"], "ok": True, **(summary or {})})
    return done
