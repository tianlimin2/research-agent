"""冻结边界与预算上限的唯一定义处。

RSI 只能改 MUTABLE_PATHS 里的文件；FROZEN_PATHS 里的任何改动都会被闸门直接否决。
预算上限也写在这里而不是 harness/routing.yaml，因为“安全与预算边界”不在可自改范围内。
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent

# RSI 可改：系统提示词、工具文档、路由与重试、检索 query 模板
MUTABLE_PATHS = (
    "harness/prompts/",
    "harness/tools/",
    "harness/routing.yaml",
)

# RSI 不可改：schema 字段含义、校验器、eval（尤其 held-out）、预算边界、闸门本身
FROZEN_PATHS = (
    "harness/schemas/",
    "core/",
    "eval/",
    "rsi/controller.py",
)

# 预算上限（单次 RSI 回合、单次 run）。超过即中止。
BUDGET = {
    "max_agent_calls_per_run": 400,
    "max_rsi_proposals_per_round": 3,
    "max_eval_repeats": 3,
}


# 裁判的执行方式冻结在这里，不走 harness/routing.yaml。
# 裁判必须是独立的无头 agent（新上下文），不能由正在干活的 agent 给自己打分。
JUDGE_CONFIG = {"executor": "claude-code", "claude-code": {"model": "opus"}, "retries": 1}

# judge 人工复核抽样比例
JUDGE_AUDIT_RATE = 0.10


def _norm(path: str) -> str:
    return str(PurePosixPath(path)).lstrip("./")


def is_mutable(path: str) -> bool:
    p = _norm(path)
    if is_frozen(p):
        return False
    return any(p == m.rstrip("/") or p.startswith(m) for m in MUTABLE_PATHS)


def is_frozen(path: str) -> bool:
    p = _norm(path)
    return any(p == f.rstrip("/") or p.startswith(f) for f in FROZEN_PATHS)
