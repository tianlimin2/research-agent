"""PaperCard 校验：schema + 证据绑定。任何一条不过，整张卡片被拒。"""
from __future__ import annotations

from .result import ValidationResult, schema_errors
from .spans import validate_span

CONTENT_FIELDS = ("question", "method", "key_result", "limitation")


def validate_paper_card(card: dict, spans: dict[str, dict], fulltext: str) -> ValidationResult:
    """spans: 该论文全部 Span，按 id 索引；fulltext: 解析出的原文全文。"""
    r = ValidationResult()
    for e in schema_errors(card, "paper_card.json"):
        r.fail(e)
    if not r.ok:
        return r

    for name in CONTENT_FIELDS:
        f = card[name]
        value, refs = f["value"], f["spans"]
        if value is None or (isinstance(value, str) and not value.strip()):
            if refs:
                r.fail(f"{name}: value 为空却引用了 span")
            if not (f.get("open_question") or "").strip():
                r.fail(f"{name}: value 为空时必须给出 open_question（禁止静默留空）")
            continue
        if not refs:
            r.fail(f"{name}: 有内容但没有 span 引用（证据绑定）")
            continue
        for sid in refs:
            sp = spans.get(sid)
            if sp is None:
                r.fail(f"{name}: 引用了不存在的 span {sid}")
                continue
            if sp.get("doi") != card["doi"]:
                r.fail(f"{name}: span {sid} 属于另一篇论文 {sp.get('doi')}")
            sub = validate_span(sp, fulltext)
            for e in sub.errors:
                r.fail(f"{name}: {e}")
    return r
