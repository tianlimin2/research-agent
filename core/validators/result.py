from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache

import jsonschema

from core.frozen import REPO_ROOT

SCHEMA_DIR = REPO_ROOT / "harness" / "schemas"


@dataclass
class ValidationResult:
    ok: bool = True
    errors: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.ok = False
        self.errors.append(msg)

    def merge(self, other: "ValidationResult") -> None:
        if not other.ok:
            self.ok = False
        self.errors.extend(other.errors)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors}


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def schema_errors(obj: object, schema_name: str) -> list[str]:
    validator = jsonschema.Draft202012Validator(load_schema(schema_name))
    return [
        f"schema[{schema_name}] {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in sorted(validator.iter_errors(obj), key=lambda e: list(e.absolute_path))
    ]


