from modules.kb.store import KB
from modules.translator import translate_document
from tests.helpers import sample_doc


def _zh_for(prompt, bad=False):
    # 按输入里的段落编号逐段返回“译文”
    import re

    ids = re.findall(r"^\[(p\d+)\]", prompt, flags=re.M)
    word = "原丝" if bad else "原纤丝"
    return {"units": [{"span_id": i, "zh": f"译文 {i}，{word}，cryo-EM。"} for i in ids]}


def test_translate_enforces_locked_terms(fake_agent):
    doc = sample_doc()
    kb = KB()
    kb.glossary_put({"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False}, actor="human")
    f = fake_agent({
        "terms": [{"terms": [
            {"en": "protofilament", "zh": "原丝", "do_not_translate": False, "note": None},
            {"en": "seeding", "zh": "接种", "do_not_translate": False, "note": None},
        ]}],
        "translate": [lambda m: _zh_for(m, bad=True), lambda m: _zh_for(m)],
    })
    units = translate_document(doc, kb, sections=("abstract",), backtranslation_rate=0)
    # 第一次用了错误译法，被校验器打回后重试
    assert [c["kind"] for c in f.calls].count("translate") == 2
    assert units and all(u["term_consistency"] in (None, 1.0) for u in units)
    # 新术语以 candidate 入表并进人工队列；locked 词条没被 agent 改动
    assert kb.glossary_get("seeding")["status"] == "candidate"
    assert kb.glossary_get("protofilament")["zh"] == "原纤丝"
    assert any(q["kind"] == "glossary_candidate" for q in kb.queue())
    assert kb.translations(doc.doi)[0]["span_id"] == units[0]["span_id"]
