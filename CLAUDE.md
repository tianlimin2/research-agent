# research-agent 工作约定

用户要做文献研究（给研究问题、要查文献、要总结或翻译某篇论文）时，按 `skills/research/SKILL.md` 的流程走。
以下是改这个仓库的代码时的约定。设计文档：docs/design.md，改代码前先读对应章节。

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
