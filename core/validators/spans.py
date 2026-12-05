"""Span 硬规则：text 必须在原文该区间逐字符命中。"""
from __future__ import annotations

from .result import ValidationResult, schema_errors


def validate_span(span: dict, fulltext: str) -> ValidationResult:
    r = ValidationResult()
    for e in schema_errors(span, "span.json"):
        r.fail(e)
    if not r.ok:
        return r
    s, e = span["char_start"], span["char_end"]
    if not (0 <= s < e <= len(fulltext)):
        r.fail(f"span {span['id']}: 区间 [{s},{e}) 越界（原文长 {len(fulltext)}）")
        return r
    if fulltext[s:e] != span["text"]:
        r.fail(f"span {span['id']}: text 与原文 [{s},{e}) 不逐字符相等")
    return r


def validate_spans(spans: list[dict], fulltext: str) -> ValidationResult:
    r = ValidationResult()
    seen: set[str] = set()
    for sp in spans:
        sid = sp.get("id")
        if sid in seen:
            r.fail(f"span id 重复: {sid}")
        seen.add(sid)
        r.merge(validate_span(sp, fulltext))
    return r
