"""同步执行一个 TaskSpec：交给无头 agent，校验，不过就带错误重做。

agent-loop 模式下没有无头执行器，这里会抛 NeedsAgent：调用方应改用任务队列（modules/agent/queue.py），
让当前会话里的 agent 去完成。
"""
from __future__ import annotations

import time
from typing import Callable

from core.frozen import BUDGET
from modules.common import trace
from modules.common.config import agent_config, task_config

from . import executors
from .spec import TaskSpec


class AgentError(RuntimeError):
    pass


class NeedsAgent(AgentError):
    """当前是 agent-loop 模式，这个任务需要由会话里的 agent 完成。"""


class BudgetExceeded(AgentError):
    pass


class ValidationFailed(AgentError):
    def __init__(self, kind: str, errors: list[str], output: dict | None):
        super().__init__(f"{kind}: 重做后仍未通过校验: {errors[:3]}")
        self.kind, self.errors, self.output = kind, errors, output


# 测试替身：fn(spec, prompt) -> dict
_backend: Callable | None = None


def set_backend(fn: Callable | None) -> None:
    global _backend
    _backend = fn


def headless_available(cfg: dict | None = None) -> bool:
    return _backend is not None or (cfg or agent_config()).get("executor", "agent-loop") != "agent-loop"


def _check_budget() -> None:
    t = trace.current()
    if t is not None and t.agent_calls >= BUDGET["max_agent_calls_per_run"]:
        raise BudgetExceeded(f"agent 调用次数达到上限 {BUDGET['max_agent_calls_per_run']}")


def run(spec: TaskSpec, *, cfg: dict | None = None):
    """cfg 不为空时不读 routing.yaml（冻结区的 judge 用这个）。返回 spec.finalize(输出)。"""
    acfg = cfg or agent_config()
    tcfg = cfg or task_config(spec.kind)
    ex = None
    if _backend is None:
        ex = executors.build(acfg, model=tcfg.get("model"))
        if ex is None:
            raise NeedsAgent(f"{spec.kind}: 当前为 agent-loop 模式，需由会话中的 agent 完成（ra task next）")
    retries = tcfg.get("retries", 2)
    prev, errors = None, None
    for attempt in range(retries + 1):
        _check_budget()
        prompt = spec.render(previous=prev, errors=errors)
        t0 = time.time()
        cost = None
        try:
            if _backend is not None:
                out = _backend(spec, prompt)
            else:
                r = ex(prompt, spec.schema)
                out, cost = r.output, r.cost_usd
        except executors.ExecutorError as e:
            trace.log("agent_error", kind=spec.kind, attempt=attempt, error=str(e))
            if attempt == retries:
                raise AgentError(str(e)) from e
            continue
        t = trace.current()
        if t is not None:
            t.agent_calls += 1
            t.cost_usd += cost or 0.0
        errs = spec.check(out)
        trace.log("agent_task", kind=spec.kind, attempt=attempt, args=spec.args, prompt=prompt, output=out,
                  cost_usd=cost, seconds=round(time.time() - t0, 2), validation_errors=errs)
        if not errs:
            return spec.finalize(out)
        prev, errors = out, errs
    raise ValidationFailed(spec.kind, errors or [], prev)
