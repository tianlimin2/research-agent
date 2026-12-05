# eval

评测集是 RSI 的尺子。**没有 eval 的模块不接入 RSI。**

```
eval/
├── dev/          agent 可见；RSI 用它找失败模式、比较候选
├── holdout/      冻结（约 30%），只在合并前由 RSI 闸门跑一次，agent 永远看不到
├── examples/     各文件的格式示例，runner 不加载
├── judge_audit/  每轮 10% 的 judge 判定抽样，等人工复核（ra eval audit <文件>）
└── scores.jsonl  历史分数
```

## 文件格式（每行一个 JSON）

| 文件 | 字段 | 建议规模 |
| --- | --- | --- |
| `retrieval.jsonl` | `id`, `question`, `must_find`: DOI 列表 | 20 个真实问题，每个 5 到 10 篇必须找到的论文 |
| `translation.jsonl` | `id`, `kind`: methods / results / caption, `en`, `zh_ref`（人工校过的译文，可选）, `glossary`: 本段应锁定的术语 | 50 段，三种文体都要有 |
| `summary.jsonl` | `id`, `doi`, `published`, `gold`: {question, method, key_result, limitation}，没有的字段写 null | 30 篇人工 gold 卡片 |
| `regression.jsonl` | `suite`, `id` | 修好过的失败用例，新改动不得让它们倒退 |

summary 用例要先冻结原文快照（`ra eval snapshot`），快照写到 `<split>/docs/<id>.json`。这样即使上游全文更新或解析器改动，评测输入也不变。

## 两条纪律

1. **dev 和 holdout 按约 7:3 分。** holdout 只由 `rsi/controller.py` 在合并前运行；手动运行要加 `--allow-holdout`，不要把结果贴给 agent。
2. **补一部分模型知识截止之后发表的论文**（`published` 字段），否则测的是模型记忆而不是阅读。

## 指标

| 指标 | 怎么算 | 起步目标 |
| --- | --- | --- |
| retrieval.recall@20 | `must_find` 在前 20 条中的比例 | ≥ 0.80 |
| translation.term_consistency | 锁定术语按表翻译的比例（全自动） | ≥ 0.98 |
| translation.backtranslation_sim | 回译后与原文的语义一致度（judge） | ≥ 0.88 |
| summary.citation_verifiable | 字段 span 全部 exact match 且 judge 判定“支持” | ≥ 0.95 |
| summary.hallucination_rate | judge 判定引用不支持该字段的比例 | ≤ 0.02 |
| summary.coverage | 对照 gold 卡片的字段召回（judge，partial 记 0.5） | ≥ 0.85 |
| 人工返工 | 每 10 篇需人工修正的卡片数（`ra kb stats`） | 逐月下降 |

judge 的提示词和模型配置在 `core/judge.py`、`core/frozen.py`，属于冻结区。
