"""Obsidian 交互层：生成 Literature.base、.obsidian/types.json 与状态徽章 CSS。

Bases 语法按官方文档（https://obsidian.md/help/bases/syntax）：view 对象的键是 camelCase
（type / name / filters / order / limit / groupBy / groupOrder / summaries），官方文档里
没有 sort 键，所以这里一律不写 sort，排序交给 Obsidian 里点列头。

每次增删改条目都会重新生成 Literature.base；输出是确定性的（字段顺序固定、分类按
store 的顺序），所以内容没变时 Git 不会出现无意义 diff。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.frozen import REPO_ROOT

from . import config

#: 表格列顺序：第 1 列是文件名（中文标题），第 2、3 列是「切换已读」与 Status
COLUMNS = (
    "file.name", "note.read", "formula.Status", "note.journal", "note.year",
    "note.jcr_if", "note.jcr_q", "note.cas_tier", "note.cas_top", "note.soaring_tier",
    "note.warning", "note.category", "note.pdf", "note.tags", "note.rating",
)

DISPLAY_NAMES = {
    "file.name": "中文标题",
    "note.read": "切换已读",
    "formula.Status": "Status",
    "note.title": "英文原题",
    "note.journal": "期刊",
    "note.year": "年份",
    "note.jcr_if": "JCR IF",
    "note.jcr_q": "JCR 分区",
    "note.cas_tier": "中科院分区",
    "note.cas_rank": "中科院区号",
    "note.cas_top": "Top",
    "note.cas_edition": "中科院版本",
    "note.soaring_tier": "新锐分区",
    "note.soaring_top": "新锐Top",
    "note.jci": "JCI",
    "note.warning": "预警",
    "note.category": "分类",
    "note.pdf": "PDF",
    "note.tags": "标签",
    "note.rating": "星级",
    "note.metrics_source": "指标来源",
}

FORMULAS = {
    "Status": 'if(read, "🟢 READ", "🔴 UNREAD")',
}

#: Obsidian 属性类型，决定 read 渲染成复选框、year 渲染成数字
PROPERTY_TYPES = {
    "read": "checkbox",
    "cas_top": "checkbox",
    "year": "number",
    "rating": "number",
    "jcr_if": "number",
    "jcr_if5": "number",
    "openalex_citedness_2yr": "number",
    "tags": "tags",
    "authors": "multitext",
    "collections": "multitext",
    "citekey": "text",
    "title": "text",
    "title_zh": "text",
    "journal": "text",
    "doi": "text",
    "pmid": "text",
    "arxiv": "text",
    "item_type": "text",
    "category": "text",
    "jcr_q": "text",
    "cas_tier": "text",
    "cas_rank": "number",
    "cas_small": "text",
    "cas_edition": "text",
    "soaring_tier": "text",
    "soaring_rank": "number",
    "soaring_small": "text",
    "soaring_top": "checkbox",
    "jci": "number",
    "warning": "text",
    "metrics_source": "text",
    "volume": "text",
    "issue": "text",
    "pages": "text",
    "publisher": "text",
}

STATUS_CSS = """/* 文献阅读状态徽章 —— 由 ra lit sync-base 生成，勿手改 */
/* 单篇笔记顶部属性栏：read 复选框旁渲染红底 🔴 UNREAD / 绿底 🟢 READ 胶囊 */
.metadata-property[data-property-key="read"] .metadata-property-value::after {
  content: "🔴 UNREAD";
  margin-inline-start: 0.6em;
  padding: 0.1em 0.55em;
  border-radius: 999px;
  font-size: 0.78em;
  font-weight: 600;
  letter-spacing: 0.02em;
  background: var(--color-red);
  color: white;
}
.metadata-property[data-property-key="read"]:has(input[type="checkbox"]:checked)
  .metadata-property-value::after {
  content: "🟢 READ";
  background: var(--color-green);
}
/* 预警期刊的刊名标红，避免误投 */
.metadata-property[data-property-key="warning"] .metadata-property-value {
  color: var(--color-orange);
  font-weight: 600;
}
"""


def _view(name: str, filters=None, *, limit: int | None = None) -> dict:
    v: dict = {"type": "table", "name": name, "order": list(COLUMNS)}
    if filters:
        v["filters"] = filters
    if limit:
        v["limit"] = limit
    return v


def build_base(categories: list[str]) -> dict:
    """生成 Literature.base 的数据结构。分类有增减时视图自动跟着增减。"""
    notes_rel = config.notes_dir().resolve()
    try:
        folder = str(notes_rel.relative_to(REPO_ROOT.resolve())).replace("\\", "/")
    except ValueError:
        folder = notes_rel.name
    views = [
        _view("全部文献"),
        _view("🔴 Unread", {"and": ["!read"]}),
        _view("🟢 Read", {"and": ["read"]}),
    ]
    views += [_view(c, {"and": [f'category == "{c}"']}) for c in categories]
    views += [
        _view("JCR Q1", {"and": ['jcr_q == "Q1"']}),
        # 必须用 cas_rank 这个数字列：接口返回的 cas_tier 是 '综合性期刊1区' 这种带学科前缀的串，
        # 拿 `cas_tier == "1区"` 比永远不中。
        _view("中科院1区与Top", {"or": ["cas_rank == 1", "cas_top"]}),
    ]
    props = {k: {"displayName": v} for k, v in DISPLAY_NAMES.items()}
    return {
        "filters": {"and": [f'file.inFolder("{folder}")', 'file.ext == "md"']},
        "formulas": dict(FORMULAS),
        "properties": props,
        "views": views,
    }


def write_base(categories: list[str], path: str | Path | None = None) -> Path:
    p = Path(path) if path else config.base_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    text = ("# 由 `ra lit sync-base` 生成，勿手改；分类有增减时视图会自动跟着变。\n"
            + yaml.safe_dump(build_base(categories), allow_unicode=True, sort_keys=False,
                             default_flow_style=False, width=4096))
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        p.write_text(text, encoding="utf-8")
    return p


def write_types(path: str | Path | None = None) -> Path:
    """合并写入 .obsidian/types.json，保留用户已有的其他属性类型。"""
    p = Path(path) if path else config.vault_dir() / "types.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"types": {}}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8")) or {"types": {}}
        except json.JSONDecodeError:
            data = {"types": {}}
    data.setdefault("types", {}).update(PROPERTY_TYPES)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def write_css(path: str | Path | None = None) -> Path:
    p = Path(path) if path else config.vault_dir() / "snippets" / "literature-status.css"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text(encoding="utf-8") != STATUS_CSS:
        p.write_text(STATUS_CSS, encoding="utf-8")
    return p


def sync(store, *, with_vault: bool = True) -> dict:
    """每次增删改后调用：刷新 Literature.base（以及首次写入 types.json 与 CSS）。"""
    cats = config.categories(store.categories())
    out = {"base": str(write_base(cats)), "views": 5 + len(cats), "categories": cats}
    if with_vault:
        out["types"] = str(write_types())
        out["css"] = str(write_css())
    return out
