"""智力任务的统一描述。

一个 TaskSpec = 说明（harness/prompts 里的文本）+ 输入 + 输出 JSON Schema + 校验器 + 收尾函数。
谁来完成它由执行方式决定：当前会话里的 agent（agent-loop），或无头 agent CLI（claude -p 等）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

Validator = Callable[[dict], list[str]]


@dataclass
class TaskSpec:
    kind: str
    instructions: str
    input: str
    schema: dict
    validate: Validator = lambda o: []  # noqa: E731
    finalize: Callable[[dict], object] = lambda o: o  # noqa: E731
    args: dict = field(default_factory=dict)  # 重建该任务所需的参数（队列持久化用）

    def check(self, obj: dict) -> list[str]:
        import jsonschema

        v = jsonschema.Draft202012Validator(self.schema)
        errs = [f"schema {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in v.iter_errors(obj)]
        return errs or self.validate(obj)

    def render(self, *, previous: dict | None = None, errors: list[str] | None = None) -> str:
        parts = [self.instructions.strip(), "", "# 输入", "", self.input.strip(), "",
                 "# 输出格式", "", "只输出一个符合下面 JSON Schema 的 JSON 对象：", "",
                 "```json", json.dumps(self.schema, ensure_ascii=False, indent=1), "```"]
        if errors:
            parts += ["", "# 上一次输出没有通过校验器", "",
                      "```json", json.dumps(previous, ensure_ascii=False, indent=1), "```", "",
                      "错误：", *[f"- {e}" for e in errors], "", "请修正后输出完整结果。"]
        return "\n".join(parts)
