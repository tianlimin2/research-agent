import importlib

R = importlib.import_module("modules.retriever.search")
from modules.retriever import sources as S


def _p(**kw):
    return S._paper(**kw)


def test_dedupe_by_doi_and_title(monkeypatch):
    a = [_p(doi="10.1/x", title="Seeded fibrils inherit the polymorph of the seed", sources=["europepmc"], is_oa=True, pmcid="PMC1")]
    b = [_p(doi=None, title="Seeded Fibrils Inherit the Polymorph of the Seed.", sources=["pubmed"], pmid="123"),
         _p(doi="10.1/y", title="Another paper about something else", sources=["pubmed"])]
    monkeypatch.setitem(S.SOURCES, "europepmc", lambda q, n: a)
    monkeypatch.setitem(S.SOURCES, "pubmed", lambda q, n: b)
    r = R.search("q", use_agent=False, snowball=False, sources=["europepmc", "pubmed"])
    dois = [p["doi"] for p in r.papers]
    assert dois == ["10.1/x", "10.1/y"]
    merged = r.papers[0]
    assert merged["pmid"] == "123" and merged["pmcid"] == "PMC1" and merged["sources"] == ["europepmc", "pubmed"]
    # 检索轨迹：每次命中都记录了 query、源、排名
    assert {(h.source, h.rank, h.key) for h in r.trajectory} == {("europepmc", 1, "10.1/x"), ("pubmed", 1, "10.1/x"), ("pubmed", 2, "10.1/y")}


def test_source_error_does_not_abort(monkeypatch):
    def boom(q, n):
        raise RuntimeError("down")

    monkeypatch.setitem(S.SOURCES, "europepmc", boom)
    monkeypatch.setitem(S.SOURCES, "pubmed", lambda q, n: [_p(doi="10.1/z", title="A working source result", sources=["pubmed"])])
    r = R.search("q", use_agent=False, snowball=False, sources=["europepmc", "pubmed"])
    assert [p["doi"] for p in r.papers] == ["10.1/z"] and r.errors


def test_rewrite_rejects_chinese_queries(fake_agent):
    f = fake_agent({"query_rewrite": [
        {"queries": [{"text": "淀粉样蛋白", "intent": "x"}], "key_terms": []},
        {"queries": [{"text": "amyloid polymorphism", "intent": "x"}], "key_terms": ["amyloid"]},
    ]})
    assert R.rewrite_queries("淀粉样蛋白多晶型") == ["amyloid polymorphism"]
    assert len(f.calls) == 2


def test_norm_doi():
    assert S.norm_doi("https://doi.org/10.1038/ABC") == "10.1038/abc"
