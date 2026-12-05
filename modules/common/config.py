"""harness 读取。RA_HARNESS_DIR 可指向一份候选 harness 副本（RSI 评估候选改动时用）。"""
from __future__ import annotations

import hashlib
import os
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

from core.frozen import REPO_ROOT


def harness_dir() -> Path:
    return Path(os.environ.get("RA_HARNESS_DIR", REPO_ROOT / "harness")).resolve()


def kb_path() -> Path:
    return Path(os.environ.get("RA_KB_PATH", REPO_ROOT / "kb" / "kb.sqlite"))


def traces_dir() -> Path:
    return Path(os.environ.get("RA_TRACES_DIR", REPO_ROOT / "traces"))


def cache_dir() -> Path:
    return Path(os.environ.get("RA_CACHE_DIR", REPO_ROOT / "kb" / "cache"))


@lru_cache(maxsize=None)
def _routing(hdir: str) -> dict:
    return yaml.safe_load((Path(hdir) / "routing.yaml").read_text(encoding="utf-8"))


def routing() -> dict:
    return _routing(str(harness_dir()))


def agent_config() -> dict:
    """执行方式。环境变量 RA_EXECUTOR 可临时覆盖（如 ra --executor claude-code eval run）。"""
    cfg = dict(routing().get("agent", {}))
    if os.environ.get("RA_EXECUTOR"):
        cfg["executor"] = os.environ["RA_EXECUTOR"]
    cfg.setdefault("executor", "agent-loop")
    return cfg


def task_config(kind: str) -> dict:
    t = routing().get("tasks", {})
    cfg = dict(t.get("default", {}))
    cfg.update(t.get(kind, {}))
    return cfg


def prompt(name: str) -> str:
    return (harness_dir() / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def tool_doc(name: str) -> str:
    return (harness_dir() / "tools" / f"{name}.md").read_text(encoding="utf-8")


def harness_version() -> str:
    """日期 + harness/ 内容哈希。RSI 每改一次 harness，版本号就变，卡片可据此回溯重跑。"""
    root = harness_dir()
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return f"{date.today():%Y.%m.%d}-{h.hexdigest()[:6]}"


def same_harness(a: str | None, b: str | None) -> bool:
    """版本号的日期部分只是给人看的，判同只看内容哈希。"""
    return bool(a and b) and a.rsplit("-", 1)[-1] == b.rsplit("-", 1)[-1]
