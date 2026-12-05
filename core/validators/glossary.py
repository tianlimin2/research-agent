"""术语表校验：locked 词条只能由人改。"""
from __future__ import annotations

from .result import ValidationResult, schema_errors


def validate_glossary_entry(entry: dict) -> ValidationResult:
    r = ValidationResult()
    for e in schema_errors(entry, "glossary_entry.json"):
        r.fail(e)
    if r.ok and entry["status"] == "locked" and not entry["do_not_translate"] and not entry.get("zh"):
        r.fail(f"{entry['en']}: locked 且需翻译的词条必须有 zh")
    return r


def check_glossary_transition(old: dict | None, new: dict, actor: str) -> ValidationResult:
    """actor: 'agent' 或 'human'。agent 不能改 locked 词条，也不能把任何词条设为 locked。"""
    r = validate_glossary_entry(new)
    if actor == "human":
        return r
    if old is not None and old["status"] == "locked":
        r.fail(f"{new['en']}: locked 词条 agent 不得修改，只能提 candidate")
    if new["status"] == "locked":
        r.fail(f"{new['en']}: agent 不能把词条设为 locked")
    return r
