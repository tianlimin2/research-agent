from modules.parser.document import split_sentences
from tests.helpers import sample_doc


def test_jats_structure():
    doc = sample_doc()
    assert doc.doi == "10.1234/test.2026.001"
    assert doc.year == 2026 and doc.venue == "Test Journal of Amyloids"
    assert doc.fulltext_kind == "jats" and doc.parse_confidence > 0.9
    kinds = {p["section"] for p in doc.paragraphs()}
    assert {"title", "abstract", "intro", "methods", "results", "discussion", "caption"} <= kinds
    assert doc.references == [{"doi": "10.1/abc", "title": "Cryo-EM of fibrils"}]


def test_nested_section_inherits_kind():
    doc = sample_doc()
    p = next(p for p in doc.paragraphs() if "300 kV" in p["text"])
    assert p["section"] == "methods"


def test_figure_caption_not_inlined_into_paragraph():
    doc = sample_doc()
    p = next(p for p in doc.paragraphs() if "3.1" in p["text"])
    assert "Cryo-EM maps" not in p["text"]


def test_sentence_split_abbreviations():
    t = "Fibrils form (Fig. 1a). As shown by Smith et al. 2020, seeding works. Done."
    assert [t[a:b] for a, b in split_sentences(t)] == [
        "Fibrils form (Fig. 1a).", "As shown by Smith et al. 2020, seeding works.", "Done."]


def test_sentence_split_names_and_initials():
    t = "Samples came from the lab of Dr. Merrill D. Benson at Indiana. They were frozen."
    assert [t[a:b] for a, b in split_sentences(t)] == [
        "Samples came from the lab of Dr. Merrill D. Benson at Indiana.", "They were frozen."]


def test_reporting_summary_is_not_abstract():
    from modules.parser.document import normalize_section

    assert normalize_section("Reporting summary") == "other"
    assert normalize_section("Summary") == "abstract"
    assert normalize_section("Results and Discussion") == "results"
