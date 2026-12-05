---
name: lit-explain
description: 对文献库里某篇论文的具体论断做逐条证据核验，给出页码、图号与原文逐字引文，写入 docs/lit_explain/<citekey>.json 并强制过引文校验。用户说「核对一下这篇关于……的原话和页码」「这个结论在第几页」「它真的这么说了吗」「给我原文出处」时使用。
---

# 带页码的证据核验

## 你的角色

你从 PDF 里找出支持每条论断的**逐字原文**和它所在的页码；`ra lit explain` 负责把引文拿到那一页的文本里逐字比对，对不上就拒绝写盘。

这和研究线的卡片分工不同：
- 卡片（`ra ingest` → `ra kb card`）绑定的是解析出的句子编号 `[sN]`，用于入库与比对；
- 证据笔记绑定的是 **PDF 的物理页码与图号**，用于人要「翻到第几页去看」的场合。

## 第一步：拿到 PDF 与页数

```bash
uv run ra lit get <citekey|中文标题|DOI> --no-body
```

`pdf_exists` 必须为 true，`pdf_pages` 是总页数。没有 PDF 就无法核验页码，直接告诉用户。

用文件读取工具读 PDF。**注意页码口径**：`page` 指 PDF 的物理页码，从 1 起算，不是印在页面上的期刊页码（比如论文正文第一页印着 `1021`，但它是 PDF 的第 1 页，就写 1）。

## 第二步：写证据笔记 JSON

```json
{
  "citekey": "araghi2020crossspecies",
  "question": "用户问的核验问题，一句话",
  "claims": [
    {
      "id": "c1",
      "claim": "pH 6.3 多晶型在 pH 2 条件下的生长速率常数高于 pH 2 多晶型。",
      "evidence": [
        {
          "page": 2,
          "figure": null,
          "quote": "the pH 6.3 fibril polymorph was dominant, seeding fibril growth with a faster growth rate constant at pH 2",
          "quote_zh": "pH 6.3 纤维多晶型占优势，在 pH 2 下以更快的生长速率常数引发纤维生长"
        }
      ],
      "note": "可选：补充说明，比如这条只在特定条件下成立"
    }
  ]
}
```

规则：

- `id` 形如 `c1`、`c2`，按顺序编号。
- `claim` 用中文，一句话一个论断。一句话里塞两个论断就拆成两条。
- 每条 `claim` 至少一条 `evidence`，每条 evidence 必须有 `page` 和 `quote`。
- `quote` 是**英文原文逐字照抄**，至少 12 个字符。不要改大小写、不要补省略号、不要把两处不连续的句子拼成一条引文（那要拆成两条 evidence）。
- `figure` 填 `"Figure 3B"`、`"Table 1"` 这类，论断来自图表时填，否则 null。
- `quote_zh` 是该引文的中译，可选但建议写。

## 第三步：提交校验

```bash
uv run ra lit explain --file work/explain.json
```

校验器会把每条 `quote` 归一化（折叠空白、还原跨行连字符、统一连字与引号）后在该页文本里查找。全部命中才写盘。

返回 `ok: false` 时按 `errors` 修正：

- **「引文在该页找不到」**：最常见原因是页码错了（翻页差一）、引文跨页、或你凭记忆改写了原文。回到 PDF 把那一页的原文重新抄一遍，或改成正确页码。
- **「页码超出」**：`page` 不在 1..总页数 内。
- **「引文太短」**：少于 12 个字符无法唯一定位，扩到完整的一个从句。

**不要为了通过校验去缩短引文到只剩一两个词，也不要加 `--no-strict`。** 那个开关只给人工排查用。校验不过说明证据没对上，这正是要修的东西。

## 查看与重验

```bash
uv run ra lit explain --show <citekey>      # 看已有的证据笔记
uv run ra lit explain --verify-all          # PDF 换版后重跑全部核验
```

## 汇报

给用户的回答按论断逐条列，每条带页码和原文引文，例如：

> **pH 6.3 多晶型生长更快**（p.2）
> 原文：“…with a faster growth rate constant at pH 2 than the pH 2 polymorph.”
> 中译：在 pH 2 下以比 pH 2 多晶型更快的生长速率常数生长。

找不到支持某条论断的原文时，明确说「原文没有这句话」，并说明你在哪几页找过。**不要为了凑齐证据而降低引文的严格程度。** 没有就是没有，这比编一条出来有用得多。
