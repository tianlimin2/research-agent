from core.validators import (
    check_glossary_transition,
    term_consistency,
    validate_paper_card,
    validate_span,
    validate_translation_unit,
)
from modules.common.config import harness_version
from modules.summarizer.summarize import assemble_card
from tests.helpers import good_card_output, sample_doc


def test_span_exact_match():
    text = "Hello world. Second sentence."
    ok = {"id": "s1", "doi": "d", "section": "x", "char_start": 0, "char_end": 12, "text": "Hello world."}
    assert validate_span(ok, text).ok
    bad = dict(ok, text="Hello world!")
    assert not validate_span(bad, text).ok
    oob = dict(ok, char_end=999)
    assert not validate_span(oob, text).ok


def test_all_parsed_spans_exact_match():
    doc = sample_doc()
    for s in doc.spans:
        assert doc.text[s["char_start"]:s["char_end"]] == s["text"]


def test_good_card_passes():
    doc = sample_doc()
    card = assemble_card(doc, good_card_output(doc), None)
    r = validate_paper_card(card, doc.span_index(), doc.text)
    assert r.ok, r.errors
    assert card["harness_version"] == harness_version()


def test_card_without_span_rejected():
    doc = sample_doc()
    out = good_card_output(doc)
    out["method"]["spans"] = []
    r = validate_paper_card(assemble_card(doc, out, None), doc.span_index(), doc.text)
    assert not r.ok and any("证据绑定" in e for e in r.errors)


def test_card_unknown_span_rejected():
    doc = sample_doc()
    out = good_card_output(doc)
    out["key_result"]["spans"] = ["s999"]
    assert not validate_paper_card(assemble_card(doc, out, None), doc.span_index(), doc.text).ok


def test_tampered_span_text_rejected():
    doc = sample_doc()
    out = good_card_output(doc)
    idx = doc.span_index()
    sid = out["key_result"]["spans"][0]
    idx[sid] = dict(idx[sid], text=idx[sid]["text"].replace("3.1", "2.9"))
    assert not validate_paper_card(assemble_card(doc, out, None), idx, doc.text).ok


def test_empty_field_requires_open_question():
    doc = sample_doc()
    out = good_card_output(doc)
    out["limitation"] = {"value": None, "spans": [], "open_question": None}
    assert not validate_paper_card(assemble_card(doc, out, None), doc.span_index(), doc.text).ok
    out["limitation"]["open_question"] = "未找到作者自述的局限段"
    assert validate_paper_card(assemble_card(doc, out, None), doc.span_index(), doc.text).ok


def test_glossary_agent_cannot_touch_locked():
    locked = {"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False, "version": 1}
    cand = dict(locked, zh="原丝", status="candidate", version=2)
    assert not check_glossary_transition(locked, cand, "agent").ok
    assert check_glossary_transition(locked, cand, "human").ok
    new = {"en": "seeding", "zh": "接种", "status": "locked", "do_not_translate": False, "version": 1}
    assert not check_glossary_transition(None, new, "agent").ok


def test_term_consistency():
    gl = [
        {"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False},
        {"en": "cryo-EM", "zh": None, "status": "locked", "do_not_translate": True},
        {"en": "ATP", "zh": "三磷酸腺苷", "status": "locked", "do_not_translate": False},
    ]
    en = "The protofilament was resolved by cryo-EM; ATPase activity was low."
    score, hits, misses = term_consistency(en, "通过 cryo-EM 解析了原纤丝；ATPase 活性低。", gl)
    assert score == 1.0 and set(hits) == {"protofilament", "cryo-EM"}  # ATP 不应命中 ATPase
    score, _, misses = term_consistency(en, "通过冷冻电镜解析了原丝。", gl)
    assert score == 0.0 and set(misses) == {"protofilament", "cryo-EM"}


def test_translation_unit_validation():
    gl = [{"en": "protofilament", "zh": "原纤丝", "status": "locked", "do_not_translate": False}]
    unit = {"span_id": "p1", "en": "A protofilament.", "zh": "一根原纤丝。", "glossary_hits": ["protofilament"],
            "term_consistency": 1.0, "backtranslation_sim": None}
    assert validate_translation_unit(unit, "A protofilament.", gl).ok
    assert not validate_translation_unit(dict(unit, zh="一根原丝。", term_consistency=0.0), "A protofilament.", gl).ok
