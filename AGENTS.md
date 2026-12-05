# 给 agent 的说明（Codex 等非 Claude Code 的 agent 读这个文件）

这个仓库是一个文献研究 agent 的工具集。你是它的大脑：`ra` 命令负责检索、下载解析全文、校验、入库；写检索词、判断相关性、写卡片、翻译这些需要阅读和判断的活由你完成，再交给 `ra` 校验。

完整流程见 [skills/research/SKILL.md](skills/research/SKILL.md)，所有 agent 通用。核心循环：

```bash
uv run ra search "<问题>" --query "<英文 query>" ... --abstracts     # 检索，你判断相关性
uv run ra ingest <doi> ... --question "<问题>"                        # 入库并排出任务
uv run ra task next                                                   # 取任务，读 work/tasks/task-<id>.md
uv run ra task submit <id> work/tasks/task-<id>.json                  # 提交；不过就按错误改了再交
uv run ra report "<问题>" --out work/report.md
```

开发约定（改代码时）见 [CLAUDE.md](CLAUDE.md)。
