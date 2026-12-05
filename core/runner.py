"""评测跑批（冻结区）。指标定义、判分、held-out 访问控制都在这里。

评测需要无头 agent（--executor claude-code）：被测任务和裁判都是新上下文的无头 agent，
裁判的执行方式固定在 core/frozen.py，不受 routing.yaml 影响。

eval 集格式（每行一个 JSON）：
  eval/<split>/retrieval.jsonl    {"id", "question", "must_find": [doi, ...]}
  eval/<split>/translation.jsonl  {"id", "kind": "methods|results|caption", "en", "zh_ref"?,
                                   "glossary": [{"en", "zh", "do_not_translate"}]}
  eval/<split>/summary.jsonl      {"id", "doi", "published"?, "gold": {question, method, key_result, limitation}}
                                  原文快照在 eval/<split>/docs/<id>.json（ParsedDoc），保证重跑可复现
  eval/<split>/regression.jsonl   {"suite", "id"}  曾经失败后被修好的用例，新改动不得让它们倒退

split 为 dev（agent 可见）或 holdout（冻结，只在合并前跑一次）。
"""
from __future__ import annotations

import json
import random
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core.frozen import BUDGET, JUDGE_AUDIT_RATE, REPO_ROOT
from core.judge import judge_coverage, judge_similarity, judge_support
from core.validators import term_consistency, validate_paper_card

EVAL_DIR = REPO_ROOT / "eval"
SCORES = EVAL_DIR / "scores.jsonl"
AUDIT_DIR = EVAL_DIR / "judge_audit"

# 设计文档“四组指标”的起步目标。direction: 1 越大越好，-1 越小越好
TARGETS = {
    "retrieval.recall@20": (0.80, 1),
    "translation.term_consistency": (0.98, 1),
    "translation.backtranslation_sim": (0.88, 1),
    "summary.citation_verifiable": (0.95, 1),
    "summary.hallucination_rate": (0.02, -1),
    "summary.coverage": (0.85, 1),
}
SUITES = ("retrieval", "translation", "summary")
FIELDS = ("question", "method", "key_result", "limitation")


class HoldoutLocked(PermissionError):
    pass


@dataclass
class SuiteResult:
    suite: str
    split: str
    harness_version: str
    metrics: dict[str, float | None]
    per_case: dict[str, dict] = field(default_factory=dict)
    n: int = 0
    errors: list[str] = field(default_factory=list)


def load_cases(split: str, suite: str) -> list[dict]:
    p = EVAL_DIR / split / f"{suite}.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def regression_ids(split: str) -> set[tuple[str, str]]:
    return {(c["suite"], c["id"]) for c in load_cases(split, "regression")}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


class _Audit:
    """抽样记录 judge 的判定，供人工复核 judge 本身的准确率。"""

    def __init__(self, rate: float, seed: int):
        self.rate, self.rng, self.items = rate, random.Random(seed), []

    def maybe(self, kind: str, payload: dict, verdict: dict):
        if self.rng.random() < self.rate:
            self.items.append({"kind": kind, "payload": payload, "judge": verdict})


# ---------------- 各套件 ----------------
def run_retrieval(cases, audit) -> tuple[dict, dict]:
    from modules.retriever import search

    per = {}
    for c in cases:
        r = search(c["question"], top_k=20)
        got = {p.get("doi") for p in r.papers}
        must = {d.lower() for d in c["must_find"]}
        per[c["id"]] = {"recall@20": len(got & must) / len(must) if must else None,
                        "missed": sorted(must - got)}
    return {"retrieval.recall@20": _mean(v["recall@20"] for v in per.values())}, per


def run_translation(cases, audit) -> tuple[dict, dict]:
    from modules.agent import runtime
    from modules.translator import backtranslate_spec, translate_spec

    per = {}
    for c in cases:
        gl = [{"en": g["en"], "zh": g.get("zh"), "status": "locked", "do_not_translate": g.get("do_not_translate", False),
               "note": None, "first_seen": None, "version": 1} for g in c.get("glossary", [])]
        para = {"id": "p1", "section": c.get("kind", "other"), "text": c["en"]}
        try:
            zh = runtime.run(translate_spec([para], None, gl)).get("p1", "")
        except runtime.ValidationFailed as e:  # 锁定术语反复不对：按 agent 最后一次输出计分
            zh = next((u["zh"] for u in (e.output or {}).get("units", []) if u["span_id"] == "p1"), "")
        tc, _, misses = term_consistency(c["en"], zh, gl)
        back = runtime.run(backtranslate_spec(zh)) if zh else ""
        sim = judge_similarity(c["en"], back) if zh else 0.0
        audit.maybe("similarity", {"en": c["en"], "zh": zh, "back": back}, {"score": sim})
        per[c["id"]] = {"term_consistency": tc, "backtranslation_sim": sim, "term_misses": misses, "zh": zh}
    return {
        "translation.term_consistency": _mean(v["term_consistency"] for v in per.values()),
        "translation.backtranslation_sim": _mean(v["backtranslation_sim"] for v in per.values()),
    }, per


def load_snapshot(split: str, case_id: str):
    from modules.parser.document import ParsedDoc

    p = EVAL_DIR / split / "docs" / f"{case_id}.json"
    return ParsedDoc.from_dict(json.loads(p.read_text(encoding="utf-8"))) if p.exists() else None


def run_summary(cases, audit, split) -> tuple[dict, dict]:
    from modules.agent import runtime
    from modules.summarizer import summarize_card

    per = {}
    for c in cases:
        doc = load_snapshot(split, c["id"])
        if doc is None:
            per[c["id"]] = {"error": "缺少原文快照，先跑 `ra eval snapshot`"}
            continue
        idx = doc.span_index()
        try:
            card, _ = summarize_card(doc)
            valid = validate_paper_card(card, idx, doc.text).ok
        except runtime.ValidationFailed as e:
            card, valid = e.output, False
        except Exception as e:  # noqa: BLE001
            per[c["id"]] = {"error": repr(e)}
            continue
        verifiable, halluc, cover, fields = [], [], [], {}
        for f in FIELDS:
            fv = (card or {}).get(f) or {}
            value = fv.get("value")
            gold = c["gold"].get(f)
            # 覆盖率：对照 gold 卡片
            cv = judge_coverage(f, value, gold)
            audit.maybe("coverage", {"field": f, "model": value, "gold": gold}, cv)
            cover.append({"covered": 1.0, "partial": 0.5, "missed": 0.0}[cv["verdict"]] if gold or value else None)
            if not value:
                fields[f] = {"value": None, "coverage": cv["verdict"]}
                continue
            # 引用可核验：exact match（整卡校验通过）且 judge 认为确实支持
            cited = [idx[s]["text"] for s in fv.get("spans", []) if s in idx]
            sv = judge_support(f, value, cited) if cited else {"verdict": "unsupported", "reason": "无有效引用"}
            if cited:
                audit.maybe("support", {"field": f, "value": value, "cited": cited}, sv)
            verifiable.append(1.0 if (valid and sv["verdict"] == "supported") else 0.0)
            halluc.append(1.0 if sv["verdict"] == "unsupported" else 0.0)
            fields[f] = {"value": value, "support": sv["verdict"], "coverage": cv["verdict"]}
        per[c["id"]] = {"valid": valid, "citation_verifiable": _mean(verifiable),
                        "hallucination_rate": _mean(halluc), "coverage": _mean(cover), "fields": fields}
    ok = [v for v in per.values() if "error" not in v]
    return {
        "summary.citation_verifiable": _mean(v["citation_verifiable"] for v in ok),
        "summary.hallucination_rate": _mean(v["hallucination_rate"] for v in ok),
        "summary.coverage": _mean(v["coverage"] for v in ok),
    }, per


# ---------------- 入口 ----------------
def run_suite(suite: str, split: str = "dev", *, allow_holdout: bool = False, seed: int = 0) -> SuiteResult:
    from modules.common import trace
    from modules.common.config import harness_version

    if split == "holdout" and not allow_holdout:
        raise HoldoutLocked("held-out 集只在合并前由 RSI 闸门运行；手动运行需显式 --allow-holdout")
    cases = load_cases(split, suite)
    audit = _Audit(JUDGE_AUDIT_RATE, seed)
    with trace.run(f"eval-{suite}-{split}"):
        if suite == "retrieval":
            metrics, per = run_retrieval(cases, audit)
        elif suite == "translation":
            metrics, per = run_translation(cases, audit)
        elif suite == "summary":
            metrics, per = run_summary(cases, audit, split)
        else:
            raise ValueError(f"未知套件 {suite}")
    hv = harness_version()
    if audit.items:
        AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        p = AUDIT_DIR / f"pending-{time.strftime('%Y%m%d-%H%M%S')}-{suite}-{split}.jsonl"
        with p.open("w", encoding="utf-8") as f:
            for it in audit.items:
                f.write(json.dumps(it | {"harness_version": hv}, ensure_ascii=False) + "\n")
    return SuiteResult(suite, split, hv, metrics, per, n=len(cases))


def run_repeated(suite: str, split: str = "dev", repeats: int = 3, **kw) -> dict:
    """跑 repeats 次取中位数；noise 为各次结果的极差，作为显著性门槛。"""
    repeats = min(repeats, BUDGET["max_eval_repeats"])
    runs = [run_suite(suite, split, seed=i, **kw) for i in range(repeats)]
    keys = runs[0].metrics.keys()
    out = {"suite": suite, "split": split, "harness_version": runs[0].harness_version, "n": runs[0].n,
           "repeats": repeats, "metrics": {}, "noise": {}, "values": {}, "per_case": [r.per_case for r in runs]}
    for k in keys:
        vals = [r.metrics[k] for r in runs if r.metrics[k] is not None]
        out["values"][k] = vals
        out["metrics"][k] = round(statistics.median(vals), 4) if vals else None
        out["noise"][k] = round(max(vals) - min(vals), 4) if vals else None
    return out


def record(result: dict, note: str | None = None) -> None:
    SCORES.parent.mkdir(parents=True, exist_ok=True)
    with SCORES.open("a", encoding="utf-8") as f:
        for k, v in result["metrics"].items():
            f.write(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "harness_version": result["harness_version"],
                "split": result["split"], "metric": k, "value": v, "noise": result["noise"].get(k),
                "values": result["values"].get(k), "n": result["n"], "repeats": result["repeats"], "note": note,
            }, ensure_ascii=False) + "\n")


def history(metric: str | None = None) -> list[dict]:
    if not SCORES.exists():
        return []
    rows = [json.loads(line) for line in SCORES.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if metric is None or r["metric"] == metric]


def case_passed(suite: str, case: dict) -> bool:
    """单个用例是否“通过”，用于回归判定。"""
    if "error" in case:
        return False
    if suite == "retrieval":
        return (case.get("recall@20") or 0) >= TARGETS["retrieval.recall@20"][0]
    if suite == "translation":
        return (case.get("term_consistency") in (None, 1.0)) and (case.get("backtranslation_sim") or 0) >= 0.8
    if suite == "summary":
        return bool(case.get("valid")) and (case.get("hallucination_rate") or 0) == 0
    return False


def summarize_judge_audit(path: Path) -> dict:
    """人工复核后的审计文件：每行有 human_agrees: true/false。返回 judge 准确率。"""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    done = [r for r in rows if "human_agrees" in r]
    acc = sum(r["human_agrees"] for r in done) / len(done) if done else None
    return {"file": path.name, "reviewed": len(done), "total": len(rows), "judge_accuracy": acc}


def as_dict(r: SuiteResult) -> dict:
    return asdict(r)
