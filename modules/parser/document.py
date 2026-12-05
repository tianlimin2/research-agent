"""篇章模型 + Span 抽取。

全文 text 是各段落按顺序拼接（段间以 "\n\n" 分隔）的纯文本；
每个段落产生一个段级 Span（p*），段内每句产生一个句级 Span（s*）。
所有 Span 的 text 都是 text[char_start:char_end] 的切片，构造上保证 exact match。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

SECTION_KINDS = ("title", "abstract", "intro", "methods", "results", "discussion", "conclusion", "caption", "other")

_SECTION_PATTERNS = [
    ("abstract", r"^\s*(abstract|summary)\s*$"),  # 只认整个标题；“Reporting summary”不是摘要
    ("intro", r"intro|background"),
    ("methods", r"method|material|experimental|procedure|approach|protocol"),
    ("results", r"result|finding"),
    ("discussion", r"discussion"),
    ("conclusion", r"conclu|outlook|perspective"),
]


def normalize_section(title: str | None, sec_type: str | None = None) -> str:
    for cand in (sec_type, title):
        if not cand:
            continue
        low = cand.lower()
        if "result" in low and "discussion" in low:
            return "results"
        for kind, pat in _SECTION_PATTERNS:
            if re.search(pat, low):
                return kind
    return "other"


# 不在这些缩写后断句
_ABBREV = r"(?<!\bFig)(?<!\bFigs)(?<!\bet al)(?<!\bi\.e)(?<!\be\.g)(?<!\bvs)(?<!\bref)(?<!\bRef)(?<!\bEq)(?<!\bNo)(?<!\bca)(?<!\bapprox)(?<!\bSupp)(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bProf)(?<!\bSt)(?<!\b[A-Z])"  # 最后一条：单个大写字母的姓名缩写
_SENT_END = re.compile(_ABBREV + r"[.!?][\"')\]]?(?=\s+[A-Z0-9(\[\"'])")


def split_sentences(text: str) -> list[tuple[int, int]]:
    """返回句子在 text 内的 [start, end) 区间（去掉首尾空白）。"""
    bounds, start = [], 0
    for m in _SENT_END.finditer(text):
        bounds.append((start, m.end()))
        start = m.end()
    bounds.append((start, len(text)))
    out = []
    for s, e in bounds:
        seg = text[s:e]
        ls = len(seg) - len(seg.lstrip())
        rs = len(seg.rstrip())
        if rs > ls:
            out.append((s + ls, s + rs))
    return out


def clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Section:
    kind: str
    title: str
    char_start: int
    char_end: int


@dataclass
class ParsedDoc:
    doi: str
    title: str = ""
    year: int | None = None
    venue: str | None = None
    source: str = ""
    fulltext_kind: str = "abstract-only"
    parse_confidence: float = 0.0
    text: str = ""
    spans: list[dict] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    # ---- 查询 ----
    def span_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.spans}

    def paragraphs(self, kinds: tuple[str, ...] | None = None) -> list[dict]:
        return [s for s in self.spans if s["id"].startswith("p") and (kinds is None or s["section"] in kinds)]

    def sentences(self) -> list[dict]:
        return [s for s in self.spans if s["id"].startswith("s")]

    def has_body(self) -> bool:
        return any(s["section"] in ("methods", "results", "discussion") for s in self.paragraphs())

    # ---- 序列化 ----
    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> "ParsedDoc":
        d = dict(d)
        d["sections"] = [Section(**s) for s in d.get("sections", [])]
        return cls(**d)


class DocBuilder:
    def __init__(self, doi: str, **meta):
        self.doc = ParsedDoc(doi=doi, **meta)
        self._parts: list[str] = []
        self._len = 0
        self._p = 0
        self._s = 0
        self._cur_section: Section | None = None

    def start_section(self, kind: str, title: str = "") -> None:
        self._close_section()
        self._cur_section = Section(kind=kind, title=title, char_start=self._len, char_end=self._len)

    def _close_section(self) -> None:
        if self._cur_section is not None:
            self._cur_section.char_end = self._len
            if self._cur_section.char_end > self._cur_section.char_start:
                self.doc.sections.append(self._cur_section)
            self._cur_section = None

    def add_paragraph(self, text: str, section: str | None = None) -> str | None:
        text = clean_ws(text)
        if not text:
            return None
        if section is None:
            section = self._cur_section.kind if self._cur_section else "other"
        if self._parts:
            self._parts.append("\n\n")
            self._len += 2
        start = self._len
        self._parts.append(text)
        self._len += len(text)
        self._p += 1
        pid = f"p{self._p}"
        self.doc.spans.append(
            {"id": pid, "doi": self.doc.doi, "section": section, "char_start": start, "char_end": self._len, "text": text}
        )
        for s, e in split_sentences(text):
            self._s += 1
            self.doc.spans.append(
                {
                    "id": f"s{self._s}",
                    "doi": self.doc.doi,
                    "section": section,
                    "char_start": start + s,
                    "char_end": start + e,
                    "text": text[s:e],
                }
            )
        return pid

    def build(self) -> ParsedDoc:
        self._close_section()
        self.doc.text = "".join(self._parts)
        return self.doc
