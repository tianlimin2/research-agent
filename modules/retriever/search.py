"""M1 检索器：query 改写 → 多源并行 → 去重合并 → 引文滚雪球 → 排序。输出带完整检索轨迹。

query 改写和相关性排序是智力任务：
- agent-loop 模式下由会话里的 agent 自己做——它写好英文 query 传进来（queries=...），读结果自己判断相关性；
- 无头模式下由 runtime.run 交给无头 agent。
多源检索、去重、滚雪球、RRF 排序都是确定性代码。
"""
from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

from modules.agent import runtime
from modules.agent.spec import TaskSpec
from modules.common import trace
from modules.common.config import prompt, routing, tool_doc

from . import sources as S

RRF_K = 60


@dataclass
class Hit:
    query: str
    source: str
    rank: int
    key: str


@dataclass
class RetrievalResult:
    question: str
    queries: list[str]
    papers: list[dict]
    trajectory: list[Hit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        for p in d["papers"]:
            p.pop("_referenced_works", None)
        return d


def title_fingerprint(title: str | None) -> str | None:
    if not title:
        return None
    words = re.findall(r"[a-z0-9]+", title.lower())
    if len(words) < 3:
        return None
    return "title:" + hashlib.sha1(" ".join(words[:16]).encode()).hexdigest()[:16]


def paper_key(p: dict) -> str | None:
    return p.get("doi") or title_fingerprint(p.get("title"))


def merge(a: dict, b: dict) -> dict:
    for k, v in b.items():
        if k == "sources":
            a["sources"] = sorted(set(a.get("sources") or []) | set(v or []))
        elif k == "is_oa":
            a["is_oa"] = bool(a.get("is_oa") or v)
        elif k == "abstract":
            if v and len(v) > len(a.get("abstract") or ""):
                a["abstract"] = v
        elif a.get(k) in (None, "", []) and v not in (None, "", []):
            a[k] = v
    return a


# ---------------- query 改写 ----------------
REWRITE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["queries", "key_terms"],
    "properties": {
        "queries": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "intent"],
                "properties": {"text": {"type": "string"}, "intent": {"type": "string"}},
            },
        },
        "key_terms": {"type": "array", "items": {"type": "string"}},
    },
}


def rewrite_spec(question: str) -> TaskSpec:
    cfg = routing()["retrieval"]
    instructions = prompt("query_rewrite") + "\n\n# 检索源说明\n\n" + tool_doc("literature_sources")

    def check(o: dict) -> list[str]:
        errs = []
        if not o["queries"]:
            errs.append("queries 为空")
        for q in o["queries"]:
            if re.search(r"[\u4e00-\u9fff]", q["text"]):
                errs.append(f"query 含中文，必须用英文检索: {q['text']}")
        return errs

    def finalize(o):
        qs = []
        for q in o["queries"]:
            t = q["text"].strip()
            if t and t not in qs:
                qs.append(t)
        return qs[: cfg["max_queries"]]

    return TaskSpec("query_rewrite", instructions, f"研究问题：{question}\n最多给出 {cfg['max_queries']} 条 query。",
                    REWRITE_SCHEMA, check, finalize, {"question": question})


def rewrite_queries(question: str) -> list[str]:
    return runtime.run(rewrite_spec(question))


# ---------------- 相关性排序 ----------------
RANK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["scores"],
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "score"],
                "properties": {"id": {"type": "integer"}, "score": {"type": "number"}},
            },
        }
    },
}


def rank_spec(question: str, papers: list[dict]) -> TaskSpec:
    lines = []
    for i, p in enumerate(papers):
        abst = (p.get("abstract") or "")[:1200]
        lines.append(f"[{i}] {p.get('title')} ({p.get('year')}, {p.get('venue')})\n{abst}")
    user = f"研究问题：{question}\n\n候选论文：\n\n" + "\n\n".join(lines)
    n = len(papers)

    def check(o):
        ids = {s["id"] for s in o["scores"]}
        missing = set(range(n)) - ids
        return [f"缺少这些候选的打分: {sorted(missing)[:20]}"] if missing else []

    return TaskSpec("rank_relevance", prompt("rank_relevance"), user, RANK_SCHEMA, check,
                    lambda o: {s["id"]: max(0.0, min(1.0, s["score"])) for s in o["scores"] if 0 <= s["id"] < n})


def agent_rank(question: str, papers: list[dict]) -> dict[int, float]:
    return runtime.run(rank_spec(question, papers))


# ---------------- 主流程 ----------------
def search(question: str, *, top_k: int = 20, use_agent: bool | None = None, snowball: bool = True,
           sources: list[str] | None = None, queries: list[str] | None = None) -> RetrievalResult:
    """use_agent 默认：有无头执行器就用 agent 改写与排序，否则只做确定性检索（RRF 排序）。"""
    cfg = routing()["retrieval"]
    srcs = sources or cfg["sources"]
    if use_agent is None:
        use_agent = runtime.headless_available()
    if queries is None:
        queries = rewrite_queries(question) if use_agent else [question]
    res = RetrievalResult(question=question, queries=queries, papers=[])

    pool: dict[str, dict] = {}
    rrf: dict[str, float] = {}

    def add(p: dict, query: str, source: str, rank: int, weight: float = 1.0):
        k = paper_key(p)
        if not k:
            return
        # 先按 DOI，再按标题指纹找已有条目（同一篇在某源缺 DOI 时也能合并）
        fp = title_fingerprint(p.get("title"))
        existing = k if k in pool else next((kk for kk, v in pool.items() if fp and title_fingerprint(v.get("title")) == fp), None)
        if existing:
            if existing.startswith("title:") and p.get("doi"):  # 升级主键为 DOI
                pool[p["doi"]] = merge(pool.pop(existing), p)
                rrf[p["doi"]] = rrf.pop(existing, 0.0)
                existing = p["doi"]
            else:
                merge(pool[existing], p)
            k = existing
        else:
            pool[k] = dict(p)
        rrf[k] = rrf.get(k, 0.0) + weight / (RRF_K + rank)
        res.trajectory.append(Hit(query=query, source=source, rank=rank, key=k))

    jobs = [(q, s) for q in queries for s in srcs]
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(S.SOURCES[s], q, cfg["per_source_limit"]): (q, s) for q, s in jobs}
        results = []
        for f, (q, s) in futs.items():
            try:
                results.append((q, s, f.result()))
            except Exception as e:
                res.errors.append(f"{s} / {q!r}: {e!r}")
                trace.log("retrieval_source_error", source=s, query=q, error=repr(e))
    # 按提交顺序合并，结果可复现
    order = {(q, s): i for i, (q, s) in enumerate(jobs)}
    for q, s, papers in sorted(results, key=lambda x: order[(x[0], x[1])]):
        for rank, p in enumerate(papers, 1):
            add(p, q, s, rank)

    if snowball and pool:
        seeds = sorted(pool, key=lambda k: -rrf[k])[: cfg["snowball_top_k"]]
        for k in seeds:
            p = pool[k]
            try:
                if not p.get("openalex_id") and p.get("doi"):
                    rec = S.openalex_by_doi(p["doi"])
                    if rec:
                        merge(p, rec)
                oid = p.get("openalex_id")
                if not oid:
                    continue
                refs = (p.get("_referenced_works") or [])[: cfg["snowball_per_paper"] * 3]
                back = S.openalex_by_ids(refs)
                back.sort(key=lambda x: -(x.get("cited_by_count") or 0))
                for rank, r in enumerate(back[: cfg["snowball_per_paper"]], 1):
                    add(r, f"snowball:backward:{k}", "openalex", rank, weight=cfg["snowball_weight"])
                fwd = S.openalex_citing(oid, cfg["snowball_per_paper"])
                for rank, r in enumerate(fwd, 1):
                    add(r, f"snowball:forward:{k}", "openalex", rank, weight=cfg["snowball_weight"])
            except Exception as e:
                res.errors.append(f"snowball {k}: {e!r}")
                trace.log("snowball_error", key=k, error=repr(e))

    ranked = sorted(pool, key=lambda k: -rrf[k])
    for k in ranked:
        pool[k]["rrf"] = round(rrf[k], 6)
    if use_agent and ranked:
        cand = [pool[k] for k in ranked[: max(top_k * 3, 40)]]
        scores = agent_rank(question, cand)
        for i, p in enumerate(cand):
            p["relevance"] = scores.get(i)
        cand.sort(key=lambda p: (-(p.get("relevance") or 0), -p["rrf"]))
        res.papers = cand[:top_k]
    else:
        res.papers = [pool[k] for k in ranked[:top_k]]

    trace.log("retrieval", question=question, queries=queries,
              trajectory=[asdict(h) for h in res.trajectory],
              final=[paper_key(p) for p in res.papers], errors=res.errors)
    return res
