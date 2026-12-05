"""M1 独立 CLI。

  # agent 自己写好英文 query，读结果后自己判断相关性（agent-loop 模式的用法）
  python -m modules.retriever "淀粉样蛋白多晶型与疾病亚型的关系" --query "amyloid polymorph disease subtype" --query "fibril strain" --json
  # 交给无头 agent 改写与排序
  ra --executor claude-code search "淀粉样蛋白多晶型与疾病亚型的关系"
"""
from __future__ import annotations

import argparse
import json
import sys

from modules.common import trace

from .search import search


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m modules.retriever")
    ap.add_argument("question")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--no-agent", action="store_true", help="即使有无头执行器也不做 agent 改写与排序")
    ap.add_argument("--no-snowball", action="store_true")
    ap.add_argument("--source", action="append", help="只用指定源，可重复")
    ap.add_argument("--query", action="append", help="直接给定英文 query，跳过改写")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON（含摘要与检索轨迹）")
    ap.add_argument("--abstracts", action="store_true", help="列表里附上摘要，便于 agent 判断相关性")
    a = ap.parse_args(argv)

    with trace.run("retrieve") as t:
        r = search(a.question, top_k=a.top, use_agent=False if a.no_agent else None, snowball=not a.no_snowball,
                   sources=a.source, queries=a.query)
    if a.json:
        json.dump(r.to_dict(), sys.stdout, ensure_ascii=False, indent=2)
        print()
        return 0
    print(f"queries: {r.queries}")
    for i, p in enumerate(r.papers, 1):
        rel = f"rel={p['relevance']:.2f} " if p.get("relevance") is not None else ""
        oa = "OA " if p.get("is_oa") else "   "
        print(f"{i:2d}. {rel}{oa}{p.get('year')} {p.get('doi') or '-'}  {(p.get('title') or '')[:90]}  [{','.join(p['sources'])}]")
        if a.abstracts and p.get("abstract"):
            print(f"      {p['abstract'][:600]}")
    if r.errors:
        print(f"\n{len(r.errors)} 个源出错（见 trace）", file=sys.stderr)
    print(f"\ntrace: {t.path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
