"""无头 agent 执行器：把一个渲染好的任务交给 agent CLI，拿回 JSON。

- claude-code：Claude Code 无头模式（claude -p），用本机 Claude Code 的登录，不需要 API key
- command：任意 agent CLI（如 codex exec），提示词走 stdin，从 stdout 里取最后一个 JSON 对象
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass


class ExecutorError(RuntimeError):
    pass


@dataclass
class Result:
    output: dict
    cost_usd: float | None = None
    raw: str = ""


class ClaudeCodeExecutor:
    name = "claude-code"

    def __init__(self, model: str | None = None, extra_args: list[str] | None = None, timeout: int = 1800):
        if not shutil.which("claude"):
            raise ExecutorError("找不到 claude 命令，先安装 Claude Code 并登录")
        self.model, self.extra_args, self.timeout = model, extra_args or [], timeout

    def __call__(self, prompt: str, schema: dict) -> Result:
        cmd = ["claude", "-p", "--output-format", "json", "--no-session-persistence",
               "--tools", "", "--json-schema", json.dumps(schema, ensure_ascii=False)]
        if self.model:
            cmd += ["--model", self.model]
        cmd += self.extra_args
        # 在空目录里跑，避免加载本仓库的开发约定
        with tempfile.TemporaryDirectory(prefix="ra-agent-") as cwd:
            p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=self.timeout)
        if p.returncode != 0:
            raise ExecutorError(f"claude -p 退出码 {p.returncode}: {p.stderr.strip()[:500] or p.stdout[:500]}")
        try:
            env = json.loads(p.stdout)
        except json.JSONDecodeError as e:
            raise ExecutorError(f"claude -p 输出不是 JSON: {p.stdout[:300]}") from e
        if env.get("is_error"):
            raise ExecutorError(f"claude -p 报错: {env.get('result') or env.get('subtype')}")
        out = env.get("structured_output")
        if out is None:
            out = extract_json(env.get("result") or "")
        return Result(out, env.get("total_cost_usd"), env.get("result") or "")


class CommandExecutor:
    name = "command"

    def __init__(self, cmd: list[str], timeout: int = 1800):
        if not cmd or not shutil.which(cmd[0]):
            raise ExecutorError(f"找不到命令 {cmd[:1]}")
        self.cmd, self.timeout = cmd, timeout

    def __call__(self, prompt: str, schema: dict) -> Result:
        with tempfile.TemporaryDirectory(prefix="ra-agent-") as cwd:
            p = subprocess.run(self.cmd, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=self.timeout)
        if p.returncode != 0:
            raise ExecutorError(f"{self.cmd[0]} 退出码 {p.returncode}: {p.stderr.strip()[:500]}")
        return Result(extract_json(p.stdout), None, p.stdout)


def extract_json(text: str) -> dict:
    """取文本里最后一个完整的 JSON 对象（兼容 ```json 代码块）。"""
    blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    for cand in reversed(blocks):
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
    dec = json.JSONDecoder()
    found, i = None, 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = dec.raw_decode(text[i:])
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            found = obj  # 取最后一个顶层对象，跳过它内部嵌套的 {
        i += end
    if found is None:
        raise ExecutorError(f"输出里没有 JSON 对象: {text[:300]}")
    return found


def build(cfg: dict, model: str | None = None):
    """model：按任务覆盖 claude-code 的模型（routing.yaml 的 tasks.<kind>.model）。"""
    kind = cfg.get("executor", "agent-loop")
    if kind == "claude-code":
        c = cfg.get("claude-code", {})
        return ClaudeCodeExecutor(model or c.get("model"), c.get("extra_args"), c.get("timeout", 1800))
    if kind == "command":
        c = cfg.get("command", {})
        return CommandExecutor(c["cmd"], c.get("timeout", 1800))
    return None  # agent-loop：没有无头执行器
