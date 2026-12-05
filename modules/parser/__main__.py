"""M2 独立 CLI。

  python -m modules.parser fetch 10.1038/xxxx        # 按 DOI 获取并解析（OA 优先）
  python -m modules.parser file paper.xml --doi ...  # 解析本地 JATS/TEI/PDF
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.validators import validate_spans
from modules.common import trace

from .fetch import fetch_document
from .jats import parse_jats
from .pdf import parse_pdf
from .tei import parse_tei


def _summary(doc) -> dict:
    v = validate_spans(doc.spans, doc.text)
    return {
        "doi": doc.doi, "title": doc.title, "kind": doc.fulltext_kind, "confidence": doc.parse_confidence,
        "flags": doc.flags, "chars": len(doc.text),
        "paragraphs": len(doc.paragraphs()), "sentences": len(doc.sentences()),
        "sections": sorted({s["section"] for s in doc.paragraphs()}),
        "references": len(doc.references), "span_check": v.to_dict(),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m modules.parser")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("doi")
    f.add_argument("--refresh", action="store_true")
    f.add_argument("--dump", action="store_true", help="输出完整 ParsedDoc JSON")
    l = sub.add_parser("file")
    l.add_argument("path")
    l.add_argument("--doi", required=True)
    l.add_argument("--dump", action="store_true")
    a = ap.parse_args(argv)

    with trace.run("parse"):
        if a.cmd == "fetch":
            doc = fetch_document({"doi": a.doi}, refresh=a.refresh)
        else:
            data = Path(a.path).read_bytes()
            if data[:4] == b"%PDF":
                doc = parse_pdf(data, doi=a.doi)
            elif b"tei-c.org" in data[:2000]:
                doc = parse_tei(data, doi=a.doi)
            else:
                doc = parse_jats(data, doi=a.doi)
    out = doc.to_dict() if a.dump else _summary(doc)
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
