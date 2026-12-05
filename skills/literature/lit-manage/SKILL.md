---
name: lit-manage
description: 文献库日常管理：把论文（给 DOI / PMID / arXiv 号 / 本地 PDF）入库归档、查期刊影响因子与分区、在库内做中英文全文检索、改已读未读与分类星级标签、从 Zotero 迁移、刷新 Obsidian 视图与 references.bib。用户说「把这篇加进文献库」「我库里有没有……」「这个期刊几区」「标记成已读」「从 Zotero 导进来」时使用。
---

# 文献库管理

## 你的角色

你负责判断与编排，`ra lit` 负责确定性的活：抓元数据、锁 ISSN-L、取期刊指标、按原题重命名 PDF、写 YAML、建全文索引、刷新 Obsidian 视图。

所有命令在仓库根目录运行，统一形如 `uv run ra lit <子命令>`。

**每个子命令只输出一个 JSON 对象**，含 `ok` / `errors` / `warnings` / `findings` / `stats`，退出码 0 通过、1 业务错误、2 输入有误。先读 `ok` 和 `errors`，再读 `stats`。

## 先看库里有什么

```bash
uv run ra lit status
```

给出条目数、已读未读、各分类计数、密钥是否配好、各路径。接任何活之前先跑它。

## 入库

```bash
uv run ra lit add --doi 10.1038/s41586-024-07215-4 --category "淀粉样结构与多态性"
```

- **有本地 PDF**：加 `--pdf ~/Downloads/xxx.pdf`。不给 DOI 时会从首页嗅探 DOI 或 arXiv 号；嗅探不到会报错，这时你去 PDF 首页自己找出来再显式传 `--doi`。
- **没有本地 PDF**：加 `--fetch-pdf` 自动下载开放获取全文（复用研究线的 OA 判定，不绕付费墙）。非 OA 的论文会在 warnings 里说明，这时告诉用户只能他自己拿到 PDF 再 `--pdf` 补。
- **只有 PMID 或 arXiv 号**：用 `--pmid` / `--arxiv`。
- **中文标题**：`--title-zh "……"`。它决定笔记文件名，建议入库时就给；没给的话之后 `ra lit note` 会要求补。
- **标签与分组**：`--tag X`（可重复）、`--collection Y`。
- **已在库中**会报错并告诉你 citekey。要改分类或状态用 `ra lit update`，只有确实要重取元数据才加 `--refresh-meta`。
- 分类取 `ra lit status` 里列出的；需要新分类直接写新名字，Obsidian 视图会自动多出一个标签页。

入库后一律是**未读**。PDF 被重命名为英文文章原题放进 `docs/literature/papers/<分类>/`，笔记生成在 `docs/literature/notes/<中文标题>.md`，`Literature.base` 与 `references.bib` 自动刷新。

要生成全文翻译与总结，接着用 **article-translate-analyze** skill。

## 检索

```bash
uv run ra lit search "多态性" --category "淀粉样结构与多态性" --jcr-q Q1 --if-min 15 --sort if
```

覆盖中文译文、总结、手写笔记与英文 PDF 全文。中文可子串匹配（trigram 索引）。

过滤项：`--category` `--jcr-q Q1` `--if-min 15` `--cas-tier 1区` `--cas-top` `--status read|unread` `--tag X`。
排序：`--sort score|if|year|added|citekey|cas`。缺值一律排最后。

每条结果带 `has_research_card`，为真表示这篇也走过 `ra ingest` 的研究线、有带句级引用的卡片，可以用 `ra kb card <doi>` 看。

读单篇：

```bash
uv run ra lit get <citekey|中文标题|DOI>        # 加 --no-body 只要元数据
```

## 移出

```bash
uv run ra lit remove <citekey> --yes
```

笔记与 PDF 默认移到 `papers/.trash/`，可恢复；`--delete-files` 才真删。**必须用这个命令**，
不要只去删 `notes/` 里的文件或只删库里的行——两边不一致时同步会把它加回来。

删除是不可逆的操作，先向用户确认要删哪一篇、确认后再加 `--yes`。

## 改状态

```bash
uv run ra lit update <citekey> --status read --rating 5
uv run ra lit update <citekey> --category "预测方法与机器学习"     # 会自动把 PDF 搬到新分类目录
uv run ra lit update <citekey> --tag TANGO                        # 追加标签
uv run ra lit update <citekey> --tags a,b                         # 整体替换
uv run ra lit update <citekey> --title-zh "新标题"                # 会连带重命名笔记文件
```

用户说「标记成已读」时用这个，不要去手改 Markdown 的 frontmatter。

## 期刊指标

```bash
uv run ra lit metrics --journal "Nature Biotechnology"     # 不入库直接查
uv run ra lit metrics --doi 10.1038/nbt1012
uv run ra lit enrich --scope missing                       # 批量补齐库内缺指标的条目
uv run ra lit import-jcr ~/Downloads/JCR_2026.csv --edition 2026   # 官方表，最高优先级
```

三级数据源优先级：官方 JCR CSV > EasyScholar > OpenAlex 开放指标。`metrics_source` 字段说明这条指标来自哪一级。

**分区值带学科前缀**（`'化学3区'`、`'综合性期刊1区'`），所以筛分区用数字列：`--cas-rank 1`。
`--cas-tier` 是子串匹配，适合按学科筛（如 `--cas-tier 化学`）。不要假设 `cas_tier` 等于 `'1区'`。

**不是每本刊都有全套字段。** 实测 PNAS 只有中科院基础版分区，没有 IF 和 JCR 分区。
这时如实说「EasyScholar 没有这本刊的 IF 与 JCR 分区」，不要去别处找个数字填上。
`cas_edition` 会标明分区来自「升级版」还是「基础版」，汇报时带上。

**不要把 `openalex_citedness_2yr` 当影响因子说给用户**——它是两年篇均被引，和官方 JCR IF 不是一回事，字段也是分开存的。

预印本、会议论文集、图书章节的 IF 与各分区字段**强制为空**，表格里显示 `—`。用户问「这篇预印本几区」时直接说明它没有分区，不要去找一个数字来填。

## 从 Zotero 迁移

```bash
uv run ra lit import-zotero --category "预测方法与机器学习"            # 桌面端本地 API
uv run ra lit import-zotero --bib export.bib --category "……"           # 导出的 .bib
```

本地 API 需要用户在 Zotero 的 设置 → 高级 里勾选「允许本机其他应用与 Zotero 通信」。连不上会明确报出来，这时建议用户改用 `--bib`。加 `--copy-pdf` 会一并复制 Zotero storage 里的 PDF。

已在库中的条目会被跳过并计入 `stats.skipped`，不会重复入库。

## 引用输出

```bash
uv run ra lit cite <citekey> <citekey> --format markdown     # 或 bibtex / csl-json
uv run ra lit export-bib                                     # 重写 docs/literature/references.bib
```

## 维护

```bash
uv run ra lit check            # 重复 DOI、缺失 PDF、预印本指标合规性、视图是否过期
uv run ra lit dedupe           # 预览重复项；加 --apply 执行无损合并
uv run ra lit reindex          # 忽略 mtime 缓存的全量重建（数据库损坏或手工大批量改动之后）
uv run ra lit sync-base        # 手动刷新 Literature.base 与 references.bib
```

`check` 的 findings 带稳定 code（如 `lit.preprint_has_if`、`lit.missing_pdf`、`lit.note_unreadable`），可以照 code 分类汇报给用户。

## 用户在 Obsidian 里改过东西怎么办

什么都不用做。`notes/*.md` 是真相源，每个读命令开头都会按 mtime 增量同步，改动会自动进库，
并在 `warnings` 里报出「已从 notes/ 同步 N 篇…」。

**所以不要主动建议用户跑 `ra lit reindex`。** 只有两种情况才需要它：数据库文件损坏，
或者用户在外部批量改了很多笔记想强制全量重读。

## 硬规则

- **`## 我的笔记` 一个字节都不能动**。它受字节级保护：任何写入都会原样搬运这一段，内容不一致时工具直接中止并报 `NotesModified`。不要试图绕过，也不要自己用文件工具改写这一段。
- **不要手改 `Literature.base`、`references.bib`、`.obsidian/types.json`**。它们由命令生成，手改会在下次刷新时被覆盖。
- **你不要手改笔记的 YAML frontmatter**，改元数据走 `ra lit update`。（用户自己在 Obsidian 里改是设计内的，会被自动同步。）
- **PDF 绝不进 Git**。`docs/literature/papers/` 已被 .gitignore 忽略，不要用 `git add -f` 之类绕过。
- **密钥不经过你**。用户要配 EasyScholar 密钥时，让他自己运行
  `uv run ra lit configure --easyscholar-key <KEY>`，不要让他把密钥贴进对话。
