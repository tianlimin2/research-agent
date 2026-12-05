# research-agent

领域研究副驾驶的文献线：检索 → 全文解析 → 翻译 → 结构化总结 → 入库，外加评测器和 RSI 回路。设计见 [docs/design.md](docs/design.md)。

由 Claude Code（或 Codex 等其他 agent）驱动，不需要模型 API key。

## 它是怎么工作的

这是一个**由 agent 驱动**的研究 agent，代码里不调用任何模型 API。

- **大脑是 agent**：Claude Code、Codex 等。写检索词、判断相关性、读论文写卡片、翻译，都由 agent 完成。
- **手脚是 `ra` 命令**：检索四个文献库、下载并解析全文、校验引用、入库。全部是确定性代码。
- **两者之间是任务队列**：`ra` 把需要思考的活排成任务（说明 + 原文 + 输出格式），agent 完成后提交，`ra` 用冻结区的校验器检查，不过就退回重做。

执行方式在 `harness/routing.yaml` 的 `agent.executor`，也可用 `ra --executor ...` 临时切换：

| 方式 | 谁来做任务 | 用于 |
| --- | --- | --- |
| `agent-loop`（默认） | 你正在对话的 agent | 日常研究 |
| `claude-code` | 无头 Claude Code（`claude -p`），用本机 Claude Code 登录，不需要 API key | 批量处理、评测、RSI |
| `command` | 任意 agent CLI（提示词走 stdin，从 stdout 取 JSON） | 换用其他 agent |

## 安装

```bash
uv sync --extra dev
export GROBID_URL=http://localhost:8070   # 可选；没有时 PDF 走 PyMuPDF 启发式切分，置信度低，不进自动总结
# docker run --rm -p 8070:8070 grobid/grobid:0.8.1
```

## 用法

### 在 Claude Code 里

在仓库目录打开 Claude Code，直接说研究问题，或输入 `/research <问题>`。agent 会按 `skills/research/SKILL.md` 的流程检索、挑论文、入库、逐个完成卡片任务、出报告。其他 agent 读 `AGENTS.md`，流程相同。

skill 的正文在根目录 `skills/` 下；`.claude/skills/research` 是指向它的符号链接，Claude Code 通过它发现这个 skill。新增 skill 时也放在 `skills/<名字>/SKILL.md`，再在 `.claude/skills/` 下建同名链接。

### agent 会用到的命令

```bash
uv run ra search "<问题>" --query "amyloid polymorph seeding" --abstracts   # 检索，agent 判断相关性
uv run ra ingest <doi> ... --question "<问题>" [--translate]               # 解析入库，排出卡片任务
uv run ra task next                     # 取任务，完整说明在 work/tasks/task-<id>.md
uv run ra task submit <id> <json文件>   # 提交，不过校验就退回
uv run ra task list --status all
uv run ra report "<问题>" --out work/report.md
uv run ra summarize <doi> --level oneline|card|deep     # 单篇排任务
uv run ra translate <doi> --section abstract            # 排翻译任务；完成后 --export 导出双语对照
```

### 无头批量（不需要人在对话里）

```bash
uv run ra --executor claude-code run "<问题>" --process 10   # 检索、入库、卡片全部自动完成
uv run ra --executor claude-code task run                    # 把队列里积压的任务跑完
```

### 人在环上

```bash
uv run ra kb queue                       # 矛盾/重复结论、待确认术语、低置信度解析
uv run ra kb glossary --status candidate
uv run ra kb lock protofilament --zh 原纤丝        # 只有人能锁定术语
uv run ra kb rework <doi> key_result '{"value": "...", "spans": ["s133"]}'  # 修卡片并记录返工
uv run ra kb stale                       # 旧版 harness 生成、需要重跑的卡片
```

### 评测（M6）与 RSI（需要无头执行器）

```bash
uv run ra eval snapshot                                  # 冻结 summary 用例的原文快照
uv run ra --executor claude-code eval run --record       # dev 集，3 次取中位数
uv run ra --executor claude-code rsi round               # 提议 → dev 评测 → 闸门 → held-out，不自动合并
uv run ra rsi merge <id>                                 # 人工确认后合并，写 changelog 并 commit
```

被测任务和裁判都是新上下文的无头 agent，裁判的执行方式固定在 `core/frozen.py`，正在干活的 agent 不能给自己打分。

## 结构与设计的对应

| 设计 | 代码 |
| --- | --- |
| L2 决定做什么 | 驱动的 agent（`skills/research/SKILL.md`、`AGENTS.md`）+ `modules/pipeline.py`、`modules/cli.py` |
| L1 harness（RSI 作用范围） | `harness/prompts/`（各任务的说明）、`harness/tools/`、`harness/routing.yaml` |
| L0 执行 | `modules/agent/`：TaskSpec（说明 + 输入 + schema + 校验）、任务队列、无头 agent 执行器 |
| 数据契约（冻结） | `harness/schemas/*.json` |
| M1 检索器 | `modules/retriever/`：Europe PMC、OpenAlex、PubMed、arXiv；DOI 去重 + 标题指纹；OpenAlex 引文一跳；检索轨迹落 trace |
| M2 获取与解析 | `modules/parser/`：JATS → GROBID TEI → PyMuPDF → 仅摘要；只处理 OA 全文 |
| M3 翻译器 | `modules/translator/`：抽术语 → 查表 → candidate 入队 → 按段翻译 → 锁定术语硬校验 → 回译抽检 |
| M4 总结器 | `modules/summarizer/`：一句话 / 卡片 / 深度笔记，字段必须带 span |
| M5 知识库 | `modules/kb/`：SQLite + FTS5，卡片按 harness_version 留历史，入库时找矛盾与重复 |
| M6 评测器（冻结） | `core/runner.py`、`core/judge.py`、`eval/` |
| 校验器（冻结） | `core/validators/` |
| RSI 控制器（冻结） | `rsi/controller.py`，提议与 changelog 在 `rsi/` |
| 冻结边界与预算 | `core/frozen.py` |

## 证据绑定怎么保证

解析时每个段落和句子都成为一个 Span，`text` 是全文的切片，所以构造上逐字符一致。agent 写卡片时只能引用这些 id；`ra task submit` 和入库时各过一次 `core/validators/paper_card.py`，引用不存在、区间对不上、有内容没引用、空值没写 open_question，都会整张拒掉。被拒的结果连同错误退回给 agent 重做，超过次数就进失败库。失败库是 RSI 的输入。

## 还缺什么

- **eval 集是空的。** 设计里唯一不能交给 agent 的活：20 个检索问题、50 段双语对照、30 张 gold 卡片。格式见 [eval/README.md](eval/README.md)，示例在 `eval/examples/`。没有它们，`ra eval` 和 `ra rsi` 跑不起来。
- 无头模式按 Claude Code 的用量计费（每次任务一个新会话）。
- 领域工具线（形状、仿真）还没做，按设计复用同一套 harness。
