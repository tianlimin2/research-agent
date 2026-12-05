"""引用输出：BibTeX / CSL-JSON / Markdown，以及 references.bib 自动导出。

references.bib 进 Git，可被 LaTeX 与 Pandoc 直接引用；每次增删改条目自动重写。
"""
from __future__ import annotations

import re
from pathlib import Path

from . import config

_TYPES = {
    "journal-article": "article", "preprint": "misc", "book": "book", "book-chapter": "incollection",
    "proceedings-article": "inproceedings", "thesis": "phdthesis", "report": "techreport",
    "dataset": "misc", "monograph": "book",
}
_ESCAPE = {"&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_"}


def _esc(s) -> str:
    out = str(s or "")
    for k, v in _ESCAPE.items():
        out = out.replace(k, v)
    return out


def _authors(item: dict) -> str:
    """BibTeX 的 `Last, First and Last, First`。

    有 meta.author_parts（Crossref/PubMed 给的 given/family 切分）就用它，
    这样 "Lida Rahimi Araghi" 不会被按空格切错成 family="Araghi"。
    """
    parts = (item.get("meta") or {}).get("author_parts") or []
    if parts:
        return " and ".join(f"{p['family']}, {p.get('given') or ''}".strip().rstrip(",")
                            for p in parts if p.get("family"))
    out = []
    for a in item.get("authors") or []:
        parts = str(a).split()
        out.append(f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else parts[0] if parts else "")
    return " and ".join(x for x in out if x)


def to_bibtex(item: dict) -> str:
    m = item.get("meta") or {}
    kind = _TYPES.get((item.get("item_type") or "").lower(), "article")
    fields: list[tuple[str, str]] = []

    def add(k, v):
        if v not in (None, "", []):
            fields.append((k, str(v)))

    add("title", _esc(item.get("title")))
    add("author", _esc(_authors(item)))
    add("year", item.get("year"))
    if kind in ("incollection", "inproceedings"):
        add("booktitle", _esc(item.get("journal")))
    else:
        add("journal", _esc(item.get("journal")))
    add("volume", m.get("volume"))
    add("number", m.get("issue"))
    add("pages", (m.get("pages") or "").replace("-", "--") if m.get("pages") else None)
    add("publisher", _esc(m.get("publisher")))
    add("doi", item.get("doi"))
    add("issn", item.get("issn_l"))
    add("pmid", item.get("pmid"))
    if item.get("arxiv"):
        add("archivePrefix", "arXiv")
        add("eprint", item["arxiv"])
    add("note", _esc(item.get("title_zh")))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
    return f"@{kind}{{{item['citekey']},\n{body}\n}}\n"


def to_csl(item: dict) -> dict:
    m = item.get("meta") or {}
    authors = []
    for a in item.get("authors") or []:
        parts = str(a).split()
        authors.append({"family": parts[-1], "given": " ".join(parts[:-1])} if len(parts) > 1
                       else {"literal": a})
    out = {
        "id": item["citekey"], "type": "article-journal" if item.get("item_type") == "journal-article"
        else "manuscript" if item.get("item_type") == "preprint" else "document",
        "title": item.get("title"), "author": authors,
        "container-title": item.get("journal"), "DOI": item.get("doi"), "ISSN": item.get("issn_l"),
        "volume": m.get("volume"), "issue": m.get("issue"), "page": m.get("pages"),
        "publisher": m.get("publisher"),
    }
    if item.get("year"):
        out["issued"] = {"date-parts": [[item["year"]]]}
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def to_markdown(item: dict) -> str:
    """给人读的一行引用，带 DOI 链接与指标。"""
    a = item.get("authors") or []
    who = a[0] + (" 等" if len(a) > 2 else f" 与 {a[1]}" if len(a) == 2 else "") if a else "（无作者）"
    bits = [f"{who}（{item.get('year') or '年份未知'}）", f"**{item.get('title') or item['citekey']}**"]
    if item.get("journal"):
        bits.append(f"*{item['journal']}*")
    mark = []
    if item.get("jcr_if") is not None:
        mark.append(f"IF {item['jcr_if']}")
    if item.get("jcr_q"):
        mark.append(item["jcr_q"])
    if item.get("cas_tier"):
        mark.append(f"中科院{item['cas_tier']}" + ("Top" if item.get("cas_top") else ""))
    if mark:
        bits.append("（" + " · ".join(mark) + "）")
    if item.get("doi"):
        bits.append(f"<https://doi.org/{item['doi']}>")
    return "- " + " ".join(bits)


def format_items(items: list[dict], fmt: str) -> str:
    if fmt == "bibtex":
        return "".join(to_bibtex(i) for i in items)
    if fmt == "csl-json":
        import json

        return json.dumps([to_csl(i) for i in items], ensure_ascii=False, indent=2)
    if fmt == "markdown":
        return "\n".join(to_markdown(i) for i in items) + "\n"
    raise ValueError(f"未知格式 {fmt}（支持 bibtex / csl-json / markdown）")


def export(store, path: str | Path | None = None) -> tuple[Path, int]:
    p = Path(path) if path else config.bib_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    items = sorted(store.items(), key=lambda i: i["citekey"])
    text = ("% 由 `ra lit export-bib` 自动生成，勿手改。\n"
            "% 条目顺序按 citekey，内容只随文献库变化。\n\n" + "".join(to_bibtex(i) for i in items))
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        p.write_text(text, encoding="utf-8")
    return p, len(items)


def read_bib(path: str | Path) -> list[dict]:
    from .meta import from_bibtex_entry, parse_bibtex

    text = Path(path).expanduser().read_text(encoding="utf-8", errors="replace")
    return [from_bibtex_entry(e) for e in parse_bibtex(text)]


def strip_latex(s: str | None) -> str | None:
    """清掉 \\textit{} 之类命令，Zotero 导出的 .bib 常见。"""
    if not s:
        return s
    out = re.sub(r"\\[a-zA-Z]+\s*\{([^{}]*)\}", r"\1", s)
    return re.sub(r"\s+", " ", out.replace("{", "").replace("}", "")).strip()
