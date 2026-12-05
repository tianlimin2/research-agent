"""agent-as-judge（冻结区）。判分规则与执行方式写死在这里，RSI 不能改。

裁判总是一个独立的无头 agent（core/frozen.py 的 JUDGE_CONFIG），每次新上下文，
不由正在干活的 agent 给自己打分。
judge 本身会跑偏：每轮评测抽 10% 交人工复核（ra eval audit），复核结果入 eval/scores.jsonl。
"""
from __future__ import annotations

from core.frozen import JUDGE_CONFIG
from modules.agent import runtime
from modules.agent.spec import TaskSpec

SIM_SYSTEM = """你比较两段英文学术文本的语义是否一致。第二段是第一段经过“英译中再译回英文”得到的。
按下面标准给 0 到 1 的分：
- 1.0：全部事实、数值、限定语（may/suggest/demonstrate 的语气）、否定与比较关系都一致，只是措辞不同
- 0.8：有一处次要信息丢失或语气减弱
- 0.5：有一处实质事实、数值或逻辑关系错误或丢失
- 0.2 及以下：大部分内容不一致
只看语义，不看文风。"""

SUPPORT_SYSTEM = """你核查一张论文卡片里的一个字段是否被它引用的原文句子支持。
- supported：字段里的每一个事实性陈述（对象、数值、方向、因果）都能在引用句中找到依据
- partial：主要陈述有依据，但有附加内容（数值、对象、解释）在引用句中找不到
- unsupported：主要陈述在引用句中找不到依据，或与引用句矛盾
用你自己的领域知识判断“这个说法对不对”是不允许的，只判断“引用句是否支持这个说法”。"""

COVER_SYSTEM = """你比较模型生成的论文卡片字段与人工标注的 gold 字段。
判断模型字段是否覆盖了 gold 字段的核心信息（研究对象、核心发现或方法、关键数值）。
- covered：gold 的核心信息都在模型字段里（措辞可不同）
- partial：覆盖了一部分核心信息
- missed：没有覆盖，或模型字段为空而 gold 不为空
gold 为空（null）而模型字段也为空时判 covered；gold 为空而模型给出了内容时判 covered（多出的内容由别的指标管）。"""

_SIM_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["score", "reason"],
               "properties": {"score": {"type": "number"}, "reason": {"type": "string"}}}
_SUP_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdict", "reason"],
               "properties": {"verdict": {"enum": ["supported", "partial", "unsupported"]}, "reason": {"type": "string"}}}
_COV_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdict", "reason"],
               "properties": {"verdict": {"enum": ["covered", "partial", "missed"]}, "reason": {"type": "string"}}}


def judge_similarity(original: str, backtranslated: str) -> float:
    o = runtime.run(TaskSpec("judge", SIM_SYSTEM, f"原文：\n{original}\n\n回译：\n{backtranslated}", _SIM_SCHEMA), cfg=JUDGE_CONFIG)
    return max(0.0, min(1.0, o["score"]))


def judge_support(field: str, value: str, cited: list[str]) -> dict:
    user = f"字段：{field}\n字段内容：{value}\n\n引用的原文句子：\n" + "\n".join(f"- {t}" for t in cited)
    return runtime.run(TaskSpec("judge", SUPPORT_SYSTEM, user, _SUP_SCHEMA), cfg=JUDGE_CONFIG)


def judge_coverage(field: str, model_value: str | None, gold_value: str | None) -> dict:
    user = f"字段：{field}\n\ngold：{gold_value}\n\n模型：{model_value}"
    return runtime.run(TaskSpec("judge", COVER_SYSTEM, user, _COV_SCHEMA), cfg=JUDGE_CONFIG)
