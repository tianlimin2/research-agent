"""文献管理：存储、笔记保护、指标优先级、Obsidian 视图、查重、校验、CLI 契约。

全部离线：元数据解析与 HTTP 都被 monkeypatch 掉。
"""
from __future__ import annotations

import json

import pytest
import yaml

from modules.lit import (bib, check, config, dedupe, explain, fulltext, ids, library, meta,
                         metrics, notes, obsidian, pdfs)
from modules.lit.cli import main as lit_main
from modules.lit.store import METRIC_FIELDS, DuplicateDOI, LitStore, norm_issn, norm_name


@pytest.fixture
def store():
    return LitStore()


def item(**kw) -> dict:
    base = {
        "citekey": "dee2020lysozyme", "doi": "10.3389/fmolb.2020.00206", "pmid": "32923456",
        "arxiv": None, "openalex": "W3049593410",
        "title": "Cross-Species and Cross-Polymorph Seeding of Lysozyme Amyloid",
        "title_zh": "溶菌酶淀粉样的跨物种与跨多晶型种子化", "year": 2020,
        "journal": "Frontiers in Molecular Biosciences", "issn_l": "2296-889X",
        "item_type": "journal-article", "category": "淀粉样结构与多态性",
        "authors": ["Lida Rahimi Araghi", "Derek R. Dee"], "tags": ["lysozyme"], "collections": [],
        "rating": None, "read": False, "pdf": None, "note": None,
        "meta": {"author_parts": [{"given": "Lida Rahimi", "family": "Araghi"},
                                  {"given": "Derek R.", "family": "Dee"}], "volume": "7"},
    }
    return base | kw


# ---------------- 存储 ----------------
def test_put_get_roundtrip(store):
    store.put_item(item())
    got = store.get_item("dee2020lysozyme")
    assert got["title_zh"] == "溶菌酶淀粉样的跨物种与跨多晶型种子化"
    assert got["authors"] == ["Lida Rahimi Araghi", "Derek R. Dee"]
    assert got["read"] is False, "新条目必须默认未读"
    # 三种 key 都能取到同一条
    assert store.get_item("10.3389/fmolb.2020.00206")["citekey"] == "dee2020lysozyme"
    assert store.get_item("溶菌酶淀粉样的跨物种与跨多晶型种子化")["citekey"] == "dee2020lysozyme"


def test_added_at_survives_update(store):
    first = store.put_item(item())
    again = store.put_item(item(title_zh="改了标题"))
    assert again["added_at"] == first["added_at"]
    assert again["updated_at"] >= first["updated_at"]


def test_duplicate_doi_rejected_by_unique_index(store):
    store.put_item(item())
    with pytest.raises(DuplicateDOI, match="已属于 dee2020lysozyme"):
        store.put_item(item(citekey="other2020dup"))
    assert store.get_item("dee2020lysozyme") is not None, "原有条目不能被静默替换掉"


def test_norm_helpers():
    assert norm_issn("2296889X") == "2296-889X"
    assert norm_issn("bad") is None
    assert norm_name("The Journal of Molecular Biology") == norm_name("Journal Molecular Biology")
    # 中文刊名不能被归一化成空串，否则 journal_key 恒为空、指标永远 JOIN 不上
    assert norm_name("生物化学与生物物理进展") == "生物化学与生物物理进展"
    assert norm_name("《化学学报》(Acta Chimica Sinica)") == "化学学报 acta chimica sinica"
    assert norm_name("!!!") == ""


def test_chinese_fulltext_search_is_substring(store):
    store.put_item(item())
    store.index_item("dee2020lysozyme", title="Cross-Polymorph Seeding",
                     body_zh="pH 6.3 多晶型占优势，能忠实复制自身形态", body_en="dominant polymorph")
    assert [k for k, _ in store.fts_match("多晶型")] == ["dee2020lysozyme"]
    assert [k for k, _ in store.fts_match("忠实复制")] == ["dee2020lysozyme"]
    assert [k for k, _ in store.fts_match("polymorph")] == ["dee2020lysozyme"]
    assert store.fts_match("无此内容") == []


def test_short_query_falls_back_to_like(store):
    store.put_item(item())
    store.index_item("dee2020lysozyme", body_zh="种子传播机制")
    assert [k for k, _ in store.fts_match("种子")] == ["dee2020lysozyme"]


# ---------------- 笔记的字节级保护 ----------------
def test_human_notes_carried_through_rewrites():
    p = notes.write_note(item(), body="## 一、文章概况\n\n正文")
    p.write_text(p.read_text(encoding="utf-8") + "\n手写的思考，一个字都不能丢。\n", encoding="utf-8")
    before = notes.human_notes(p)
    assert "手写的思考" in before
    notes.write_note(item(read=True, rating=5), body=None, path=p)      # 改状态
    notes.write_note(item(read=True), body="## 一、文章概况\n\n新正文", path=p)   # 换正文
    assert notes.human_notes(p) == before


def test_human_notes_overwrite_is_refused():
    p = notes.write_note(item(), body="正文")
    p.write_text(p.read_text(encoding="utf-8") + "\n原有笔记\n", encoding="utf-8")
    with pytest.raises(notes.NotesModified):
        notes.write_note(item(), body="正文", human="换成别的内容", path=p)
    assert "原有笔记" in notes.human_notes(p)


def test_human_notes_append_only_merge_allowed():
    p = notes.write_note(item(), body="正文")
    p.write_text(p.read_text(encoding="utf-8") + "\n原有笔记\n", encoding="utf-8")
    old = notes.human_notes(p)
    notes.write_note(item(), body="正文", human=old + "\n追加的内容\n", path=p, merge_human=True)
    assert "原有笔记" in notes.human_notes(p) and "追加的内容" in notes.human_notes(p)
    with pytest.raises(notes.NotesModified):   # 非纯追加仍然拒绝
        notes.write_note(item(), body="正文", human="完全不同", path=p, merge_human=True)


def test_frontmatter_roundtrip_and_pdf_wikilink():
    it = item(pdf="docs/literature/papers/x/Some Paper.pdf", read=True)
    p = notes.write_note(it, body="正文")
    fm = notes.read_note(p)["frontmatter"]
    assert fm["read"] is True
    assert fm["pdf"] == "[[Some Paper.pdf]]"
    assert fm["citekey"] == "dee2020lysozyme"
    assert notes.PDF_LINE + "[[Some Paper.pdf]]" in p.read_text(encoding="utf-8")


def test_unsafe_filename_chars_are_stripped():
    assert "/" not in notes.safe_filename("a/b:c*d?.md")
    assert notes.safe_filename("  ..x  ") == "x.md"


# ---------------- 期刊指标 ----------------
def test_non_journal_detection():
    assert metrics.is_non_journal(item(item_type="preprint"))
    assert metrics.is_non_journal(item(journal="bioRxiv"))
    assert metrics.is_non_journal(item(doi="10.1101/2024.03.01.582781"))   # bioRxiv 日期式 DOI
    assert metrics.is_non_journal(item(doi="10.48550/arxiv.2301.00001"))
    assert metrics.is_non_journal(item(item_type="book-chapter"))
    # Cold Spring Harbor 的正刊同前缀，不能误判
    assert not metrics.is_non_journal(item(doi="10.1101/gr.123456.789", journal="Genome Research"))
    assert not metrics.is_non_journal(item())


#: EasyScholar 对 "ACS Omega" 的真实返回（2026-12 实测），用作字段名回归基准
ACS_OMEGA_RAW = {"officialRank": {"all": {
    "esi": "化学", "hhu": "C类", "jci": "0.68", "sci": "Q2", "sciBase": "化学3区",
    "sciUp": "化学3区", "sciUpSmall": "化学：综合3区。", "sciif": "5.2", "sciif5": "5.1",
    "scu": "化学D", "swjtu": "A", "xju": "三区", "xr": "化学2区",
    "xrSmall": "化学：综合2区", "xrTop": "化学TOP"}},
    "customRank": {"rankInfo": [], "rank": []}}


def test_easyscholar_mapping_against_real_payload():
    """字段名以实测返回为准：新锐分区的键是 `xr`，不是 sciXinRui 之类。"""
    m = metrics.from_easyscholar(ACS_OMEGA_RAW)
    assert m["jcr_if"] == 5.2 and m["jcr_if5"] == 5.1 and m["jcr_q"] == "Q2"
    assert m["jci"] == 0.68
    # 分区保留完整串（学科前缀有信息），分区号单独解析
    assert m["cas_tier"] == "化学3区" and m["cas_rank"] == 3
    assert m["cas_small"] == "化学：综合3区", "结尾的句号要去掉"
    assert m["cas_edition"] == "升级版", "sciUp 在就是升级版"
    assert m["cas_top"] is False, "拿到了中科院分区但没有 sciUpTop，就是确实不是 Top"
    assert m["soaring_tier"] == "化学2区" and m["soaring_rank"] == 2 and m["soaring_top"] is True
    assert m["warning"] is None
    # 高校分级与 ESI 不是分区指标，原样收进 other_ranks，不丢
    assert m["other_ranks"] == {"esi": "化学", "hhu": "C类", "scu": "化学D",
                                "swjtu": "A", "xju": "三区"}
    assert m["source"] == "easyscholar"


def test_easyscholar_select_overrides_all():
    m = metrics.from_easyscholar({"officialRank": {
        "select": {"sci": "Q1", "sciif": "12.5", "sciUp": "综合性期刊1区", "sciUpTop": "综合性期刊TOP"},
        "all": {"sci": "Q2", "sciif": "9.0", "sciwarn": "否"},
    }, "customRank": {"rank": ["ignore-me"]}})
    assert m["jcr_q"] == "Q1" and m["jcr_if"] == 12.5
    assert m["cas_tier"] == "综合性期刊1区" and m["cas_rank"] == 1 and m["cas_top"] is True
    assert m["warning"] == "否"
    assert m["detail"]["customRank"], "customRank 要原样留在 detail 里，不当官方等级"


def test_rank_parsing_handles_prefixes_and_chinese_numerals():
    assert metrics.rank_of("综合性期刊1区") == 1
    assert metrics.rank_of("化学3区") == 3
    assert metrics.rank_of("一区") == 1
    assert metrics.rank_of("四区") == 4
    assert metrics.rank_of("Q1") is None
    assert metrics.rank_of(None) is None


def test_pnas_style_payload_without_jcr_fields():
    """实测 PNAS 只返回高校分级，没有 sciif/sci：这时不能凭空造出 IF 或分区。"""
    m = metrics.from_easyscholar({"officialRank": {"all": {
        "swjtu": "A++", "ruc": "A", "nju": "学科群一流期刊", "xju": "一区",
        "cug": "综合性期刊T1", "sciBase": "综合性期刊1区", "scu": "综合性期刊A-", "esi": "多学科"}}})
    assert m["jcr_if"] is None and m["jcr_q"] is None and m["jci"] is None
    assert m["cas_tier"] == "综合性期刊1区" and m["cas_rank"] == 1
    assert m["cas_edition"] == "基础版", "只有 sciBase 时要标明是基础版，不能混作升级版"
    assert m["soaring_tier"] is None and m["soaring_top"] is None
    assert m["other_ranks"]["nju"] == "学科群一流期刊"


def test_easyscholar_field_aliases_overridable(monkeypatch, tmp_path):
    cfg = tmp_path / "lit.json"
    cfg.write_text(json.dumps({"easyscholar_fields": {"jcr_if": ["myIF"]}}), encoding="utf-8")
    monkeypatch.setenv("RA_LIT_CONFIG", str(cfg))
    m = metrics.from_easyscholar({"officialRank": {"all": {"myIF": "7.7"}}})
    assert m["jcr_if"] == 7.7


def test_jcr_csv_overrides_and_takes_best_quartile(store, tmp_path):
    csv = tmp_path / "jcr.csv"
    csv.write_text(
        "Journal name,ISSN,eISSN,2026 JIF,JIF Quartile,Category\n"
        "FRONTIERS IN MOLECULAR BIOSCIENCES,2296-889X,2296-889X,5.0,Q2,BIOCHEMISTRY\n"
        "FRONTIERS IN MOLECULAR BIOSCIENCES,2296-889X,2296-889X,5.0,Q1,BIOPHYSICS\n",
        encoding="utf-8")
    rows = metrics.read_jcr_csv(csv)
    assert len(rows) == 2
    store.import_jcr(rows, "2026")
    hit = store.jcr_lookup(issn="2296-889X")
    assert hit["jcr_q"] == "Q1", "多学科要取最高分区"
    assert hit["jcr_if"] == 5.0 and hit["jcr_edition"] == "2026"
    assert len(hit["categories"]) == 2, "完整学科明细要保留"


def test_jcr_csv_missing_title_column_errors(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="找不到刊名列"):
        metrics.read_jcr_csv(bad)


def test_metrics_blank_for_preprint(store, monkeypatch):
    monkeypatch.setattr(metrics, "from_openalex", lambda *a, **k: None)
    m = metrics.fetch(item(item_type="preprint", journal="arXiv", issn_l=None), store)
    assert all(v is None for v in m.values())


def test_with_metrics_merges_cache(store):
    store.put_journal({"issn_l": "2296-889X", "name": "Frontiers in Molecular Biosciences",
                       "jcr_if": 5.0, "jcr_q": "Q1", "cas_tier": "2区", "cas_top": False,
                       "source": "easyscholar"})
    got = store.with_metrics(store.put_item(item()))
    assert got["jcr_if"] == 5.0 and got["jcr_q"] == "Q1" and got["metrics_source"] == "easyscholar"


# ---------------- Obsidian ----------------
def test_base_has_all_views_and_valid_yaml(store):
    store.put_item(item())
    store.put_item(item(citekey="x2021y", doi="10.1/x", pmid=None, category="新分类"))
    out = obsidian.sync(store)
    data = yaml.safe_load(config.base_file().read_text(encoding="utf-8"))
    names = [v["name"] for v in data["views"]]
    assert names[:3] == ["全部文献", "🔴 Unread", "🟢 Read"]
    assert "JCR Q1" in names and "中科院1区与Top" in names
    assert "新分类" in names, "新增分类要自动出现对应视图"
    assert out["views"] == len(names)
    for v in data["views"]:
        assert v["type"] == "table"
        assert v["order"][1:3] == ["note.read", "formula.Status"], "第 2、3 列是切换已读与 Status"
    assert data["formulas"]["Status"] == 'if(read, "🟢 READ", "🔴 UNREAD")'


def test_base_is_deterministic(store):
    store.put_item(item())
    obsidian.sync(store)
    first = config.base_file().read_text(encoding="utf-8")
    obsidian.sync(store)
    assert config.base_file().read_text(encoding="utf-8") == first


def test_types_json_merges_user_entries(store):
    p = config.vault_dir() / "types.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"types": {"my_own_prop": "date"}}), encoding="utf-8")
    obsidian.write_types()
    types = json.loads(p.read_text(encoding="utf-8"))["types"]
    assert types["my_own_prop"] == "date", "不能覆盖用户已有的属性类型"
    assert types["read"] == "checkbox" and types["year"] == "number"


# ---------------- BibTeX ----------------
def test_bibtex_uses_structured_author_parts():
    out = bib.to_bibtex(item())
    assert "author = {Araghi, Lida Rahimi and Dee, Derek R.}" in out
    assert out.startswith("@article{dee2020lysozyme,")
    assert "doi = {10.3389/fmolb.2020.00206}" in out


def test_bibtex_escapes_and_types():
    out = bib.to_bibtex(item(title="A & B 50% of _x_", item_type="book-chapter",
                             journal="Some Book", meta={}))
    assert r"\&" in out and r"\%" in out and r"\_" in out
    assert out.startswith("@incollection{") and "booktitle = {Some Book}" in out


def test_export_bib_is_sorted_and_stable(store):
    store.put_item(item(citekey="zz2020last", doi="10.1/z", pmid=None))
    store.put_item(item())
    p, n = bib.export(store)
    text = p.read_text(encoding="utf-8")
    assert n == 2 and text.index("dee2020lysozyme") < text.index("zz2020last")
    before = text
    bib.export(store)
    assert p.read_text(encoding="utf-8") == before


def test_markdown_citation_shows_metrics():
    md = bib.to_markdown(item() | {"jcr_if": 12.5, "jcr_q": "Q1", "cas_tier": "1区", "cas_top": True})
    assert "IF 12.5" in md and "Q1" in md and "中科院1区Top" in md


def test_csl_json_shape():
    csl = bib.to_csl(item())
    assert csl["type"] == "article-journal"
    assert csl["author"][0] == {"family": "Araghi", "given": "Lida Rahimi"}
    assert csl["issued"] == {"date-parts": [[2020]]}


def test_bibtex_parser_handles_nested_braces():
    entries = __import__("modules.lit.meta", fromlist=["parse_bibtex"]).parse_bibtex(
        "@article{key1,\n title = {A {Nested} Title},\n year = {2020},\n"
        ' author = "Doe, Jane"\n}\n@misc{key2, title={Second}}')
    assert [e["key"] for e in entries] == ["key1", "key2"]
    assert entries[0]["fields"]["title"] == "A Nested Title"
    assert entries[0]["fields"]["author"] == "Doe, Jane"


# ---------------- 查重与无损合并 ----------------
def test_dedupe_merges_losslessly(store):
    a = store.put_item(item(citekey="a2020x", doi=None, pmid="32923456", tags=["t1"], rating=3))
    notes.write_note(a, body="正文 A")
    pa = notes.note_path(a["title_zh"])
    pa.write_text(pa.read_text(encoding="utf-8") + "\nA 的手写笔记\n", encoding="utf-8")
    store.put_item(store.get_item("a2020x", with_metrics=False) | {"note": pdfs.rel(pa)})

    b = store.put_item(item(citekey="b2020x", doi="10.3389/fmolb.2020.00206", pmid="32923456",
                            title_zh="同一篇的另一条", tags=["t2"], rating=5, read=True))
    notes.write_note(b, body="正文 B")
    pb = notes.note_path("同一篇的另一条")
    pb.write_text(pb.read_text(encoding="utf-8") + "\nB 的手写笔记\n", encoding="utf-8")
    store.put_item(store.get_item("b2020x", with_metrics=False) | {"note": pdfs.rel(pb)})

    assert len(dedupe.preview(store)) == 1
    r = dedupe.apply(store)
    assert r["merged"][0]["keep"] == "a2020x", "保留先入库的 citekey"
    assert r["removed"] == ["b2020x"]
    kept = store.get_item("a2020x")
    assert set(kept["tags"]) == {"t1", "t2"} and kept["rating"] == 5 and kept["read"] is True
    assert kept["doi"] == "10.3389/fmolb.2020.00206", "缺的字段要被补上"
    human = notes.human_notes(pdfs.abs_(kept["note"]))
    assert "A 的手写笔记" in human and "B 的手写笔记" in human, "两边的手写笔记都不能丢"
    assert store.get_item("b2020x") is None


def test_dedupe_leaves_distinct_items_alone(store):
    store.put_item(item())
    store.put_item(item(citekey="other2021z", doi="10.1/other", pmid="999",
                        title="A Completely Different Paper", title_zh="另一篇"))
    assert dedupe.preview(store) == []


# ---------------- check ----------------
def test_preprint_metrics_blanked_by_storage_invariant(store):
    """防伪规则是存储层不变量：non_journal 的行根本不参与指标 JOIN。"""
    store.put_journal({"issn_l": "2296-889X", "name": "arXiv", "jcr_if": 9.9, "jcr_q": "Q1",
                       "source": "bogus"})
    pp = store.put_item(item(citekey="pp2024x", doi="10.48550/arxiv.2401.00001", pmid=None,
                             item_type="preprint", journal="arXiv", issn_l="2296-889X"))
    assert pp["non_journal"] is True
    assert pp["jcr_if"] is None and pp["jcr_q"] is None, "预印本不许带官方指标，哪怕缓存里有同 ISSN 的记录"
    # 过滤器也必须看不到它
    assert store.query(jcr_q="Q1") == []
    res = check.run(store)
    assert any(f["code"] == "lit.missing_note" for f in res["findings"])


def test_check_absorbs_note_written_outside_the_cli(store):
    """notes/ 是真相源：手工放进去的笔记会被自愈同步吃进库，而不是报成孤儿。"""
    notes.write_note(item(citekey="ghost2020x"), body="正文")
    assert store.get_item("ghost2020x") is None
    res = check.run(store)
    assert res["ok"]
    assert store.get_item("ghost2020x") is not None
    assert res["stats"]["synced_from_notes"] == 1


def test_check_blocks_on_note_without_citekey(store):
    config.notes_dir().mkdir(parents=True, exist_ok=True)
    (config.notes_dir() / "手工建的.md").write_text("---\ntitle: x\n---\n\n正文\n", encoding="utf-8")
    res = check.run(store)
    assert not res["ok"]
    assert any(f["code"] == "lit.note_without_citekey" for f in res["findings"])


def test_check_blocks_on_unreadable_frontmatter(store):
    config.notes_dir().mkdir(parents=True, exist_ok=True)
    (config.notes_dir() / "坏 YAML.md").write_text("---\na: [1, 2\n---\n\n正文\n", encoding="utf-8")
    res = check.run(store)
    assert not res["ok"]
    assert any(f["code"] == "lit.note_unreadable" for f in res["findings"])


# ---------------- lit_explain ----------------
def _pdf(tmp_path, pages: list[str]):
    try:
        import pymupdf
    except ImportError:                     # pragma: no cover
        import fitz as pymupdf
    d = pymupdf.open()
    for text in pages:
        d.new_page().insert_text((60, 90), text, fontsize=10)
    p = tmp_path / "paper.pdf"
    d.save(p)
    return p


def test_explain_verifies_quote_against_page(store, tmp_path):
    pdf = _pdf(tmp_path, ["title page", "the pH 6.3 polymorph was dominant in both conditions"])
    doc = {"citekey": "dee2020lysozyme", "pdf": str(pdf),
           "claims": [{"id": "c1", "claim": "pH 6.3 多晶型占优势",
                       "evidence": [{"page": 2,
                                     "quote": "the pH 6.3 polymorph was dominant in both conditions"}]}]}
    res = explain.check_citations(doc)
    assert res["ok"] and res["stats"]["verified"] == 1


def test_explain_rejects_wrong_quote_and_page(store, tmp_path):
    pdf = _pdf(tmp_path, ["title page", "the pH 6.3 polymorph was dominant"])
    bad_quote = {"citekey": "k", "pdf": str(pdf), "claims": [
        {"id": "c1", "claim": "x", "evidence": [{"page": 2, "quote": "the pH 2 polymorph was dominant"}]}]}
    assert not explain.check_citations(bad_quote)["ok"]
    bad_page = {"citekey": "k", "pdf": str(pdf), "claims": [
        {"id": "c1", "claim": "x", "evidence": [{"page": 9, "quote": "the pH 6.3 polymorph was dominant"}]}]}
    r = explain.check_citations(bad_page)
    assert not r["ok"] and "页码超出" in r["errors"][0]
    assert explain.write(bad_quote)["written"] is None, "校验不过不许写盘"


def test_explain_normalizes_hyphenation_and_ligatures():
    assert explain.normalize("poly-\nmorph ﬁbril") == "polymorph fibril"
    assert explain.normalize("“quoted”  text") == '"quoted" text'


def test_explain_schema_rejects_short_quote(store, tmp_path):
    import jsonschema

    pdf = _pdf(tmp_path, ["page one"])
    with pytest.raises(jsonschema.ValidationError):
        explain.check_citations({"citekey": "k", "pdf": str(pdf), "claims": [
            {"id": "c1", "claim": "x", "evidence": [{"page": 1, "quote": "short"}]}]})


# ---------------- library 编排 ----------------
@pytest.fixture
def offline(monkeypatch):
    """把元数据解析与指标获取换成固定返回，library 的流程可离线测。"""
    monkeypatch.setattr(library.meta, "resolve",
                        lambda **kw: item(citekey=None, note=None) | {"doi": kw.get("doi") or "10.1/x"})
    def fake_fetch(it, st, **kw):
        st.put_journal({"issn_l": it.get("issn_l") or "2296-889X", "name": it.get("journal"),
                        "jcr_if": 5.0, "jcr_q": "Q1", "jcr_edition": "2026", "cas_tier": "2区",
                        "cas_top": False, "warning": "否", "openalex_citedness_2yr": 4.8,
                        "source": "easyscholar"})
        return {k: st.get_journal(it.get("issn_l") or "2296-889X").get(k) for k in METRIC_FIELDS}

    monkeypatch.setattr(library.metrics, "fetch", fake_fetch)


def test_add_writes_note_bib_base_and_defaults_unread(store, offline):
    r = library.add(store, doi="10.3389/fmolb.2020.00206", category="淀粉样结构与多态性",
                    title_zh="测试条目")
    it = r["item"]
    assert it["read"] is False
    assert it["jcr_if"] == 5.0 and it["jcr_q"] == "Q1"
    assert pdfs.abs_(r["note"]).exists()
    fm = notes.read_note(pdfs.abs_(r["note"]))["frontmatter"]
    assert fm["jcr_if"] == 5.0 and fm["cas_tier"] == "2区"
    assert config.base_file().exists() and config.bib_file().exists()
    assert r["refreshed"]["bib_entries"] == 1


def test_add_rejects_existing_without_refresh(store, offline):
    library.add(store, doi="10.3389/fmolb.2020.00206", title_zh="测试条目")
    with pytest.raises(library.LitError, match="已在库中"):
        library.add(store, doi="10.3389/fmolb.2020.00206")


def test_add_warns_without_category(store, offline):
    r = library.add(store, doi="10.1/nocat", title_zh="没分类")
    assert any("未分类" in w for w in r["warnings"])


def test_add_stores_pdf_under_english_title(store, offline, tmp_path):
    src = _pdf(tmp_path, ["some text"])
    r = library.add(store, doi="10.1/withpdf", category="淀粉样结构与多态性", title_zh="带 PDF",
                    pdf=str(src))
    dest = pdfs.abs_(r["item"]["pdf"])
    assert dest.exists()
    assert dest.name == "Cross-Species and Cross-Polymorph Seeding of Lysozyme Amyloid.pdf"
    assert dest.parent.name == "淀粉样结构与多态性"
    assert src.exists(), "默认是复制，源文件要还在"


def test_update_moves_pdf_on_category_change(store, offline, tmp_path):
    src = _pdf(tmp_path, ["x"])
    r = library.add(store, doi="10.1/move", category="淀粉样结构与多态性", title_zh="搬家", pdf=str(src))
    r2 = library.update(store, r["item"]["citekey"], category="预测方法与机器学习")
    dest = pdfs.abs_(r2["item"]["pdf"])
    assert dest.exists() and dest.parent.name == "预测方法与机器学习"
    assert not pdfs.abs_(r["item"]["pdf"]).exists(), "旧位置不该再有文件"


def test_update_renames_note_on_title_change(store, offline):
    r = library.add(store, doi="10.1/rename", title_zh="旧标题", category="淀粉样结构与多态性")
    old = pdfs.abs_(r["note"])
    r2 = library.update(store, r["item"]["citekey"], title_zh="新标题")
    assert not old.exists() and pdfs.abs_(r2["item"]["note"]).name == "新标题.md"


def test_note_requires_title_zh(store, offline):
    r = library.add(store, doi="10.1/notitle", category="淀粉样结构与多态性")
    store.update_item(r["item"]["citekey"], title_zh=None)
    with pytest.raises(library.LitError, match="中文标题"):
        library.write_note(store, r["item"]["citekey"], kind="translation", body="正文")


def test_note_append_keeps_previous_body(store, offline):
    r = library.add(store, doi="10.1/app", category="淀粉样结构与多态性", title_zh="追加测试")
    library.write_note(store, r["item"]["citekey"], kind="translation", body="## 二、全文翻译\n\n第一次")
    library.write_note(store, r["item"]["citekey"], kind="extend", body="## 五、追问\n\n第二次", append=True)
    body = notes.read_note(pdfs.abs_(store.get_item(r["item"]["citekey"])["note"]))["body"]
    assert "第一次" in body and "第二次" in body


def test_search_filters_combine(store, offline):
    a = library.add(store, doi="10.1/a", category="淀粉样结构与多态性", title_zh="甲")
    library.write_note(store, a["item"]["citekey"], kind="translation", body="讲的是多晶型种子传播")
    b = library.add(store, doi="10.1/b", category="预测方法与机器学习", title_zh="乙")
    library.write_note(store, b["item"]["citekey"], kind="translation", body="讲的是机器学习预测")
    library.update(store, b["item"]["citekey"], status="read")

    assert [h["title_zh"] for h in library.search(store, "多晶型")["hits"]] == ["甲"]
    assert library.search(store, category="预测方法与机器学习")["total"] == 1
    assert library.search(store, read=True)["total"] == 1
    assert library.search(store, if_min=10.0)["total"] == 0, "IF 5.0 应被 if_min=10 过滤掉"
    assert library.search(store, jcr_q="Q1")["total"] == 2
    assert library.search(store, cas_top=True)["total"] == 0


def test_reindex_rebuilds_from_markdown(store, offline):
    r = library.add(store, doi="10.1/re", category="淀粉样结构与多态性", title_zh="重建测试")
    key = r["item"]["citekey"]
    library.update(store, key, status="read", rating=4)
    store.delete_item(key)
    assert store.get_item(key) is None
    out = library.reindex(store)
    back = store.get_item(key)
    assert out["indexed"] == 1 and back["read"] is True and back["rating"] == 4
    assert out["orphans"] == []


def test_reindex_reports_orphans(store, offline):
    r = library.add(store, doi="10.1/orph", category="淀粉样结构与多态性", title_zh="孤儿")
    pdfs.abs_(r["note"]).unlink()
    assert library.reindex(store)["orphans"] == [r["item"]["citekey"]]


# ---------------- CLI 契约 ----------------
def _run(capsys, argv) -> tuple[int, dict]:
    code = lit_main(argv)
    out = capsys.readouterr()
    assert out.err == "", f"stdout 之外不该有输出，但 stderr 有：{out.err!r}"
    return code, json.loads(out.out)


def test_cli_status_envelope(capsys):
    code, d = _run(capsys, ["status"])
    assert code == 0
    for k in ("ok", "errors", "warnings", "findings", "stats"):
        assert k in d
    assert d["ok"] is True and d["stats"]["items"] == 0


def test_cli_never_echoes_secrets(capsys, monkeypatch):
    monkeypatch.setenv("RA_LIT_EASYSCHOLAR_KEY", "super-secret-key")
    code, d = _run(capsys, ["status"])
    assert code == 0
    assert d["config"]["easyscholar_key"] is True
    assert "super-secret-key" not in json.dumps(d), "密钥绝不能出现在输出里"


def test_cli_business_error_is_exit_1(capsys):
    code, d = _run(capsys, ["get", "nonexistent"])
    assert code == 1 and d["ok"] is False and d["errors"]


def test_cli_bad_input_is_exit_2(capsys):
    code, d = _run(capsys, ["metrics"])
    assert code == 2 and d["ok"] is False


def test_cli_add_and_search(capsys, offline):
    code, d = _run(capsys, ["add", "--doi", "10.1/cli", "--category", "淀粉样结构与多态性",
                            "--title-zh", "命令行测试", "--tag", "x"])
    assert code == 0 and d["stats"]["read"] is False
    key = d["item"]["citekey"]
    code, d = _run(capsys, ["update", key, "--status", "read", "--rating", "5"])
    assert code == 0 and d["stats"]["read"] is True
    code, d = _run(capsys, ["search", "--status", "read"])
    assert code == 0 and d["stats"]["total"] == 1
    code, d = _run(capsys, ["cite", key, "--format", "bibtex"])
    assert code == 0 and d["text"].startswith("@article{")


def test_cli_check_exit_code_tracks_ok(capsys, offline):
    code, d = _run(capsys, ["check"])
    assert code == 0 and d["ok"]
    config.notes_dir().mkdir(parents=True, exist_ok=True)
    (config.notes_dir() / "无 citekey.md").write_text("---\ntitle: x\n---\n", encoding="utf-8")
    code, d = _run(capsys, ["check"])
    assert code == 1 and not d["ok"]


# ---------------- 架构约束：notes/ 是真相源，库是自愈缓存 ----------------
def test_obsidian_edit_is_absorbed_before_next_query(store, offline):
    """在 Obsidian 里勾选已读（直接改 frontmatter）之后，查询必须立刻反映它。

    这是整个设计的前提：交互层是 Obsidian，不能要求用户记得跑 reindex。
    """
    r = library.add(store, doi="10.1/sync", category="淀粉样结构与多态性", title_zh="同步测试")
    key = r["item"]["citekey"]
    p = pdfs.abs_(r["note"])
    assert library.search(store, read=True)["total"] == 0

    p.write_text(p.read_text(encoding="utf-8").replace("read: false", "read: true", 1), encoding="utf-8")
    out = library.search(store, read=True)
    assert out["total"] == 1 and out["hits"][0]["citekey"] == key
    assert out["synced"]["synced_from_notes"] == [key]
    assert store.get_item(key)["read"] is True


def test_sync_absorbs_category_and_tag_edits(store, offline):
    r = library.add(store, doi="10.1/sync2", category="淀粉样结构与多态性", title_zh="改分类")
    p = pdfs.abs_(r["note"])
    p.write_text(p.read_text(encoding="utf-8")
                 .replace("category: 淀粉样结构与多态性", "category: 预测方法与机器学习")
                 .replace("tags: []", "tags:\n- 手加的"), encoding="utf-8")
    it = library.get(store, r["item"]["citekey"])["item"]
    assert it["category"] == "预测方法与机器学习" and it["tags"] == ["手加的"]


def test_sync_never_writes_back_to_markdown(store, offline):
    """库只读 notes/，不能反向覆盖用户的改动。"""
    r = library.add(store, doi="10.1/noclobber", category="淀粉样结构与多态性", title_zh="别覆盖我")
    p = pdfs.abs_(r["note"])
    p.write_text(p.read_text(encoding="utf-8").replace("rating: null", "rating: 3"), encoding="utf-8")
    before = p.read_text(encoding="utf-8")
    store.sync_notes()
    store.sync_notes()
    assert p.read_text(encoding="utf-8") == before
    assert store.get_item(r["item"]["citekey"])["rating"] == 3


def test_sync_is_incremental(store, offline, monkeypatch):
    """没改过的笔记不该被重复解析——否则每次查询都是一次全库 YAML 解析。"""
    for i in range(5):
        library.add(store, doi=f"10.1/inc{i}", category="淀粉样结构与多态性", title_zh=f"增量{i}")
    assert store.sync_notes()["changed"] == []

    calls = []
    real = notes.read_note
    monkeypatch.setattr(notes, "read_note", lambda p: (calls.append(p), real(p))[1])
    store.sync_notes()
    assert calls == [], "mtime 与 size 都没变时不该读文件内容"


def test_sync_reports_unparsable_note(store):
    config.notes_dir().mkdir(parents=True, exist_ok=True)
    (config.notes_dir() / "坏的.md").write_text("---\na: [1,\n---\n", encoding="utf-8")
    r = store.sync_notes()
    assert r["changed"] == [] and len(r["problems"]) == 1


def test_sync_reports_missing_note_file(store, offline):
    r = library.add(store, doi="10.1/gone", category="淀粉样结构与多态性", title_zh="笔记没了")
    pdfs.abs_(r["note"]).unlink()
    assert store.sync_notes()["missing_note"] == [r["item"]["citekey"]]


# ---------------- PDF 全文缓存 ----------------
def test_pdf_text_is_cached_across_updates(store, offline, tmp_path, monkeypatch):
    """改个阅读状态不该把几十页 PDF 重新解析一遍。"""
    src = _pdf(tmp_path, ["unique marker phrase in the pdf"])
    r = library.add(store, doi="10.1/pdfcache", category="淀粉样结构与多态性", title_zh="缓存",
                    pdf=str(src))
    key = r["item"]["citekey"]
    assert library.search(store, "unique marker phrase")["total"] == 1

    extracted = []
    real = meta.pdf_text
    monkeypatch.setattr(meta, "pdf_text", lambda p, **k: (extracted.append(p), real(p, **k))[1])
    library.update(store, key, status="read")
    library.update(store, key, rating=4)
    assert extracted == [], "PDF 没变就不该重新抽取全文"
    assert library.search(store, "unique marker phrase")["total"] == 1, "缓存命中后索引仍然有效"


def test_pdf_text_cache_invalidates_on_change(store, offline, tmp_path, monkeypatch):
    src = _pdf(tmp_path, ["first version text"])
    r = library.add(store, doi="10.1/pdfchange", category="淀粉样结构与多态性", title_zh="换版",
                    pdf=str(src))
    dest = pdfs.abs_(r["item"]["pdf"])
    _pdf(tmp_path, ["second version text"]).replace(dest)
    store.index_item_from_files(r["item"]["citekey"])
    assert library.search(store, "second version")["total"] == 1
    assert library.search(store, "first version")["total"] == 0


# ---------------- 期刊指标：ISSN-L 只是消歧，不是前提 ----------------
def test_metrics_cached_by_name_when_issn_unknown(store, monkeypatch, tmp_path):
    """OpenAlex 不认识的刊，也要能留下 EasyScholar 的分区，不能连带丢掉。"""
    cfg = tmp_path / "lit.json"
    cfg.write_text(json.dumps({"easyscholar_key": "k"}), encoding="utf-8")
    monkeypatch.setenv("RA_LIT_CONFIG", str(cfg))
    monkeypatch.setattr(metrics, "from_openalex", lambda *a, **k: None)
    monkeypatch.setattr(metrics, "easyscholar_raw",
                        lambda name, key: {"officialRank": {"all": {"sci": "Q2", "sciif": "3.3",
                                                                    "sciUp": "3区"}}})
    it = item(issn_l=None, journal="某个很小众的期刊")
    m = metrics.fetch(it, store)
    assert m["jcr_q"] == "Q2" and m["jcr_if"] == 3.3 and m["cas_tier"] == "3区"
    assert m["metrics_source"] == "easyscholar"
    # 缓存按归一化刊名命中，下次不用再打接口
    assert store.journal_for(it)["jcr_q"] == "Q2"
    assert store.put_item(it)["jcr_q"] == "Q2", "query 的刊名 JOIN 也要命中"


def test_metrics_source_not_claimed_when_easyscholar_empty(store, monkeypatch, tmp_path):
    cfg = tmp_path / "lit.json"
    cfg.write_text(json.dumps({"easyscholar_key": "k"}), encoding="utf-8")
    monkeypatch.setenv("RA_LIT_CONFIG", str(cfg))
    monkeypatch.setattr(metrics, "from_openalex",
                        lambda *a, **k: {"name": "J", "issn_l": "1111-2222", "aliases": [],
                                         "openalex_citedness_2yr": 4.0, "source": "openalex",
                                         "detail": {}})
    monkeypatch.setattr(metrics, "easyscholar_raw", lambda name, key: {"officialRank": {"all": {}}})
    m = metrics.fetch(item(issn_l="1111-2222"), store)
    assert m["metrics_source"] == "openalex", "接口没给官方等级时不能声称指标来自 EasyScholar"
    assert m["jcr_if"] is None and m["openalex_citedness_2yr"] == 4.0


def test_metrics_unavailable_when_nothing_found(store, monkeypatch):
    monkeypatch.setattr(metrics, "from_openalex", lambda *a, **k: None)
    with pytest.raises(metrics.MetricsUnavailable, match="三级数据源"):
        metrics.fetch(item(issn_l=None, journal="查不到的刊"), store)


def test_journal_alias_lookup_is_indexed(store):
    store.put_journal({"issn_l": "2296-889X", "name": "Frontiers in Molecular Biosciences",
                       "aliases": ["Front. Mol. Biosci."], "jcr_if": 5.0, "source": "easyscholar"})
    # 条目里只记了缩写刊名，也要能命中
    got = store.put_item(item(issn_l=None, journal="Front. Mol. Biosci."))
    assert got["jcr_if"] == 5.0


# ---------------- 移出 ----------------
def test_remove_trashes_note_and_pdf(store, offline, tmp_path):
    src = _pdf(tmp_path, ["x"])
    r = library.add(store, doi="10.1/rm", category="淀粉样结构与多态性", title_zh="要删的", pdf=str(src))
    key = r["item"]["citekey"]
    note_p, pdf_p = pdfs.abs_(r["note"]), pdfs.abs_(r["item"]["pdf"])
    out = library.remove(store, key)
    assert store.get_item(key) is None
    assert not note_p.exists() and not pdf_p.exists()
    assert len(out["trashed"]) == 2
    assert all((config.papers_dir() / ".trash").exists() for _ in [0])
    # 关键：移出后不能被自愈同步加回来
    assert store.sync_notes()["changed"] == []
    assert store.get_item(key) is None


def test_remove_with_delete_files(store, offline):
    r = library.add(store, doi="10.1/rm2", category="淀粉样结构与多态性", title_zh="真删")
    library.remove(store, r["item"]["citekey"], trash=False)
    assert not pdfs.abs_(r["note"]).exists()
    assert not (config.papers_dir() / ".trash").exists()


def test_cli_remove_requires_confirmation(capsys, offline):
    code, d = _run(capsys, ["add", "--doi", "10.1/cli-rm", "--category", "淀粉样结构与多态性",
                            "--title-zh", "命令行删"])
    key = d["item"]["citekey"]
    code, d = _run(capsys, ["remove", key])
    assert code == 2 and "--yes" in d["errors"][0]
    code, d = _run(capsys, ["remove", key, "--yes"])
    assert code == 0 and d["stats"]["citekey"] == key


# ---------------- FTS 查询不能被内容破坏 ----------------
def test_fts_query_with_quotes_does_not_break(store):
    store.put_item(item())
    store.index_item("dee2020lysozyme", body_zh='作者称其为 "dominant polymorph" 现象')
    assert [k for k, _ in store.fts_match('"dominant polymorph"')] == ["dee2020lysozyme"]
    assert store.fts_match('nonexistent" OR title:"x') == []


# ---------------- 规模：查询要下推到 SQL ----------------
def test_search_stays_fast_at_scale(store):
    """800 条文献 / 400 个期刊，且 1/3 条目没有 ISSN-L（只能按刊名命中）。"""
    import time

    for i in range(400):
        store.put_journal({"issn_l": f"{1000 + i:04d}-000X", "name": f"Journal of Thing {i}",
                           "aliases": [f"J Thing {i}"], "jcr_if": 1.0 + i % 40,
                           "jcr_q": f"Q{1 + i % 4}", "cas_tier": f"{1 + i % 4}区",
                           "source": "easyscholar"})
    for i in range(800):
        store.put_item({"citekey": f"a{i}", "doi": f"10.9/{i}", "title": f"Paper {i}",
                        "title_zh": f"论文{i}", "year": 2000 + i % 25,
                        "journal": f"Journal of Thing {i % 400}",
                        "issn_l": f"{1000 + i % 400:04d}-000X" if i % 3 else None,
                        "item_type": "journal-article", "category": "预测方法与机器学习",
                        "authors": ["A B"], "tags": [], "collections": [], "read": i % 2})
        store.index_item(f"a{i}", title=f"Paper {i}", title_zh=f"论文{i}", body_zh="多态性 种子传播 ")

    for kw in ({}, {"query": "多态性"}, {"jcr_q": "Q1", "sort": "if"}, {"if_min": 20.0}):
        t = time.perf_counter()
        library.search(store, limit=20, **kw)
        ms = (time.perf_counter() - t) * 1000
        assert ms < 120, f"search({kw}) 用了 {ms:.0f} ms，查询没有下推到 SQL"
    # 没有 ISSN-L 的条目同样要拿到指标（靠刊名 JOIN）
    hit = store.get_item("a3")
    assert hit["issn_l"] is None and hit["jcr_if"] is not None


# ---------------- CLI 参数不能是哑的 ----------------
def test_every_cli_flag_reaches_the_library(monkeypatch, capsys):
    """防「加了命令行参数但忘了往下传」：逐个 add 参数断言它真的到了 library.add。"""
    seen = {}

    def fake_add(store, **kw):
        seen.clear()
        seen.update(kw)
        return {"item": {"citekey": "k", "read": False}, "note": "n", "warnings": [],
                "refreshed": {}}

    monkeypatch.setattr(library, "add", fake_add)
    _run(capsys, ["add", "--doi", "10.1/x", "--pmid", "99", "--arxiv", "2401.1",
                  "--category", "c", "--title-zh", "t", "--tag", "a", "--tag", "b",
                  "--collection", "col", "--rating", "3", "--move", "--refresh-meta",
                  "--fetch-pdf"])
    assert seen == {"doi": "10.1/x", "pmid": "99", "arxiv": "2401.1", "pdf": None, "bib_file": None,
                    "category": "c", "title_zh": "t", "tags": ["a", "b"], "collections": ["col"],
                    "rating": 3, "move_pdf": True, "refresh_meta": True, "fetch_pdf": True}


def test_fetch_pdf_reports_when_no_oa_pdf(store, offline, monkeypatch):
    monkeypatch.setattr(library, "fetch_oa_pdf", lambda it: (None, "没找到开放获取 PDF"))
    r = library.add(store, doi="10.1/nooa", category="淀粉样结构与多态性", title_zh="无 OA",
                    fetch_pdf=True)
    assert r["item"]["pdf"] is None
    assert any("没找到开放获取" in w for w in r["warnings"])


def test_fetch_pdf_stores_downloaded_file(store, offline, monkeypatch, tmp_path):
    src = _pdf(tmp_path, ["downloaded body text"])
    monkeypatch.setattr(library, "fetch_oa_pdf", lambda it: (str(src), "已下载"))
    r = library.add(store, doi="10.1/oa", category="淀粉样结构与多态性", title_zh="有 OA",
                    fetch_pdf=True)
    dest = pdfs.abs_(r["item"]["pdf"])
    assert dest.exists() and dest.parent.name == "淀粉样结构与多态性"
    assert not src.exists(), "下载来的临时文件应被移走而不是留下副本"


# ---------------- 老库迁移 ----------------
def test_opens_a_db_created_by_the_previous_schema(tmp_path, monkeypatch):
    """旧版 lit_* 表（lit_items 无派生列、lit_journals 以 issn_l 为主键）必须能直接打开。

    建索引要在补列之后，否则 `CREATE INDEX ... (journal_key)` 会在老库上直接报错。
    """
    import sqlite3

    db_path = tmp_path / "old.sqlite"
    db = sqlite3.connect(db_path)
    db.executescript("""
      CREATE TABLE lit_items (
        citekey TEXT PRIMARY KEY, doi TEXT, pmid TEXT, arxiv TEXT, openalex TEXT,
        title TEXT, title_zh TEXT, authors TEXT, year INTEGER,
        journal TEXT, issn_l TEXT, item_type TEXT,
        category TEXT, collections TEXT, tags TEXT, rating INTEGER,
        read INTEGER NOT NULL DEFAULT 0, pdf TEXT, note TEXT, meta TEXT,
        added_at REAL, updated_at REAL);
      CREATE TABLE lit_journals (
        issn_l TEXT PRIMARY KEY, name TEXT, aliases TEXT, jcr_if REAL, jcr_if5 REAL,
        jcr_q TEXT, jcr_edition TEXT, cas_tier TEXT, cas_top INTEGER, cas_edition TEXT,
        soaring_tier TEXT, warning TEXT, openalex_citedness_2yr REAL,
        source TEXT, detail TEXT, fetched_at REAL);
      CREATE INDEX lit_journals_name ON lit_journals(name);
      CREATE TABLE lit_jcr (
        edition TEXT NOT NULL, name_key TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
        name TEXT, issn TEXT, eissn TEXT, jcr_if REAL, jcr_q TEXT,
        PRIMARY KEY (edition, name_key, category));
      INSERT INTO lit_items (citekey, doi, title, title_zh, journal, issn_l, item_type,
                             authors, collections, tags, meta, read, added_at, updated_at)
      VALUES ('old2019x', '10.5/old', 'An Old Paper', '旧条目', 'Journal of Thing 1',
              '1234-5678', 'journal-article', '["A B"]', '[]', '[]', '{}', 1, 1.0, 1.0);
      INSERT INTO lit_items (citekey, doi, title, journal, item_type, authors, collections,
                             tags, meta, read, added_at, updated_at)
      VALUES ('pre2020y', '10.48550/arxiv.2001.00001', 'A Preprint', 'arXiv', 'preprint',
              '[]', '[]', '[]', '{}', 0, 1.0, 1.0);
      INSERT INTO lit_journals (issn_l, name, aliases, jcr_if, jcr_q, source)
      VALUES ('1234-5678', 'Journal of Thing 1', '["J Thing 1"]', 7.5, 'Q1', 'easyscholar');
    """)
    db.commit()
    db.close()

    monkeypatch.setenv("RA_KB_PATH", str(db_path))
    st = LitStore()
    old = st.get_item("old2019x")
    assert old["read"] is True
    assert old["jcr_if"] == 7.5, "迁移后派生列要回填，否则指标 JOIN 不上"
    assert old["non_journal"] is False
    pre = st.get_item("pre2020y")
    assert pre["non_journal"] is True and pre["jcr_if"] is None
    # 再开一次必须幂等
    assert LitStore().get_item("old2019x")["jcr_if"] == 7.5


# ---------------- 可读全文：出版社 PDF 会把正文渲染成图像 ----------------
class _FakeDoc:
    """最小的 ParsedDoc 替身，只需要 sentences()/paragraphs()/text 等几个成员。"""

    def __init__(self, sents, kind="jats", confidence=0.95):
        self._s = [{"id": f"s{i}", "section": sec, "text": t} for i, (sec, t) in enumerate(sents, 1)]
        self.fulltext_kind, self.parse_confidence = kind, confidence
        self.title, self.flags = "A Paper", []
        self.text = " ".join(t for _, t in sents)

    def sentences(self):
        return self._s

    def paragraphs(self):
        return [{"id": "p1", "section": s["section"], "text": s["text"]} for s in self._s]

    def has_body(self):
        return True


def _sent(sec, n, word):
    return (sec, f"In this {word} section we report that the measured value was {n} "
                 f"and the control behaved as expected under the stated conditions.")


def test_section_recall_catches_image_rendered_body():
    """字符总数会被参考文献列表补平，所以必须按章节算句子召回率。"""
    sents = [_sent("abstract", i, "abstract") for i in range(5)]
    sents += [_sent("results", i, "results") for i in range(10)]
    doc = _FakeDoc(sents)
    # PDF 文本层：摘要完好，results 一句都没有，但补了一大段参考文献把字数撑起来
    pdf = " ".join(t for sec, t in sents if sec == "abstract") + " REFERENCES " + ("Smith J. 2020. " * 400)
    assert len(pdf) > len(doc.text), "构造的 PDF 字符数要比结构化全文多，才能证伪字数比这个指标"
    r = fulltext.section_recall(doc, pdf)
    assert r["abstract"]["recall"] == 1.0
    assert r["results"]["recall"] == 0.0


def test_section_recall_ignores_short_sentences():
    doc = _FakeDoc([("results", "Too short."), ("results", "x" * 10)])
    assert fulltext.section_recall(doc, "nothing here") == {}


def test_fulltext_prefers_structured_and_warns(store, offline, monkeypatch, tmp_path):
    sents = [_sent("abstract", i, "abstract") for i in range(3)]
    sents += [_sent("results", i, "results") for i in range(10)]
    doc = _FakeDoc(sents)
    src = _pdf(tmp_path, [" ".join(t for sec, t in sents if sec == "abstract")])
    r = library.add(store, doi="10.1/ft", category="淀粉样结构与多态性", title_zh="全文测试", pdf=str(src))
    monkeypatch.setattr(fulltext, "_parsed", lambda *a, **k: doc)

    out = fulltext.get(store, r["item"]["citekey"])
    assert out["source"] == "jats"
    assert out["pdf_section_recall"]["results"]["recall"] == 0.0
    assert any("results 只有 0/10 句" in w for w in out["warnings"])
    body = pdfs.abs_(out["path"]).read_text(encoding="utf-8")
    assert "## results" in body and "解析方式: jats" in body


def test_fulltext_falls_back_to_pdf_with_warning(store, offline, monkeypatch, tmp_path):
    src = _pdf(tmp_path, ["only the pdf has this body text"])
    r = library.add(store, doi="10.1/ftpdf", category="淀粉样结构与多态性", title_zh="退回 PDF",
                    pdf=str(src))
    monkeypatch.setattr(fulltext, "_parsed", lambda *a, **k: None)
    out = fulltext.get(store, r["item"]["citekey"])
    assert out["source"] == "pdf"
    assert any("没有结构化全文" in w for w in out["warnings"])
    assert "only the pdf has this body text" in pdfs.abs_(out["path"]).read_text(encoding="utf-8")


def test_fulltext_errors_when_nothing_readable(store, offline, monkeypatch):
    r = library.add(store, doi="10.1/ftnone", category="淀粉样结构与多态性", title_zh="什么都没有")
    monkeypatch.setattr(fulltext, "_parsed", lambda *a, **k: None)
    with pytest.raises(library.LitError, match="既没有结构化全文"):
        fulltext.get(store, r["item"]["citekey"])


def test_index_prefers_structured_fulltext(store, offline, monkeypatch, tmp_path):
    """英文检索要能命中只存在于结构化全文里的 Results 段落。"""
    src = _pdf(tmp_path, ["abstract only in the pdf"])
    r = library.add(store, doi="10.1/idx", category="淀粉样结构与多态性", title_zh="索引来源",
                    pdf=str(src))
    key = r["item"]["citekey"]
    assert library.search(store, "sentence only in jats")["total"] == 0

    monkeypatch.setattr(fulltext, "cached_body",
                        lambda doi: "a long results sentence only in jats " * 20)
    store.index_item_from_files(key)
    assert library.search(store, "sentence only in jats")["total"] == 1


def test_index_falls_back_to_pdf_when_no_structured_text(store, offline, monkeypatch, tmp_path):
    src = _pdf(tmp_path, ["distinctive pdf only phrase here"])
    r = library.add(store, doi="10.1/idx2", category="淀粉样结构与多态性", title_zh="退回索引",
                    pdf=str(src))
    monkeypatch.setattr(fulltext, "cached_body", lambda doi: "")
    store.index_item_from_files(r["item"]["citekey"])
    assert library.search(store, "distinctive pdf only phrase")["total"] == 1


#: EasyScholar 对 "Nature Biotechnology" 的真实返回（2026-12 实测）。
#: 关键点：select 只有 16 个字段，all 有 20 个——xr / xrSmall / xrTop / sciUpSmall
#: 只存在于 all 里。映射必须 select 优先、all 兜底，否则新锐分区会整项丢掉。
NBT_RAW = {"officialRank": {
    "select": {"cpu": "一流期刊", "cug": "工程技术T1", "eii": "EI", "esi": "生物与生化",
               "hhu": "A+类", "jci": "8.43", "nju": "学科群一流期刊", "sci": "Q1",
               "sciBase": "生物1区", "sciUp": "生物学1区", "sciUpTop": "生物学TOP",
               "sciif": "44.5", "sciif5": "50.9", "scu": "工程技术A-",
               "swjtu": "A++", "xju": "一区"},
    "all": {"cpu": "一流期刊", "cug": "工程技术T1", "eii": "EI", "esi": "生物与生化",
            "hhu": "A+类", "jci": "8.43", "nju": "学科群一流期刊", "sci": "Q1",
            "sciBase": "生物1区", "sciUp": "生物学1区",
            "sciUpSmall": "生物工程与应用微生物1区。", "sciUpTop": "生物学TOP",
            "sciif": "44.5", "sciif5": "50.9", "scu": "工程技术A-", "swjtu": "A++",
            "xju": "一区", "xr": "生物学1区", "xrSmall": "生物工程与应用微生物1区",
            "xrTop": "生物学TOP"}},
    "customRank": {"rankInfo": [], "rank": []}}


def test_easyscholar_all_fills_fields_missing_from_select():
    """实测：select 是 all 的子集且字段数不同，只读 select 会丢掉新锐分区。"""
    sel = set(NBT_RAW["officialRank"]["select"])
    alll = set(NBT_RAW["officialRank"]["all"])
    assert alll - sel == {"sciUpSmall", "xr", "xrSmall", "xrTop"}, "样本本身要能体现这个差异"

    m = metrics.from_easyscholar(NBT_RAW)
    assert m["jcr_if"] == 44.5 and m["jcr_if5"] == 50.9 and m["jcr_q"] == "Q1" and m["jci"] == 8.43
    assert m["cas_tier"] == "生物学1区" and m["cas_rank"] == 1 and m["cas_top"] is True
    assert m["cas_edition"] == "升级版"
    # 这四项只在 all 里，必须靠兜底取到
    assert m["cas_small"] == "生物工程与应用微生物1区"
    assert m["soaring_tier"] == "生物学1区" and m["soaring_rank"] == 1
    assert m["soaring_small"] == "生物工程与应用微生物1区" and m["soaring_top"] is True
    assert m["warning"] is None, "顶刊不在预警名单上，接口不返回该键"
    assert "xr" not in m["other_ranks"], "已映射的键不该再出现在 other_ranks 里"
    assert m["other_ranks"]["eii"] == "EI" and m["other_ranks"]["cpu"] == "一流期刊"
