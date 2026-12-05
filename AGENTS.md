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

## 文献管理（替代日常 Zotero 条目管理）

另有一条文献管理线：以 Obsidian Markdown 为真相源，`ra lit` 做确定性的活。完整说明见
[docs/文献管理指南.md](docs/文献管理指南.md)，四个 skill 在 `skills/literature/` 下。

每个 `ra lit` 子命令只向 stdout 输出一个 JSON 对象（`ok`/`errors`/`warnings`/`findings`/`stats`），
退出码 0 通过 / 1 业务错误 / 2 输入有误。

```bash
uv run ra lit status                                      # 先看库里有什么
uv run ra lit add --doi <doi> --category "<分类>" --title-zh "<中文标题>" [--pdf <文件>]
uv run ra lit note <citekey> --file <译文与总结.md>        # 写进 notes/<中文标题>.md
uv run ra lit search "<中文或英文>" --jcr-q Q1 --sort if   # 覆盖译文、总结、笔记与英文 PDF 全文
uv run ra lit update <citekey> --status read              # 改已读；换分类会自动搬 PDF
uv run ra lit explain --file <证据笔记.json>              # 带页码的原文引文，写入前强校验
uv run ra lit check                                       # 全库合规校验
```

两条硬规则：笔记底部 `## 我的笔记` 受字节级保护，不要用文件工具改写；`Literature.base` 与
`references.bib` 是生成物，不要手改。

开发约定（改代码时）见 [CLAUDE.md](CLAUDE.md)。
