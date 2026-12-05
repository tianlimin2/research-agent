# 文献检索源

检索器会把每条 query **原样**发到下面所有源，然后合并去重。所以一条 query 要在各源都能用：用通用关键词和短语，不要写某一家独有的高级语法（字段标签、布尔嵌套）。

| 源 | 覆盖 | query 怎样匹配 |
| --- | --- | --- |
| europepmc | 生物医学期刊 + 预印本（bioRxiv/medRxiv 经由它覆盖）+ OA 全文 | 全文与元数据关键词匹配，支持 `"短语"` 和 AND/OR |
| openalex | 全学科元数据与引文图 | 标题、摘要、全文关键词，带词干化；不支持布尔语法 |
| pubmed | 生物医学，MeSH 自动映射 | 自动把自由词映射到 MeSH，支持 AND/OR |
| arxiv | 物理、计算、定量生物预印本 | 每个词都必须出现（检索器把词 AND 起来），所以 query 要短：2 到 5 个词 |

写 query 时：

- 一律用英文。中文问题先回写成英文术语。
- 每条 query 2 到 6 个核心词。长句在 arXiv 上会因为全部词都必须命中而返回空。
- 同义词与上位词分到不同的 query 里，不要用 OR 塞进一条。MeSH 主题词（例如 `Amyloid`、`Protein Aggregation, Pathological`）单独写一条。
- 缩写和全称各写一条（例如 `ALS` 与 `amyotrophic lateral sclerosis`）。
