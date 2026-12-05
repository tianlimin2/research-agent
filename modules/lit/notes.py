"""笔记文件：docs/literature/notes/<中文标题>.md 的读写。

真相源是这些 Markdown 文件，lit_* 表只是索引与缓存——所以 `ra lit reindex`
能完全从 notes/ 与 papers/ 重建数据库。

硬约束：文件底部 `## 我的笔记` 段落受字节级保护。任何写入（enrich / note / dedupe）
都把这一段原样搬过去；若调用方给出的内容与现有字节不一致，立即中止并报
NotesModified，绝不覆盖手写思考。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml

from . import config
from .store import METRIC_FIELDS

#: 这些指标字段不写进 frontmatter：other_ranks 是嵌套 dict，放进 YAML 属性里只会碍眼。
#: 它存在库里，`ra lit get` / `ra lit metrics` 会返回。
SKIP_FRONTMATTER = ("other_ranks",)

HUMAN_HEADING = "## 我的笔记"
#: 骨架正文的标记，check 用它判断「还没译文与总结」
SKELETON_MARKER = "待 article-translate-analyze 生成"
PDF_LINE = "本地 PDF："

#: YAML frontmatter 的字段顺序（人看的顺序，不是字母序）
FRONTMATTER_ORDER = (
    "citekey", "read", "title", "title_zh", "authors", "year", "journal",
    "volume", "issue", "pages", "publisher",            # 书目字段：references.bib 需要
    "doi", "pmid", "arxiv",
    "item_type", "category", "collections", "tags", "rating", "pdf",
    *(f for f in METRIC_FIELDS if f not in SKIP_FRONTMATTER),
)
#: 这几个存在 item["meta"] 里，写 frontmatter 时提到顶层，读回时再放回 meta
META_FRONTMATTER = ("volume", "issue", "pages", "publisher")

SKELETON = """## 一、文章概况

<!-- 待 article-translate-analyze 生成 -->

## 二、全文翻译

<!-- 待 article-translate-analyze 生成：保留章节结构，含正文全部段落、Methods 与全部图表图注 -->

## 三、原文总结

<!-- 待 article-translate-analyze 生成：1. 内容摘要 / 2. 分节总结 / 3. 技术细节 /
     4. 主要结论与依据 / 5. 背景知识 / 6. 局限与存疑 -->

## 四、延伸
"""

_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


class NotesModified(RuntimeError):
    """`## 我的笔记` 的字节会被改动，写入已中止。"""


def safe_filename(title: str, *, ext: str = ".md") -> str:
    name = _UNSAFE.sub("_", (title or "").strip()).strip(". ")
    name = re.sub(r"\s+", " ", name)[:180].strip()
    return (name or "未命名") + ext


def note_path(title_zh: str) -> Path:
    return config.notes_dir() / safe_filename(title_zh)


# ---------------- 读 ----------------
def split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        return {}, text
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"frontmatter 不是合法 YAML：{e}") from e
    return (fm if isinstance(fm, dict) else {}), text[m.end():]


def split_human(body: str) -> tuple[str, str]:
    """把正文切成（主体, 我的笔记）。没有这一节时返回空字符串。"""
    i = body.find("\n" + HUMAN_HEADING)
    if body.startswith(HUMAN_HEADING):
        return "", body[len(HUMAN_HEADING):].lstrip("\n")
    if i < 0:
        return body, ""
    return body[:i], body[i + 1 + len(HUMAN_HEADING):].lstrip("\n")


def read_note(path: str | Path) -> dict:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    fm, body = split_frontmatter(text)
    main, human = split_human(body)
    return {"path": p, "frontmatter": fm, "body": main.strip("\n"), "human": human,
            "human_sha256": _sha(human)}


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def human_notes(path: str | Path) -> str:
    p = Path(path)
    return read_note(p)["human"] if p.exists() else ""


# ---------------- 写 ----------------
def frontmatter_for(item: dict) -> dict:
    """条目 → YAML frontmatter。指标字段为 None 时也保留键，Obsidian 里显示为空。"""
    m = item.get("meta") or {}
    fm = {}
    for k in FRONTMATTER_ORDER:
        v = m.get(k) if k in META_FRONTMATTER else item.get(k)
        if k == "read":
            v = bool(v)
        if k == "pdf" and v:
            v = v if str(v).startswith("[[") else f"[[{Path(str(v)).name}]]"
        fm[k] = v
    return fm


def render(item: dict, body: str, human: str) -> str:
    fm = yaml.safe_dump(frontmatter_for(item), allow_unicode=True, sort_keys=False,
                        default_flow_style=False, width=4096)
    head = f"---\n{fm}---\n\n"
    pdf = item.get("pdf")
    if pdf:
        link = pdf if str(pdf).startswith("[[") else f"[[{Path(str(pdf)).name}]]"
        head += f"{PDF_LINE}{link}\n\n"
    out = head + (body.strip("\n") or SKELETON.strip("\n")) + "\n\n" + HUMAN_HEADING + "\n"
    if human.strip():
        out += "\n" + human.rstrip("\n") + "\n"
    return out


def write_note(item: dict, *, body: str | None = None, human: str | None = None,
               path: str | Path | None = None, merge_human: bool = False) -> Path:
    """写笔记。body 为 None 时保留已有正文。

    human 的规则（字节级保护）：
      - 不给 human：原样搬运现有的 `## 我的笔记`，这是绝大多数调用的情形；
      - 给了 human 且与现有字节一致：照写；
      - 给了 human 且不一致：默认报 NotesModified 中止。只有 merge_human=True 且新内容
        以现有内容为前缀（纯追加）时才允许，确保已有的每个字节都还在。
    """
    p = Path(path) if path else note_path(item.get("title_zh") or item.get("title") or item["citekey"])
    p.parent.mkdir(parents=True, exist_ok=True)
    old = read_note(p) if p.exists() else None
    existing = old["human"] if old else ""
    final = existing
    if human is not None and _sha(human) != _sha(existing):
        if not existing.strip():
            final = human
        elif merge_human and human.startswith(existing):
            final = human
        else:
            raise NotesModified(
                f"{p.name}: `{HUMAN_HEADING}` 现有 {len(existing.encode())} 字节与待写入内容不一致"
                f"{'（只允许纯追加）' if merge_human else ''}，写入已中止")
    text = render(item, body if body is not None else (old["body"] if old else ""), final)
    p.write_text(text, encoding="utf-8")
    return p


def rename_note(old: str | Path, new_title_zh: str) -> Path:
    """改中文标题时搬文件，不改内容。目标已存在则报错。"""
    src = Path(old)
    dst = note_path(new_title_zh)
    if dst == src:
        return src
    if dst.exists():
        raise FileExistsError(f"{dst.name} 已存在")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return dst


# ---------------- 索引用 ----------------
def index_text(path: str | Path) -> str:
    """供全文索引的中文内容：正文 + 手写笔记，去掉 frontmatter 与 HTML 注释。"""
    n = read_note(path)
    text = n["body"] + "\n" + n["human"]
    return re.sub(r"<!--.*?-->", " ", text, flags=re.S)


def scan_notes() -> list[dict]:
    """遍历 notes/ 下所有笔记，返回 frontmatter + 路径。用于 reindex 与 sync-base。"""
    d = config.notes_dir()
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*.md")):
        try:
            out.append(read_note(p))
        except (ValueError, UnicodeDecodeError) as e:
            out.append({"path": p, "frontmatter": {}, "body": "", "human": "", "error": repr(e)})
    return out
