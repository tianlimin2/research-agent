"""agent-loop 模式：没有无头执行器，任务排进队列，由会话里的 agent 取任务、交结果。"""
import pytest

from modules import pipeline
from modules.agent import queue, runtime
from modules.agent.executors import extract_json
from modules.kb.store import KB
from tests.helpers import good_card_output, sample_doc


@pytest.fixture
def kb_with_doc(monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_document", lambda meta, refresh=False: sample_doc())
    kb = KB()
    r = pipeline.ingest(kb, {"doi": sample_doc().doi}, "种子诱导是否传递多晶型")
    assert r.status == "queued"
    return kb


def test_headless_not_available_by_default():
    assert not runtime.headless_available()
    with pytest.raises(runtime.NeedsAgent):
        from modules.summarizer import summarize_card

        summarize_card(sample_doc())


def test_task_render_contains_everything_the_agent_needs(kb_with_doc):
    t = queue.next_task(kb_with_doc)
    text = queue.render(kb_with_doc, t["id"])
    assert t["kind"] == "card"
    assert "证据绑定" in text                 # 任务说明（harness/prompts/summarize_card.md）
    assert "[s1]" in text                     # 句级编号的原文
    assert '"key_result"' in text             # 输出 schema
    assert f"ra task submit {t['id']}" in text


def test_submit_rejected_then_accepted(kb_with_doc):
    kb, doc = kb_with_doc, sample_doc()
    t = queue.next_task(kb)
    bad = good_card_output(doc)
    bad["key_result"] = {"value": "编造的结论", "spans": [], "open_question": None}
    r = queue.submit(kb, t["id"], bad)
    assert not r["ok"] and any("证据绑定" in e for e in r["errors"])
    assert kb.get_card(doc.doi) is None
    # 再取任务时会带上退回原因
    assert "上一次提交没有通过校验" in queue.render(kb, t["id"])
    r = queue.submit(kb, t["id"], good_card_output(doc) | {"relevance": 0.8})
    assert r["ok"] and r["stored"]
    card = kb.get_card(doc.doi)
    assert card["relevance"] == {"score": 0.8, "to_query": pipeline.query_id("种子诱导是否传递多晶型")}
    assert queue.next_task(kb) is None
    assert queue.submit(kb, t["id"], good_card_output(doc))["ok"] is False  # 已完成的任务不能重复提交


def test_task_fails_after_too_many_rejections(kb_with_doc):
    kb, doc = kb_with_doc, sample_doc()
    t = queue.next_task(kb)
    bad = good_card_output(doc)
    bad["method"]["spans"] = ["s999"]
    for _ in range(3):
        r = queue.submit(kb, t["id"], bad)
    assert r["failed"] and queue.get(kb, t["id"])["status"] == "failed"
    assert kb.failures(stage="card")


def test_translation_chain(kb_with_doc):
    kb, doc = kb_with_doc, sample_doc()
    kb.glossary_put({"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False}, actor="human")
    tid = queue.enqueue(kb, "terms", {"doi": doc.doi, "sections": ["abstract"]})
    r = queue.submit(kb, tid, {"terms": [{"en": "seeding", "zh": "接种", "do_not_translate": False, "note": None}]})
    assert r["ok"] and r["follow_up_tasks"]
    tr = queue.get(kb, r["follow_up_tasks"][0])
    assert tr["kind"] == "translate"
    text = queue.render(kb, tr["id"])
    assert "protofilament → 原纤丝（锁定）" in text
    ids = tr["args"]["para_ids"]
    bad = {"units": [{"span_id": i, "zh": "原丝" if "protofilament" in doc.span_index()[i]["text"] else "译文"} for i in ids]}
    assert not queue.submit(kb, tr["id"], bad)["ok"]
    good = {"units": [{"span_id": i, "zh": "原纤丝" if "protofilament" in doc.span_index()[i]["text"] else "译文"} for i in ids]}
    assert queue.submit(kb, tr["id"], good)["ok"]
    assert [u["span_id"] for u in kb.translations(doc.doi)] == ids


def test_extract_json_from_agent_text():
    assert extract_json('好的，结果如下：\n```json\n{"a": 1}\n```\n') == {"a": 1}
    assert extract_json('先说明 {"x": {"y": 2}} 结束') == {"x": {"y": 2}}
