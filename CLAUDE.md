# research-agent 工作约定

用户要做文献研究（给研究问题、要查文献、要总结或翻译某篇论文）时，按 `skills/research/SKILL.md` 的流程走。
用户要管理自己的文献库（入库归档、查影响因子与分区、改已读未读、核验原文页码、检索外部新文献）时，
按 `skills/literature/` 下对应的 skill 走，总览见 `docs/文献管理指南.md`。

以下是改这个仓库的代码时的约定。设计文档：docs/design.md（研究线）与 docs/文献管理指南.md（文献线），
改代码前先读对应章节。

## 冻结区（不要修改，除非用户明确要求并说明理由）

- `core/`：校验器、评测 runner、judge、冻结边界与预算（`core/frozen.py`）
- `harness/schemas/`：数据契约。可以加新 schema，不能改已有字段的含义，否则历史卡片作废
- `eval/`：尤其 `eval/holdout/`。不要读 holdout 的内容，不要把它的结果放进提示词
- `rsi/controller.py`：闸门逻辑

RSI 只能改 `harness/prompts/`、`harness/tools/`、`harness/routing.yaml`，一次只改一个文件。

## 规则

- 代码里不直接调用模型 API。需要阅读或判断的步骤定义成 `modules/agent/spec.py` 的 TaskSpec（说明放 `harness/prompts/`，输出必须有 JSON Schema 和校验器），无头执行走 `runtime.run`，交给会话 agent 的走 `modules/agent/queue.py`（新任务类型要在 `HANDLERS` 里注册）
- 新模块要有可独立运行的 CLI 入口（`python -m modules.<name>`）
- 外部 HTTP 走 `modules/common/http.py`（缓存 + 退避）
- 测试不能联网也不能启动 agent：用 `tests/conftest.py` 的 `fake_agent` 和 monkeypatch 掉检索源
- 跑测试：`uv run pytest -q`

## 文献线（`modules/lit/`）另有几条

- **`ra lit` 的每个子命令只向 stdout 输出一个 JSON 对象**（`ok`/`errors`/`warnings`/`findings`/`stats`），
  诊断走 stderr；退出码 0 通过 / 1 业务错误 / 2 输入有误。新增子命令要照这个契约，并在
  `tests/test_lit.py` 里断言 stderr 为空
- **`notes/*.md` 是真相源，`lit_*` 表是可重建的缓存**。新增读路径必须先调
  `store.sync_notes()`（或 `library.align()`）再查询，否则用户在 Obsidian 里的改动会被忽略；
  同步只读文件不写文件，任何让库反向覆盖 Markdown 的改动都是错的
- **查询要下推到 SQL**：批量取条目走 `store.query()`（指标经 issn_l / journal_key / 别名
  三级索引 JOIN 带出），不要在 Python 里 `items()` 之后再过滤——那是 O(N×M)
- **`## 我的笔记` 的字节级保护不能绕过**：改笔记只走 `modules/lit/notes.py` 的 `write_note`，
  它默认原样搬运这一段；只有 `merge_human=True` 的纯追加才允许扩写
- **`Literature.base` / `references.bib` / `.obsidian/types.json` 是生成物**，由
  `modules/lit/obsidian.py` 与 `bib.py` 写出，生成必须是确定性的（内容没变就不重写文件）
- **期刊指标的三级优先级写在 `modules/lit/metrics.py`**：jcr_csv > easyscholar > openalex。
  `openalex_citedness_2yr` 与官方 `jcr_if` 必须分字段存，不能混用
- **预印本与非期刊文献的指标字段强制留空**：这是存储层不变量（`lit_items.non_journal` 列在
  `put_item` 时算好，取指标的 JOIN 直接跳过这些行），判定逻辑集中在 `modules/lit/ids.py`
  的 `is_non_journal`，配套常量在 `config.py`
- **PDF 绝不进 Git**：`docs/literature/papers/` 已被忽略，不要用 `git add -f` 绕过
- 密钥只读 `~/.config/research-agent/lit.json`（`modules/lit/config.py`），不要把它写进仓库或日志
