"""agent 层：智力任务的描述（TaskSpec）、执行（无头 agent CLI）与排队（交给会话里的 agent）。

本项目不直接调用模型 API。凡是需要阅读、判断、写作的步骤，都由 agent 完成：
- agent-loop（默认）：Claude Code / Codex 等在会话里驱动，`ra task next` 取任务，`ra task submit` 交结果；
- claude-code / command：交给无头 agent CLI（claude -p 等），用于批量、评测和 RSI。
"""
