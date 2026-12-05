"""编排：研究问题 → 检索 → 获取解析 → 排出智力任务（卡片 / 翻译）→ agent 完成 → 入库。

确定性的步骤在这里直接做；需要阅读和判断的步骤排进任务队列：
- agent-loop 模式：由会话里的 agent 用 `ra task next / submit` 完成；
- 无头模式：本函数直接把队列交给无头 agent 跑完。
单篇失败只进失败库 / 人工队列，不中断整批。
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass

from modules.agent import queue, runtime
from modules.common import trace
from modules.kb.store import KB
from modules.parser import fetch_document
from modules.retriever import search
from modules.summarizer.summarize import LowParseConfidence, check_parse


def query_id(question: str) -> str:
    return "q-" + hashlib.sha1(question.strip().encode()).hexdigest()[:10]


@dataclass
class Ingested:
    doi: str
    status: str  # queued | low_parse | error
    detail: str = ""
    tasks: list | None = None


def ingest(kb: KB, meta: dict, question: str | None = None, *, translate: bool = False,
           sections: list[str] | None = None, refresh: bool = False) -> Ingested:
    """获取、解析、存原文，并为这篇论文排出卡片（和翻译）任务。"""
    doi = meta["doi"]
    try:
        doc = fetch_document(meta, refresh=refresh)
        kb.put_document(doc)
        try:
            check_parse(doc)
        except LowParseConfidence as e:
            kb.enqueue("low_parse_confidence", {"doi": doi, "confidence": doc.parse_confidence, "flags": doc.flags}, doi=doi)
            return Ingested(doi, "low_parse", str(e))
        tasks = [queue.enqueue(kb, "card", {"doi": doi, "query": question,
                                            "query_id": query_id(question) if question else None})]
        if translate:
            tasks.append(queue.enqueue(kb, "terms", {"doi": doi, "sections": sections}))
        return Ingested(doi, "queued", f"{doc.fulltext_kind}, {len(doc.sentences())} 句", tasks)
    except Exception as e:  # 单篇失败不中断整批
        trace.log("ingest_error", doi=doi, error=repr(e))
        return Ingested(doi, "error", repr(e))


def run(question: str, *, kb: KB | None = None, queries: list[str] | None = None, top_k: int = 20,
        process_top: int = 10, translate: bool = False) -> dict:
    kb = kb or KB()
    res = search(question, top_k=top_k, queries=queries)
    targets = [p for p in res.papers if p.get("doi")][:process_top]
    ingested = [ingest(kb, m, question, translate=translate) for m in targets]
    finished = []
    if runtime.headless_available():
        finished = queue.run_pending(kb)
    summary = {
        "question": question, "query_id": query_id(question), "queries": res.queries,
        "retrieved": [{"doi": p.get("doi"), "title": p.get("title"), "relevance": p.get("relevance"),
                       "is_oa": p.get("is_oa"), "year": p.get("year")} for p in res.papers],
        "ingested": [asdict(i) for i in ingested],
        "headless_results": finished,
        "pending_tasks": len(queue.list_tasks(kb, "pending")),
        "retrieval_errors": res.errors,
    }
    trace.log("pipeline_done", **{k: v for k, v in summary.items() if k not in ("retrieved",)})
    return summary


def report_markdown(kb: KB, question: str, dois: list[str]) -> str:
    """从知识库里已入库的卡片生成报告（只含已完成的卡片）。"""
    lines = [f"# {question}", ""]
    missing = []
    for doi in dois:
        c = kb.get_card(doi)
        if not c:
            missing.append(doi)
            continue
        rel = c["relevance"]["score"]
        lines += [f"## {c['title']}", "",
                  f"{c['doi']} · {c['venue']} · {c['year']} · {c['fulltext_kind']} · 相关性 {rel} · 置信度 {c['confidence']}", ""]
        for f, label in (("question", "问题"), ("method", "方法"), ("key_result", "结果"), ("limitation", "局限")):
            v = c[f]
            if v["value"]:
                lines.append(f"- **{label}**：{v['value']} `[{', '.join(v['spans'])}]`")
            else:
                lines.append(f"- **{label}**：（空）{v.get('open_question') or ''}")
        for it in kb.queue(kind="kb_contradiction") + kb.queue(kind="kb_duplicate"):
            if it["doi"] == doi:
                p = it["payload"]
                lines.append(f"- ⚠ 与 {p['existing']} {'可能重复' if it['kind'] == 'kb_duplicate' else '可能矛盾'}：{p['explanation']}")
        lines.append("")
    if missing:
        lines += ["## 尚未出卡片", ""] + [f"- {d}" for d in missing]
    return "\n".join(lines)
