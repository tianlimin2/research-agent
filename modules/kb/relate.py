"""入库时的关联更新：找出与已有卡片矛盾或重复的结论，排进人工队列。

候选查找（FTS）是确定性的；“是否矛盾/重复”的判断是一个 TaskSpec，由 agent 完成。
"""
from __future__ import annotations

from modules.agent import runtime
from modules.agent.spec import TaskSpec
from modules.common import trace
from modules.common.config import prompt

from .store import KB

RELATE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["pairs"],
    "properties": {
        "pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["other_doi", "relation", "explanation"],
                "properties": {
                    "other_doi": {"type": "string"},
                    "relation": {"enum": ["duplicate", "contradiction", "supports", "extends", "unrelated"]},
                    "explanation": {"type": "string"},
                },
            },
        }
    },
}


def _brief(c: dict) -> str:
    return "\n".join(
        f"  {f}: {c[f]['value']}" for f in ("question", "method", "key_result", "limitation") if c[f]["value"]
    )


def candidates(kb: KB, card: dict, max_candidates: int = 6) -> list[dict]:
    q = " ".join(filter(None, [card["key_result"]["value"], card["question"]["value"]]))
    return [c for c in kb.search(q, limit=max_candidates + 1) if c["doi"] != card["doi"]][:max_candidates]


def relate_spec(card: dict, cands: list[dict]) -> TaskSpec:
    user = (
        f"新入库论文 {card['doi']}《{card['title']}》:\n{_brief(card)}\n\n已有论文：\n\n"
        + "\n\n".join(f"{c['doi']}《{c['title']}》:\n{_brief(c)}" for c in cands)
    )
    allowed = {c["doi"] for c in cands}
    return TaskSpec(
        "relate", prompt("kb_relate"), user, RELATE_SCHEMA,
        lambda o: [f"other_doi 不在候选里: {p['other_doi']}" for p in o["pairs"] if p["other_doi"] not in allowed],
        lambda o: o["pairs"], {"doi": card["doi"]},
    )


def accept_relations(kb: KB, card: dict, pairs: list[dict]) -> list[dict]:
    flagged = []
    for p in pairs:
        if p["relation"] != "unrelated":
            kb.add_edges(card["doi"], [{"src_type": "paper", "src": card["doi"], "rel": p["relation"],
                                        "dst_type": "paper", "dst": p["other_doi"]}])
        if p["relation"] in ("duplicate", "contradiction"):
            kb.enqueue(f"kb_{p['relation']}", {"new": card["doi"], "existing": p["other_doi"],
                                               "explanation": p["explanation"]}, doi=card["doi"])
            flagged.append(p)
    trace.log("kb_relate", doi=card["doi"], pairs=pairs, flagged=flagged)
    return flagged


def relate_new_card(kb: KB, card: dict, *, max_candidates: int = 6) -> list[dict]:
    """无头执行。没有候选时不需要 agent。"""
    cands = candidates(kb, card, max_candidates)
    if not cands:
        return []
    return accept_relations(kb, card, runtime.run(relate_spec(card, cands)))
