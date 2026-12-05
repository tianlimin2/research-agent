"""M3 翻译器：抽术语 → 查表 → 缺失项入待确认队列 → 锁定译法 → 按段翻译 → 质量闸。

这里不调用模型。抽术语、逐段翻译、回译各是一个 TaskSpec，由 agent 完成。
输出段级双语对照（TranslationUnit），不是纯中文。
"""
from __future__ import annotations

import random
import re

from core.validators import term_consistency, validate_translation_unit
from modules.agent import runtime
from modules.agent.spec import TaskSpec
from modules.common import trace
from modules.common.config import harness_version, prompt, routing
from modules.parser.document import ParsedDoc

TERM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["terms"],
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["en", "zh", "do_not_translate", "note"],
                "properties": {
                    "en": {"type": "string"},
                    "zh": {"type": ["string", "null"]},
                    "do_not_translate": {"type": "boolean"},
                    "note": {"type": ["string", "null"]},
                },
            },
        }
    },
}

TRANSLATE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["units"],
    "properties": {
        "units": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["span_id", "zh"],
                "properties": {"span_id": {"type": "string"}, "zh": {"type": "string"}},
            },
        }
    },
}

BACK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["en"],
    "properties": {"en": {"type": "string"}},
}


# ---------------- 术语 ----------------
def terms_spec(doc: ParsedDoc, sections: tuple[str, ...] | None = None) -> TaskSpec:
    paras = doc.paragraphs(sections)
    text = "\n\n".join(p["text"] for p in paras)

    def finalize(o):
        seen, terms = set(), []
        for t in o["terms"]:
            k = t["en"].strip().lower()
            if k and k not in seen:
                seen.add(k)
                terms.append(t)
        return terms

    return TaskSpec("terms", prompt("term_extract"), text, TERM_SCHEMA, lambda o: [], finalize,
                    {"doi": doc.doi, "sections": list(sections) if sections else None})


def sync_glossary(kb, terms: list[dict], doi: str) -> list[dict]:
    """查表；缺失项以 candidate 写入并排进人工队列。返回本篇可用的词条（locked + candidate）。"""
    usable = []
    for t in terms:
        g = kb.glossary_get(t["en"]) if kb else None
        if g is None:
            g = {"en": t["en"].strip(), "zh": None if t["do_not_translate"] else t["zh"], "status": "candidate",
                 "do_not_translate": t["do_not_translate"], "note": t["note"], "first_seen": doi}
            if kb:
                g = kb.glossary_put(g, actor="agent")
                kb.enqueue("glossary_candidate", g, doi=doi)
            else:
                g["version"] = 1
        if g["status"] != "rejected":
            usable.append(g)
    return usable


def _mentions(text: str, term: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text, flags=re.IGNORECASE) is not None


def glossary_for(text: str, entries: list[dict]) -> list[dict]:
    """只保留在这段文字里出现过的非否决词条。"""
    return [g for g in entries if g["status"] != "rejected" and _mentions(text, g["en"])]


def _glossary_block(entries: list[dict]) -> str:
    lines = []
    for g in sorted(entries, key=lambda g: (g["status"] != "locked", g["en"].lower())):
        tag = "锁定" if g["status"] == "locked" else "暂定"
        target = "保留英文原文" if g["do_not_translate"] else g["zh"]
        lines.append(f"- {g['en']} → {target}（{tag}）")
    return "\n".join(lines) or "（无）"


# ---------------- 逐段翻译 ----------------
def batches(paras: list[dict], max_chars: int | None = None) -> list[list[dict]]:
    max_chars = max_chars or routing()["translation"]["batch_chars"]
    out, cur, n = [], [], 0
    for p in paras:
        if cur and n + len(p["text"]) > max_chars:
            out.append(cur)
            cur, n = [], 0
        cur.append(p)
        n += len(p["text"])
    if cur:
        out.append(cur)
    return out


def translate_spec(doc_or_paras, para_ids: list[str] | None, glossary: list[dict]) -> TaskSpec:
    """doc_or_paras：ParsedDoc（配合 para_ids）或段落列表。finalize 返回 {span_id: zh}。"""
    if isinstance(doc_or_paras, ParsedDoc):
        idx = doc_or_paras.span_index()
        batch = [idx[i] for i in para_ids]
        doi = doc_or_paras.doi
    else:
        batch, doi = list(doc_or_paras), None
    by_id = {p["id"]: p for p in batch}
    text = "\n\n".join(p["text"] for p in batch)
    gl = glossary_for(text, glossary)
    locked = [g for g in gl if g["status"] == "locked"]
    instructions = prompt("translate") + "\n\n# 本批术语表\n\n" + _glossary_block(gl)
    user = "\n\n".join(f"[{p['id']}] ({p['section']})\n{p['text']}" for p in batch)

    def check(o):
        errs = []
        got = {u["span_id"] for u in o["units"]}
        if missing := [i for i in by_id if i not in got]:
            errs.append(f"缺少这些段落的译文: {missing}")
        for u in o["units"]:
            src = by_id.get(u["span_id"])
            if src is None:
                errs.append(f"未知段落编号 {u['span_id']}")
                continue
            _, _, misses = term_consistency(src["text"], u["zh"], locked)
            if misses:
                errs.append(f"{u['span_id']}: 锁定术语未按术语表翻译: {misses}")
        return errs

    return TaskSpec("translate", instructions, user, TRANSLATE_SCHEMA, check,
                    lambda o: {u["span_id"]: u["zh"] for u in o["units"] if u["span_id"] in by_id},
                    {"doi": doi, "para_ids": list(by_id)})


def backtranslate_spec(zh: str) -> TaskSpec:
    return TaskSpec("backtranslate", prompt("backtranslate"), zh, BACK_SCHEMA, lambda o: [], lambda o: o["en"])


def accept_translation(doc: ParsedDoc, zh: dict[str, str], glossary: list[dict], kb=None,
                       sims: dict[str, float] | None = None) -> list[dict]:
    """把一批译文变成 TranslationUnit，过冻结区校验器后入库。"""
    idx = doc.span_index()
    hv = harness_version()
    units = []
    for pid, text_zh in zh.items():
        p = idx[pid]
        gl = glossary_for(p["text"], glossary)
        locked = [g for g in gl if g["status"] == "locked"]
        _, hits, _ = term_consistency(p["text"], text_zh, gl)
        unit = {"span_id": pid, "en": p["text"], "zh": text_zh, "glossary_hits": hits,
                "term_consistency": term_consistency(p["text"], text_zh, locked)[0],
                "backtranslation_sim": (sims or {}).get(pid)}
        v = validate_translation_unit(unit, p["text"], locked)
        if not v.ok:
            if kb:
                kb.add_failure("translate", doc.doi, hv, v.errors, unit)
            trace.log("translation_rejected", doi=doc.doi, span_id=pid, errors=v.errors)
            continue
        if kb:
            kb.put_translation(doc.doi, unit, hv)
        units.append(unit)
    return units


def translate_document(doc: ParsedDoc, kb=None, *, sections: tuple[str, ...] | None = None,
                       backtranslation_rate: float | None = None, seed: int = 0) -> list[dict]:
    """无头执行整篇翻译（需要 claude-code / command 执行器）。"""
    from core.judge import judge_similarity

    paras = doc.paragraphs(sections)
    if not paras:
        return []
    terms = runtime.run(terms_spec(doc, sections))
    glossary = sync_glossary(kb, terms, doc.doi)
    if kb is not None:  # 已锁定但本篇没被抽出的词条也要生效
        have = {g["en"].lower() for g in glossary}
        glossary += [g for g in kb.glossary("locked") if g["en"].lower() not in have]
    rate = routing()["translation"]["backtranslation_sample_rate"] if backtranslation_rate is None else backtranslation_rate
    rng = random.Random(seed)
    units = []
    for b in batches(paras):
        zh = runtime.run(translate_spec(doc, [p["id"] for p in b], glossary))
        sims = {pid: judge_similarity(doc.span_index()[pid]["text"], runtime.run(backtranslate_spec(z)))
                for pid, z in zh.items() if rate > 0 and rng.random() < rate}
        units += accept_translation(doc, zh, glossary, kb, sims)
    trace.log("translated", doi=doc.doi, n=len(units), n_paragraphs=len(paras))
    return units


def to_markdown(doc: ParsedDoc, units: list[dict]) -> str:
    lines = [f"# {doc.title}", "", f"{doc.doi} · 段级双语对照", ""]
    cur = None
    sec_of = {p["id"]: p["section"] for p in doc.paragraphs()}
    for u in sorted(units, key=lambda u: int(u["span_id"][1:])):
        if sec_of.get(u["span_id"]) != cur:
            cur = sec_of.get(u["span_id"])
            lines += [f"## {cur}", ""]
        lines += [f"<sub>{u['span_id']}</sub>", "", u["en"], "", f"> {u['zh']}", ""]
    return "\n".join(lines)
