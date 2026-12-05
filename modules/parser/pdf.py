"""PyMuPDF 版面启发式切分：最后手段，打低置信度标记。"""
from __future__ import annotations

import re

import pymupdf

from .document import DocBuilder, ParsedDoc, clean_ws, normalize_section

_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.\s+)?"
    r"(abstract|introduction|background|results?(?: and discussion)?|discussion|conclusions?|"
    r"methods?|materials and methods|experimental(?: section| procedures)?|online methods)\s*$",
    re.IGNORECASE,
)
_STOP = re.compile(r"^\s*(references|bibliography|acknowledg(e)?ments?)\s*$", re.IGNORECASE)
_CAPTION = re.compile(r"^\s*(fig(ure)?\.?|table)\s*\d+", re.IGNORECASE)


def parse_pdf(pdf: bytes, doi: str, source: str = "pdf", title: str = "", year: int | None = None, venue: str | None = None) -> ParsedDoc:
    b = DocBuilder(doi, title=title, year=year, venue=venue, source=source, fulltext_kind="pdf-heuristic", parse_confidence=0.4)
    if title:
        b.start_section("title", "Title")
        b.add_paragraph(title)
    headings_found = 0
    current = "other"
    b.start_section(current, "")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for page in doc:
            # blocks: (x0, y0, x1, y1, text, block_no, block_type)；双栏论文按块顺序读，GROBID 不在时只能这样
            for blk in page.get_text("blocks", sort=False):
                if blk[6] != 0:
                    continue
                raw = blk[4]
                txt = clean_ws(raw.replace("-\n", ""))
                if not txt or len(txt) < 3:
                    continue
                if _STOP.match(txt):
                    return _finish(b, headings_found)
                m = _HEADING.match(txt)
                if m:
                    headings_found += 1
                    current = normalize_section(m.group(1))
                    b.start_section(current, txt)
                    continue
                if _CAPTION.match(txt):
                    b.add_paragraph(txt, "caption")
                    continue
                if len(txt) < 40:  # 页眉页脚、页码、作者行
                    continue
                b.add_paragraph(txt, current)
    return _finish(b, headings_found)


def _finish(b: DocBuilder, headings: int) -> ParsedDoc:
    doc = b.build()
    doc.flags.append("pdf-heuristic")
    if headings < 2:
        doc.flags.append("few-headings")
        doc.parse_confidence = 0.25
    return doc
