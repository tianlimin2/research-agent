import importlib

from modules import pipeline
from modules.kb.store import KB
from modules.retriever import sources as S
from tests.helpers import good_card_output, sample_doc

R = importlib.import_module("modules.retriever.search")


def test_pipeline_end_to_end(fake_agent, monkeypatch):
    doc = sample_doc()
    monkeypatch.setitem(S.SOURCES, "europepmc", lambda q, n: [S._paper(doi=doc.doi, title=doc.title, sources=["europepmc"])])
    monkeypatch.setattr(pipeline, "fetch_document", lambda meta, refresh=False: sample_doc())
    monkeypatch.setattr(R, "routing", lambda: {"retrieval": {
        "per_source_limit": 5, "max_queries": 2, "snowball_top_k": 0, "snowball_per_paper": 0,
        "snowball_weight": 0.3, "sources": ["europepmc"]}})
    fake_agent({
        "query_rewrite": [{"queries": [{"text": "seeded amyloid polymorph", "intent": "x"}], "key_terms": []}],
        "rank_relevance": [{"scores": [{"id": 0, "score": 0.9}]}],
        "card": [good_card_output(doc) | {"relevance": 0.9}],
    })
    kb = KB()
    s = pipeline.run("种子诱导是否传递多晶型", kb=kb, process_top=5)
    assert [i["status"] for i in s["ingested"]] == ["queued"]
    assert s["pending_tasks"] == 0 and all(r["ok"] for r in s["headless_results"])
    card = kb.get_card(doc.doi)
    assert card["relevance"] == {"score": 0.9, "to_query": pipeline.query_id("种子诱导是否传递多晶型")}
    assert {e["dst"] for e in kb.neighbors(doc.doi)} >= {"cryo-em", "seeding"}
    assert "种子诱导" in pipeline.report_markdown(kb, "种子诱导是否传递多晶型", [doc.doi])
