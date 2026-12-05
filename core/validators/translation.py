"""翻译校验与术语一致率（全自动指标）。"""
from __future__ import annotations

import re

from .result import ValidationResult, schema_errors


def _contains_term(text: str, term: str) -> bool:
    # 英文术语用词边界匹配，避免 "ATP" 命中 "ATPase"
    if re.fullmatch(r"[\w\- .]+", term):
        return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text, flags=re.IGNORECASE) is not None
    return term in text


def term_consistency(en: str, zh: str, glossary: list[dict]) -> tuple[float | None, list[str], list[str]]:
    """对原文中出现的每个 locked 词条，检查译文是否使用了锁定译法（或保留原文，若 do_not_translate）。

    返回 (一致率, 命中词条, 不一致词条)。原文没有命中任何 locked 词条时一致率为 None。
    """
    hits, misses = [], []
    for g in glossary:
        if g["status"] != "locked" or not _contains_term(en, g["en"]):
            continue
        hits.append(g["en"])
        target = g["en"] if g["do_not_translate"] else (g.get("zh") or "")
        if not target or target not in zh:
            misses.append(g["en"])
    if not hits:
        return None, hits, misses
    return (len(hits) - len(misses)) / len(hits), hits, misses


def validate_translation_unit(unit: dict, source_text: str, glossary: list[dict]) -> ValidationResult:
    r = ValidationResult()
    for e in schema_errors(unit, "translation_unit.json"):
        r.fail(e)
    if not r.ok:
        return r
    if unit["en"] != source_text:
        r.fail(f"{unit['span_id']}: en 与原文段落不一致")
    if not unit["zh"].strip():
        r.fail(f"{unit['span_id']}: 译文为空")
    score, _, misses = term_consistency(source_text, unit["zh"], glossary)
    if misses:
        r.fail(f"{unit['span_id']}: 术语未按锁定译法翻译: {', '.join(misses)}")
    if unit["term_consistency"] is not None and score is not None and abs(unit["term_consistency"] - score) > 1e-9:
        r.fail(f"{unit['span_id']}: 自报 term_consistency 与实测不符")
    return r
