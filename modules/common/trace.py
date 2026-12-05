"""结构化 jsonl trace：每次 run 一个文件，每次 agent 任务 / 工具调用一行。"""
from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import harness_version, traces_dir

_local = threading.local()


class Trace:
    def __init__(self, kind: str):
        self.run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{uuid.uuid4().hex[:6]}"
        traces_dir().mkdir(parents=True, exist_ok=True)
        self.path = Path(traces_dir()) / f"{self.run_id}.jsonl"
        self._lock = threading.Lock()
        self.agent_calls = 0
        self.cost_usd = 0.0
        self.log("run_start", kind=kind, harness_version=harness_version())

    def log(self, event: str, **data) -> None:
        rec = {"ts": time.time(), "run_id": self.run_id, "event": event, **data}
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


@contextmanager
def run(kind: str):
    prev = getattr(_local, "trace", None)
    t = Trace(kind)
    _local.trace = t
    try:
        yield t
    finally:
        t.log("run_end", agent_calls=t.agent_calls, cost_usd=round(t.cost_usd, 4))
        _local.trace = prev


def current() -> Trace | None:
    return getattr(_local, "trace", None)


def log(event: str, **data) -> None:
    t = current()
    if t is not None:
        t.log(event, **data)
