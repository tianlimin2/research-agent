# docs/literature/ 速查

文献库的真相源。完整说明见 [../文献管理指南.md](../文献管理指南.md)。

| 路径 | 进 Git | 说明 |
| --- | --- | --- |
| `Literature.base` | ✅ | Obsidian Bases 数据库视图，8 个标签页。**由 `ra lit sync-base` 生成，勿手改。** |
| `references.bib` | ✅ | 自动导出的 BibTeX 引用库，供 LaTeX / Pandoc 直接引用。**勿手改。** |
| `notes/<中文标题>.md` | ✅ | 每篇一个笔记：YAML 元数据 + 期刊指标 + 全文翻译 + 六节总结 + `## 我的笔记` |
| `papers/<分类>/*.pdf` | ❌ | PDF 全文与补充材料，按英文文章原题命名。版权文件，`.gitignore` 已忽略 |

## 在 Obsidian 里用

把**仓库根目录**作为 vault 打开（不是 `docs/`，因为 `.obsidian/` 在根目录），然后打开 `docs/literature/Literature.base`。

视图标签页：

- `全部文献` —— 总览
- `🔴 Unread` / `🟢 Read` —— 在 Unread 里勾选第 2 列「切换已读」，条目自动移到 Read
- 每个分类一个标签页 —— 新增分类后 `ra lit sync-base` 会自动多出对应视图
- `JCR Q1` / `中科院1区与Top` —— 按分区筛高水平文献

第 1 列是中文标题（点进去就是笔记），第 2 列是「切换已读」复选框，第 3 列 `Status` 实时显示 `🔴 UNREAD` / `🟢 READ`。

单篇笔记顶部属性栏的 `read` 复选框旁也有红/绿胶囊徽章，由 `.obsidian/snippets/literature-status.css` 渲染。**首次使用要在 Obsidian 的 设置 → 外观 → CSS 代码片段 里启用 `literature-status`**，启用后若没立刻生效按 `Cmd + R` 重载界面。

## 三条底线

- **这里是真相源，数据库是缓存。** 在 Obsidian 里勾选已读、改分类、加标签都算数：下一次 `ra lit` 读命令会按 mtime 自动把改动同步进库，不需要你记得跑 `reindex`。
- **`## 我的笔记` 受字节级保护。** 任何 `ra lit` 写入都会原样搬运这一段；内容不一致时命令直接中止并报错，手写思考不会被覆盖。
- **删一篇要用 `ra lit remove`，别只删笔记文件。** 反之，只从库里删行是没用的——笔记还在，下次同步又会被加回来。

## 这里不存什么

- **不设 `journals/`**：期刊指标直接写进每篇笔记的 YAML，刊名以纯文本存在 `journal` 字段，指标缓存在 `kb/kb.sqlite` 的 `lit_journals` 表。
- **不设 `translations/`**：译文与总结就是笔记正文，结构扁平。
- **不存证据笔记**：带页码与原文引文的核验结果在 [`../lit_explain/`](../lit_explain/)。
