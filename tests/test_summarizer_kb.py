import pytest

from modules.agent import runtime
from modules.kb.store import KB, CardRejected
from modules.summarizer import summarize_card
from modules.summarizer.summarize import assemble_card
from tests.helpers import good_card_output, sample_doc


def test_retry_with_validator_feedback(fake_agent):
    doc = sample_doc()
    bad = good_card_output(doc)
    bad["key_result"] = {"value": "编造的结论", "spans": [], "open_question": None}
    f = fake_agent({"card": [bad, good_card_output(doc)]})
    card, extras = summarize_card(doc)
    assert len(f.calls) == 2
    # 第二次调用带上了校验器的错误信息
    assert "证据绑定" in f.calls[1]["prompt"] and "没有通过校验器" in f.calls[1]["prompt"]
    assert card["key_result"]["value"].startswith("种子诱导")
    assert extras["methods_used"] == ["cryo-em"]


def test_persistent_failure_goes_to_failure_library(fake_agent):
    doc = sample_doc()
    bad = good_card_output(doc)
    bad["method"]["spans"] = ["s999"]
    fake_agent({"card": [bad]})
    kb = KB()
    with pytest.raises(runtime.ValidationFailed):
        summarize_card(doc, kb=kb)
    assert kb.failures()[0]["stage"] == "card"


def test_low_parse_confidence_blocked(fake_agent):
    from modules.summarizer import LowParseConfidence

    doc = sample_doc()
    doc.parse_confidence = 0.2
    fake_agent({"card": [good_card_output(doc)]})
    with pytest.raises(LowParseConfidence):
        summarize_card(doc)


def test_kb_roundtrip_and_search():
    doc = sample_doc()
    kb = KB()
    kb.put_document(doc)
    card = assemble_card(doc, good_card_output(doc), "q-1")
    kb.put_card(card)
    assert kb.get_card(doc.doi)["doi"] == doc.doi
    hits = kb.search("seed fold resolution")  # FTS 只索引了中文 value，英文词不应命中
    assert isinstance(hits, list)
    assert kb.search("RELION")[0]["doi"] == doc.doi
    assert kb.stale_cards(card["harness_version"]) == []
    assert kb.stale_cards("2020.01.01-ffffff") == [doc.doi]


def test_kb_rejects_invalid_card():
    doc = sample_doc()
    kb = KB()
    kb.put_document(doc)
    out = good_card_output(doc)
    out["question"]["spans"] = ["s999"]
    with pytest.raises(CardRejected):
        kb.put_card(assemble_card(doc, out, None))
    assert kb.failures(stage="kb_put_card")
    assert kb.get_card(doc.doi) is None


def test_card_history_superseded():
    doc = sample_doc()
    kb = KB()
    kb.put_document(doc)
    kb.put_card(assemble_card(doc, good_card_output(doc), None))
    kb.put_card(assemble_card(doc, good_card_output(doc), None))
    n = kb.db.execute("SELECT COUNT(*) FROM cards WHERE doi=?", (doc.doi,)).fetchone()[0]
    assert n == 2 and len(kb.cards()) == 1


def test_glossary_permissions():
    kb = KB()
    kb.glossary_put({"en": "protofilament", "zh": "原纤丝", "status": "candidate", "do_not_translate": False}, actor="agent")
    with pytest.raises(PermissionError):
        kb.glossary_put({"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False}, actor="agent")
    kb.glossary_put({"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False}, actor="human")
    with pytest.raises(PermissionError):
        kb.glossary_put({"en": "protofilament", "zh": "原丝", "status": "candidate", "do_not_translate": False}, actor="agent")
    assert kb.glossary_get("Protofilament")["version"] == 2


def test_rework_stats():
    doc = sample_doc()
    kb = KB()
    kb.put_document(doc)
    card = assemble_card(doc, good_card_output(doc), None)
    kb.put_card(card)
    kb.record_rework(doc.doi, "method", card["method"], card["method"], "test")
    stats = kb.rework_stats()
    month = next(iter(stats.values()))
    assert month == {"cards": 1, "reworked": 1, "per_10": 10.0}
