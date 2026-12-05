"""M4 总结器：一句话结论 / 结构化卡片 / 深度笔记。

这里不调用模型。每档总结定义为一个 TaskSpec（说明 + 输入 + 输出 schema + 校验器），
由 agent 完成：会话里的 agent 经任务队列做，或无头 agent 经 runtime.run 做。

硬规则：每个字段带 span 引用；不确定就留空并写 open_question，禁止补全。
卡片在接受前过冻结区校验器，不过就带着错误让 agent 重做。
"""
from __future__ import annotations

from core.validators import validate_paper_card
from modules.agent import runtime
from modules.agent.spec import TaskSpec
from modules.common import trace
from modules.common.config import harness_version, prompt, routing
from modules.parser.document import ParsedDoc

FIELDS = ("question", "method", "key_result", "limitation")


class LowParseConfidence(RuntimeError):
    pass


def render_spans(doc: ParsedDoc, max_chars: int = 600_000) -> str:
    """把句级 Span 按章节渲染成 `[s12] 句子`，模型只能引用这里出现的 id。"""
    out, cur, n = [], None, 0
    for s in doc.sentences():
        if s["section"] != cur:
            cur = s["section"]
            out.append(f"\n## {cur}")
        line = f"[{s['id']}] {s['text']}"
        n += len(line)
        if n > max_chars:
            out.append("[……原文过长，后续内容未提供……]")
            break
        out.append(line)
    return "\n".join(out).strip()


def _header(doc: ParsedDoc) -> str:
    flags = f"\n解析标记：{', '.join(doc.flags)}" if doc.flags else ""
    return (f"DOI: {doc.doi}\n标题: {doc.title}\n年份: {doc.year}\n期刊: {doc.venue}\n"
            f"全文类型: {doc.fulltext_kind}{flags}")


def _field_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["value", "spans", "open_question"],
        "properties": {
            "value": {"type": ["string", "null"]},
            "spans": {"type": "array", "items": {"type": "string"}},
            "open_question": {"type": ["string", "null"]},
        },
    }


CARD_LLM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [*FIELDS, "confidence", "relevance", "concepts", "methods_used"],
    "properties": {
        **{f: _field_schema() for f in FIELDS},
        "confidence": {"type": "number"},
        "relevance": {"type": ["number", "null"]},
        "concepts": {"type": "array", "items": {"type": "string"}},
        "methods_used": {"type": "array", "items": {"type": "string"}},
    },
}


def check_parse(doc: ParsedDoc) -> None:
    thr = routing()["summary"]["min_parse_confidence"]
    if doc.parse_confidence < thr:
        raise LowParseConfidence(f"{doc.doi}: 解析置信度 {doc.parse_confidence} < {thr}，不进自动总结管道")


def assemble_card(doc: ParsedDoc, out: dict, query_id: str | None) -> dict:
    card = {
        "doi": doc.doi, "title": doc.title, "year": doc.year, "venue": doc.venue,
        "source": doc.source or "unknown", "fulltext_kind": doc.fulltext_kind,
    }
    for f in FIELDS:
        fv = dict(out[f])
        if fv.get("open_question") is None:
            fv.pop("open_question", None)
        # 规范化：空字符串视为空值
        if isinstance(fv.get("value"), str) and not fv["value"].strip():
            fv["value"] = None
        card[f] = fv
    rel = out.get("relevance")
    card["relevance"] = {"score": None if rel is None else max(0.0, min(1.0, rel)), "to_query": query_id}
    card["confidence"] = max(0.0, min(1.0, out["confidence"]))
    card["harness_version"] = harness_version()
    return card


def card_spec(doc: ParsedDoc, *, query: str | None = None, query_id: str | None = None) -> TaskSpec:
    """finalize 返回 (PaperCard, extras)；extras 含 concepts / methods_used，用于知识库关系边。"""
    check_parse(doc)
    idx = doc.span_index()
    user = _header(doc)
    if query:
        user += f"\n\n检索问题（用于 relevance 打分）：{query}"
    else:
        user += "\n\n没有检索问题，relevance 填 null。"
    user += "\n\n# 原文（句级编号）\n\n" + render_spans(doc)

    def check(o: dict) -> list[str]:
        return validate_paper_card(assemble_card(doc, o, query_id), idx, doc.text).errors

    def finalize(o: dict):
        card = assemble_card(doc, o, query_id)
        extras = {"concepts": o["concepts"], "methods_used": o["methods_used"]}
        trace.log("card", doi=doc.doi, card=card, extras=extras)
        return card, extras

    return TaskSpec("card", prompt("summarize_card"), user, CARD_LLM_SCHEMA, check, finalize,
                    {"doi": doc.doi, "query": query, "query_id": query_id})


def summarize_card(doc: ParsedDoc, *, query: str | None = None, query_id: str | None = None,
                   kb=None) -> tuple[dict, dict]:
    """无头执行（需要 claude-code / command 执行器）。"""
    try:
        return runtime.run(card_spec(doc, query=query, query_id=query_id))
    except runtime.ValidationFailed as e:
        if kb is not None:
            kb.add_failure("card", doc.doi, harness_version(), e.errors, e.output)
        raise


def card_edges(card: dict, extras: dict) -> list[dict]:
    edges = []
    for c in extras.get("concepts", []):
        edges.append({"src_type": "paper", "src": card["doi"], "rel": "studies", "dst_type": "concept", "dst": c})
    for m in extras.get("methods_used", []):
        edges.append({"src_type": "paper", "src": card["doi"], "rel": "uses_method", "dst_type": "method", "dst": m})
        for c in extras.get("concepts", []):
            edges.append({"src_type": "method", "src": m, "rel": "applied_to", "dst_type": "concept", "dst": c})
    return edges


# ---------------- 一句话结论 ----------------
ONELINE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sentence", "spans", "read_recommendation"],
    "properties": {
        "sentence": {"type": ["string", "null"]},
        "spans": {"type": "array", "items": {"type": "string"}},
        "read_recommendation": {"enum": ["must_read", "skim", "skip", "unsure"]},
    },
}


def oneline_spec(doc: ParsedDoc, query: str | None = None) -> TaskSpec:
    check_parse(doc)
    idx = doc.span_index()
    # 筛论文只需要摘要 + 结果 + 讨论，省上下文
    keep = {"title", "abstract", "results", "discussion", "conclusion"}
    sub = ParsedDoc(**{**doc.__dict__, "spans": [s for s in doc.spans if s["section"] in keep] or doc.spans})
    user = _header(doc) + (f"\n\n研究问题：{query}" if query else "") + "\n\n# 原文\n\n" + render_spans(sub, 120_000)

    def check(o):
        errs = [f"引用了不存在的 span {s}" for s in o["spans"] if s not in idx]
        if o["sentence"] and not o["spans"]:
            errs.append("结论必须带 span 引用")
        return errs

    return TaskSpec("oneline", prompt("summarize_oneline"), user, ONELINE_SCHEMA, check,
                    lambda o: {"doi": doc.doi, **o, "harness_version": harness_version()},
                    {"doi": doc.doi, "query": query})


def summarize_oneline(doc: ParsedDoc, query: str | None = None) -> dict:
    return runtime.run(oneline_spec(doc, query))


# ---------------- 深度笔记 ----------------
DEEP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sections", "open_questions"],
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["heading", "points"],
                "properties": {
                    "heading": {"type": "string"},
                    "points": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "spans"],
                            "properties": {"text": {"type": "string"}, "spans": {"type": "array", "items": {"type": "string"}}},
                        },
                    },
                },
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
    },
}


def deep_spec(doc: ParsedDoc) -> TaskSpec:
    check_parse(doc)
    idx = doc.span_index()
    user = _header(doc) + "\n\n# 原文（句级编号）\n\n" + render_spans(doc)

    def check(o):
        errs = []
        for sec in o["sections"]:
            for p in sec["points"]:
                if not p["spans"]:
                    errs.append(f"「{sec['heading']}」中的要点没有 span 引用: {p['text'][:40]}")
                errs += [f"引用了不存在的 span {s}" for s in p["spans"] if s not in idx]
        return errs

    return TaskSpec("deep", prompt("summarize_deep"), user, DEEP_SCHEMA, check,
                    lambda o: {"doi": doc.doi, **o, "harness_version": harness_version()}, {"doi": doc.doi})


def summarize_deep(doc: ParsedDoc) -> dict:
    return runtime.run(deep_spec(doc))


def deep_to_markdown(doc: ParsedDoc, note: dict) -> str:
    idx = doc.span_index()
    lines = [f"# {doc.title}", "", f"{doc.doi} · {doc.venue} · {doc.year} · 全文类型 {doc.fulltext_kind}", ""]
    for sec in note["sections"]:
        lines += [f"## {sec['heading']}", ""]
        for p in sec["points"]:
            refs = ", ".join(p["spans"])
            lines.append(f"- {p['text']}  `[{refs}]`")
            for sid in p["spans"][:2]:
                lines.append(f"  > {idx[sid]['text']}")
        lines.append("")
    if note["open_questions"]:
        lines += ["## 待确认问题", ""] + [f"- {q}" for q in note["open_questions"]]
    return "\n".join(lines)
