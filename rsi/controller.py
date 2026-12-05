"""RSI 控制器（冻结）：agent 改 harness 自己的文本与配置，过闸才合并。

回路：采集信号 → 提议（一次只改一个文件）→ 冻结区检查 → dev 评测（3 次取中位数）
      → 显著性 / 回归 / 同套件其他指标不退化 → held-out 只跑一次 → 人工确认合并 → changelog

agent 看得到：dev 集结果、失败库、trace。看不到：held-out 的任何内容。
"""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from core import runner
from core.frozen import BUDGET, REPO_ROOT, is_frozen, is_mutable

PROPOSALS = REPO_ROOT / "rsi" / "proposals"
CHANGELOG = REPO_ROOT / "rsi" / "changelog.md"
HARNESS = REPO_ROOT / "harness"
MIN_DELTA = 0.005  # 噪声带为 0 时的最小有效提升

# 指标 → 该指标对应的可改文件（提议只能落在这些文件里）
LEVERS = {
    "retrieval.recall@20": ["harness/prompts/query_rewrite.md", "harness/prompts/rank_relevance.md",
                            "harness/tools/literature_sources.md", "harness/routing.yaml"],
    "translation.term_consistency": ["harness/prompts/translate.md", "harness/prompts/term_extract.md"],
    "translation.backtranslation_sim": ["harness/prompts/translate.md", "harness/routing.yaml"],
    "summary.citation_verifiable": ["harness/prompts/summarize_card.md", "harness/routing.yaml"],
    "summary.hallucination_rate": ["harness/prompts/summarize_card.md"],
    "summary.coverage": ["harness/prompts/summarize_card.md", "harness/routing.yaml"],
}

PROPOSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["target_file", "new_content", "rationale", "expected_effect"],
    "properties": {
        "target_file": {"type": "string"},
        "new_content": {"type": "string"},
        "rationale": {"type": "string"},
        "expected_effect": {"type": "string"},
    },
}

PROPOSE_SYSTEM = """你在改进一个文献研究 agent 的 harness（任务说明、工具文档、路由配置）。每次你只能改一个文件，改动会被自动评测，只有在 dev 集上显著提升、且不让任何回归用例变差时才会被合并。

你会拿到：目标指标和它的近期分数、dev 集上失败的用例、失败库里校验器拒掉的输出，以及允许修改的文件的当前全文。

要求：
1. 先从失败用例里找出一个具体的、反复出现的失败模式，再针对它改。不要泛泛地“加强”“强调”。
2. 只改一个文件，`new_content` 给出改后的完整文件内容。改动尽量小，保留与该失败模式无关的部分。
3. 不要为评测集里的具体论文或具体问题写特例（不要出现评测用例里的 DOI、标题或专有结论）。这样的改动会在 held-out 上失败并被否决。
4. routing.yaml 只能调已有键的取值，不能增删键。
5. `rationale` 写清：观察到的失败模式、改了什么、为什么这样改能修好它。"""


def _sh(*args: str) -> str:
    return subprocess.run(args, cwd=REPO_ROOT, check=True, capture_output=True, text=True).stdout


@contextmanager
def harness_at(path: Path):
    prev = os.environ.get("RA_HARNESS_DIR")
    os.environ["RA_HARNESS_DIR"] = str(path)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("RA_HARNESS_DIR", None)
        else:
            os.environ["RA_HARNESS_DIR"] = prev


def _suite_of(metric: str) -> str:
    return metric.split(".", 1)[0]


def _better(metric: str, cand: float | None, base: float | None, band: float) -> bool:
    if cand is None or base is None:
        return False
    sign = runner.TARGETS[metric][1]
    return sign * (cand - base) > max(band, MIN_DELTA)


def _worse(metric: str, cand: float | None, base: float | None, band: float) -> bool:
    if cand is None or base is None:
        return cand is None and base is not None
    sign = runner.TARGETS[metric][1]
    return sign * (base - cand) > max(band, MIN_DELTA)


# ---------------- 1. 信号 ----------------
def weakest_metric() -> str | None:
    """离起步目标差距最大的指标（用最近一次 dev 分数）。"""
    latest: dict[str, float] = {}
    for r in runner.history():
        if r["split"] == "dev" and r["value"] is not None:
            latest[r["metric"]] = r["value"]
    gaps = {}
    for m, (target, sign) in runner.TARGETS.items():
        if m in latest:
            gaps[m] = sign * (target - latest[m])
    gaps = {m: g for m, g in gaps.items() if g > 0}
    return max(gaps, key=gaps.get) if gaps else None


def collect_signals(metric: str, baseline: dict, kb=None) -> str:
    suite = _suite_of(metric)
    fails = []
    for cid, case in baseline["per_case"][0].items():
        if not runner.case_passed(suite, case):
            fails.append({"id": cid, **{k: v for k, v in case.items() if k != "zh" or suite == "translation"}})
    parts = [f"目标指标：{metric}，dev 当前中位数 {baseline['metrics'].get(metric)}（噪声带 {baseline['noise'].get(metric)}），"
             f"起步目标 {runner.TARGETS[metric][0]}。",
             "\n# dev 集失败用例（最多 15 条）\n", json.dumps(fails[:15], ensure_ascii=False, indent=1)]
    if kb is not None:
        stage = {"summary": "card", "translation": "translate"}.get(suite)
        if stage:
            fl = kb.failures(limit=10, stage=stage)
            parts += ["\n# 失败库（校验器拒掉的输出，最多 10 条）\n",
                      json.dumps([{"doi": f["doi"], "errors": f["errors"][:5]} for f in fl], ensure_ascii=False, indent=1)]
    return "\n".join(parts)


# ---------------- 2. 提议 ----------------
def propose(metric: str | None = None, *, baseline: dict | None = None, kb=None) -> str:
    from modules.agent import runtime
    from modules.agent.spec import TaskSpec
    from modules.common import trace

    metric = metric or weakest_metric()
    if metric is None:
        raise RuntimeError("没有低于起步目标的指标（或还没有 dev 分数，先跑 `ra eval run --record`）")
    suite = _suite_of(metric)
    if baseline is None:
        baseline = runner.run_repeated(suite, "dev")
        runner.record(baseline, note="rsi baseline")
    levers = LEVERS[metric]
    files = "\n\n".join(f"## {p}\n\n```\n{(REPO_ROOT / p).read_text(encoding='utf-8')}\n```" for p in levers)
    user = collect_signals(metric, baseline, kb) + "\n\n# 允许修改的文件（当前全文）\n\n" + files

    def check(o):
        errs = []
        if o["target_file"] not in levers:
            errs.append(f"target_file 必须是以下之一: {levers}")
        if is_frozen(o["target_file"]) or not is_mutable(o["target_file"]):
            errs.append(f"{o['target_file']} 在冻结区")
        if o["target_file"] in levers and (REPO_ROOT / o["target_file"]).read_text(encoding="utf-8") == o["new_content"]:
            errs.append("new_content 与当前文件相同，没有改动")
        if o["target_file"].endswith(".yaml"):
            import yaml
            try:
                new = yaml.safe_load(o["new_content"])
                old = yaml.safe_load((REPO_ROOT / o["target_file"]).read_text(encoding="utf-8"))
                if _keys(new) != _keys(old):
                    errs.append("routing.yaml 只能改取值，不能增删键")
            except yaml.YAMLError as e:
                errs.append(f"YAML 解析失败: {e}")
        return errs

    with trace.run("rsi-propose"):
        out = runtime.run(TaskSpec("rsi_propose", PROPOSE_SYSTEM, user, PROPOSE_SCHEMA, check))
    pid = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    d = PROPOSALS / pid
    d.mkdir(parents=True)
    old = (REPO_ROOT / out["target_file"]).read_text(encoding="utf-8")
    diff = "".join(difflib.unified_diff(old.splitlines(True), out["new_content"].splitlines(True),
                                        f"a/{out['target_file']}", f"b/{out['target_file']}"))
    (d / "diff.patch").write_text(diff, encoding="utf-8")
    (d / "proposal.json").write_text(json.dumps({
        "id": pid, "metric": metric, "target_file": out["target_file"], "rationale": out["rationale"],
        "expected_effect": out["expected_effect"], "baseline": {k: baseline[k] for k in ("harness_version", "metrics", "noise", "n")},
        "status": "proposed", "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "new_content").write_text(out["new_content"], encoding="utf-8")
    (d / "baseline.json").write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")
    return pid


def _keys(obj, prefix=""):
    if isinstance(obj, dict):
        return {prefix + k for k in obj} | set().union(*(_keys(v, f"{prefix}{k}.") for k, v in obj.items()))
    return set()


# ---------------- 3/4. 闸门 ----------------
def _load(pid: str) -> tuple[Path, dict]:
    d = PROPOSALS / pid
    return d, json.loads((d / "proposal.json").read_text(encoding="utf-8"))


def _workspace(d: Path, prop: dict) -> Path:
    ws = d / "workspace" / "harness"
    if ws.exists():
        shutil.rmtree(ws)
    shutil.copytree(HARNESS, ws)
    rel = Path(prop["target_file"]).relative_to("harness")
    (ws / rel).write_text((d / "new_content").read_text(encoding="utf-8"), encoding="utf-8")
    # 冻结检查：候选 harness 与当前 harness 只能差这一个文件，且 schemas 完全一致
    changed = [str(p.relative_to(ws)) for p in ws.rglob("*") if p.is_file()
               and (not (HARNESS / p.relative_to(ws)).exists()
                    or (HARNESS / p.relative_to(ws)).read_bytes() != p.read_bytes())]
    if changed != [str(rel)]:
        raise RuntimeError(f"候选改动涉及多个文件: {changed}")
    if not is_mutable(prop["target_file"]):
        raise RuntimeError(f"{prop['target_file']} 不可自改")
    return ws


def evaluate(pid: str) -> dict:
    d, prop = _load(pid)
    metric, suite = prop["metric"], _suite_of(prop["metric"])
    ws = _workspace(d, prop)
    baseline = json.loads((d / "baseline.json").read_text(encoding="utf-8"))
    from modules.common.config import harness_version, same_harness

    if not same_harness(harness_version(), baseline["harness_version"]):
        raise RuntimeError(f"提议之后 harness 已变（{baseline['harness_version']} → {harness_version()}），基线失效，请重新提议")
    with harness_at(ws):
        cand = runner.run_repeated(suite, "dev")
    reasons, passed = [], True

    # 显著性：目标指标提升超过噪声带
    band = max(baseline["noise"].get(metric) or 0, cand["noise"].get(metric) or 0)
    if not _better(metric, cand["metrics"].get(metric), baseline["metrics"].get(metric), band):
        passed = False
        reasons.append(f"{metric}: {baseline['metrics'].get(metric)} → {cand['metrics'].get(metric)}，未超过噪声带 {band}")
    # 同套件其他指标不得退化
    for m in cand["metrics"]:
        if m == metric:
            continue
        b2 = max(baseline["noise"].get(m) or 0, cand["noise"].get(m) or 0)
        if _worse(m, cand["metrics"][m], baseline["metrics"].get(m), b2):
            passed = False
            reasons.append(f"{m} 退化: {baseline['metrics'].get(m)} → {cand['metrics'][m]}")
    # 回归：基线里全部通过的回归用例，候选里多数次失败即否决
    for s, cid in runner.regression_ids("dev"):
        if s != suite:
            continue
        base_ok = all(runner.case_passed(suite, pc.get(cid, {"error": 1})) for pc in baseline["per_case"])
        cand_ok = sum(runner.case_passed(suite, pc.get(cid, {"error": 1})) for pc in cand["per_case"]) * 2 > len(cand["per_case"])
        if base_ok and not cand_ok:
            passed = False
            reasons.append(f"回归用例变红: {suite}/{cid}")

    result = {"dev_candidate": {k: cand[k] for k in ("harness_version", "metrics", "noise", "values", "n")},
              "dev_passed": passed, "reasons": reasons}
    # held-out：只在 dev 通过后跑一次，候选不得比当前差
    if passed:
        base_h = runner.run_suite(suite, "holdout", allow_holdout=True)
        with harness_at(ws):
            cand_h = runner.run_suite(suite, "holdout", allow_holdout=True)
        h_band = band
        for m in cand_h.metrics:
            if _worse(m, cand_h.metrics[m], base_h.metrics.get(m), h_band if m == metric else 0):
                passed = False
                reasons.append(f"held-out {m} 退化: {base_h.metrics.get(m)} → {cand_h.metrics[m]}")
        result["holdout"] = {"baseline": base_h.metrics, "candidate": cand_h.metrics, "n": cand_h.n}
    result["passed"] = passed
    prop["status"] = "passed" if passed else "rejected"
    prop["evaluation"] = result
    (d / "proposal.json").write_text(json.dumps(prop, ensure_ascii=False, indent=2), encoding="utf-8")
    runner.record(cand, note=f"rsi candidate {pid}")
    return result


# ---------------- 5. 合并 ----------------
def merge(pid: str, *, commit: bool = True) -> str:
    d, prop = _load(pid)
    if prop.get("status") != "passed":
        raise RuntimeError(f"{pid} 状态为 {prop.get('status')}，只有通过闸门的提议能合并")
    target = REPO_ROOT / prop["target_file"]
    baseline_hv = prop["baseline"]["harness_version"]
    target.write_text((d / "new_content").read_text(encoding="utf-8"), encoding="utf-8")
    ev = prop["evaluation"]
    m = prop["metric"]
    entry = (
        f"\n## {time.strftime('%Y-%m-%d %H:%M')} · {pid}\n\n"
        f"- 改动：`{prop['target_file']}`\n"
        f"- 目标指标：{m}  {prop['baseline']['metrics'].get(m)} → {ev['dev_candidate']['metrics'].get(m)}"
        f"（dev，{ev['dev_candidate']['n']} 条 × {len(ev['dev_candidate']['values'].get(m, []))} 次中位数）\n"
        f"- 其他指标：" + ", ".join(f"{k} {prop['baseline']['metrics'].get(k)} → {v}" for k, v in ev["dev_candidate"]["metrics"].items() if k != m) + "\n"
        f"- held-out：{json.dumps(ev.get('holdout', {}).get('candidate'), ensure_ascii=False)}（基线 {json.dumps(ev.get('holdout', {}).get('baseline'), ensure_ascii=False)}，{ev.get('holdout', {}).get('n')} 条）\n"
        f"- harness_version：{baseline_hv} → {ev['dev_candidate']['harness_version']}\n"
        f"- 理由：{prop['rationale']}\n"
    )
    if not CHANGELOG.exists():
        CHANGELOG.write_text("# RSI changelog\n\n每次合并：改了什么、前后分数、跑了多少样本。\n", encoding="utf-8")
    with CHANGELOG.open("a", encoding="utf-8") as f:
        f.write(entry)
    prop["status"] = "merged"
    (d / "proposal.json").write_text(json.dumps(prop, ensure_ascii=False, indent=2), encoding="utf-8")
    if commit:
        _sh("git", "add", prop["target_file"], str(CHANGELOG.relative_to(REPO_ROOT)))
        _sh("git", "commit", "-m", f"rsi: {prop['target_file']} ({m} {prop['baseline']['metrics'].get(m)} → "
            f"{ev['dev_candidate']['metrics'].get(m)})\n\n{prop['rationale']}\n\nproposal: {pid}")
    return entry


def round_(metric: str | None = None, *, n: int = 1, kb=None) -> list[dict]:
    """一个 RSI 回合：提议并评估最多 n 个候选（不自动合并，人在环上）。"""
    n = min(n, BUDGET["max_rsi_proposals_per_round"])
    out = []
    for _ in range(n):
        pid = propose(metric, kb=kb)
        out.append({"id": pid, **evaluate(pid)})
        if out[-1]["passed"]:
            break
    return out
