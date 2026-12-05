"""文献库存储层：与研究线共用同一个 kb sqlite，自带 lit_* 表。

表：
  lit_items        条目索引（真相源是 notes/*.md，这里是可丢弃可重建的缓存）
  lit_journals     期刊指标缓存。有 ISSN-L 就按它做主键，没有就按归一化刊名
  lit_journal_alias 刊名别名 → 期刊记录，让缩写刊名也能命中（带索引，不做全表扫描）
  lit_jcr          从学校导出的官方 JCR CSV 导入的原始行（最高优先级数据源）
  lit_pdf_text     PDF 抽出的英文全文，按 mtime+size 缓存，避免每次改状态都重解析
  lit_fts          中英文全文索引（trigram 分词，中文可子串匹配）

两条设计约束：
  1. **notes/*.md 是真相源**。用户在 Obsidian 里改 frontmatter（最常见的是勾选已读）
     后，数据库会在下一次读操作前由 `sync_notes()` 按 mtime+size 增量对齐，不需要人记得
     跑 reindex。数据库只写缓存，不会反过来覆盖用户在 Obsidian 里的改动。
  2. **查询一次 SQL 出结果**。指标通过索引过的 issn_l / journal_key / 别名三级 JOIN 带出，
     过滤与排序都下推到 SQL，不在 Python 里加载全库。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from modules.common.config import kb_path

from .ids import is_non_journal, norm_issn, norm_name

TABLES = """
CREATE TABLE IF NOT EXISTS lit_items (
  citekey TEXT PRIMARY KEY,
  doi TEXT, pmid TEXT, arxiv TEXT, openalex TEXT,
  title TEXT, title_zh TEXT, authors TEXT, year INTEGER,
  journal TEXT, journal_key TEXT, issn_l TEXT, item_type TEXT,
  category TEXT, collections TEXT, tags TEXT, rating INTEGER,
  read INTEGER NOT NULL DEFAULT 0,
  non_journal INTEGER NOT NULL DEFAULT 0,
  pdf TEXT, note TEXT, meta TEXT,
  note_mtime REAL, note_size INTEGER,
  added_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS lit_journals (
  id TEXT PRIMARY KEY,
  issn_l TEXT, name TEXT, journal_key TEXT, aliases TEXT,
  jcr_if REAL, jcr_if5 REAL, jcr_q TEXT, jcr_edition TEXT, jci REAL,
  cas_tier TEXT, cas_rank INTEGER, cas_small TEXT, cas_top INTEGER, cas_edition TEXT,
  soaring_tier TEXT, soaring_rank INTEGER, soaring_small TEXT, soaring_top INTEGER,
  warning TEXT, other_ranks TEXT,
  openalex_citedness_2yr REAL,
  source TEXT, detail TEXT, fetched_at REAL
);
CREATE TABLE IF NOT EXISTS lit_journal_alias (journal_key TEXT PRIMARY KEY, id TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS lit_jcr (
  edition TEXT NOT NULL, name_key TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
  name TEXT, issn TEXT, eissn TEXT, jcr_if REAL, jcr_q TEXT,
  PRIMARY KEY (edition, name_key, category)
);
CREATE TABLE IF NOT EXISTS lit_pdf_text (
  citekey TEXT PRIMARY KEY, path TEXT, mtime REAL, size INTEGER, text TEXT
);
"""

#: 索引与虚表必须在 _migrate() 补完列之后才建——老库里 lit_items 已经存在，
#: CREATE TABLE IF NOT EXISTS 是空操作，而索引引用的是新列。
INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS lit_items_doi ON lit_items(doi) WHERE doi IS NOT NULL;
CREATE INDEX IF NOT EXISTS lit_items_cat ON lit_items(category);
CREATE INDEX IF NOT EXISTS lit_items_read ON lit_items(read);
CREATE INDEX IF NOT EXISTS lit_items_jkey ON lit_items(journal_key);
CREATE INDEX IF NOT EXISTS lit_items_issn ON lit_items(issn_l);
CREATE UNIQUE INDEX IF NOT EXISTS lit_journals_issn ON lit_journals(issn_l) WHERE issn_l IS NOT NULL;
CREATE INDEX IF NOT EXISTS lit_journals_key ON lit_journals(journal_key);
CREATE INDEX IF NOT EXISTS lit_jcr_issn ON lit_jcr(issn);
CREATE INDEX IF NOT EXISTS lit_jcr_eissn ON lit_jcr(eissn);
CREATE VIRTUAL TABLE IF NOT EXISTS lit_fts USING fts5(
  citekey UNINDEXED, title, title_zh, body_zh, body_en, tokenize='trigram'
);
"""

#: 条目的规范字段。notes/*.md 的 YAML 与 lit_items 用同一套名字。
ITEM_FIELDS = ("citekey", "doi", "pmid", "arxiv", "openalex", "title", "title_zh", "authors", "year",
               "journal", "issn_l", "item_type", "category", "collections", "tags", "rating",
               "read", "pdf", "note", "meta")
#: 只在库内维护、不出现在 YAML 里的派生列
DERIVED_FIELDS = ("journal_key", "non_journal", "note_mtime", "note_size")
_JSON_FIELDS = ("authors", "collections", "tags", "meta")
#: 期刊指标字段，JOIN 自 lit_journals，不存在 lit_items 里
METRIC_FIELDS = ("jcr_if", "jcr_if5", "jcr_q", "jcr_edition", "jci",
                 "cas_tier", "cas_rank", "cas_small", "cas_top", "cas_edition",
                 "soaring_tier", "soaring_rank", "soaring_small", "soaring_top",
                 "warning", "other_ranks", "openalex_citedness_2yr", "metrics_source")
#: 分区号。接口给的是 '综合性期刊1区' 这种带学科前缀的串，过滤与视图一律用这两个数字列比较
RANK_FIELDS = ("cas_rank", "soaring_rank")

#: 把指标 JOIN 进来：ISSN-L → 归一化刊名 → 别名，三级都走索引。
#: 非期刊文献（non_journal=1）直接不参与 JOIN，指标天然为 NULL，防伪规则因此是存储层不变量。
_JOIN = """
LEFT JOIN lit_journals j ON i.non_journal = 0 AND j.id = COALESCE(
  (SELECT id FROM lit_journals WHERE issn_l IS NOT NULL AND issn_l = i.issn_l),
  (SELECT id FROM lit_journals WHERE i.journal_key <> '' AND journal_key = i.journal_key),
  (SELECT id FROM lit_journal_alias WHERE i.journal_key <> '' AND journal_key = i.journal_key)
)
"""
_METRIC_SELECT = ("j.jcr_if, j.jcr_if5, j.jcr_q, j.jcr_edition, j.jci, "
                  "j.cas_tier, j.cas_rank, j.cas_small, j.cas_top, j.cas_edition, "
                  "j.soaring_tier, j.soaring_rank, j.soaring_small, j.soaring_top, "
                  "j.warning, j.other_ranks, j.openalex_citedness_2yr, "
                  "j.source AS metrics_source")


class DuplicateDOI(ValueError):
    """同一个 DOI 要落到两个不同的 citekey。"""


def _j(o) -> str:
    return json.dumps(o, ensure_ascii=False)


def fts_quote(q: str) -> str:
    """FTS5 字符串字面量：内部的双引号要翻倍，否则查询语法会被查询内容破坏。"""
    return '"' + q.replace('"', '""') + '"'


class LitStore:
    def __init__(self, path: str | Path | None = None, *, kb=None):
        if kb is not None:
            self.db, self.path = kb.db, kb.path
        else:
            self.path = Path(path or kb_path())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(TABLES)
        self._migrate()
        self.db.executescript(INDEXES)
        self._has_cards = bool(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cards'").fetchone())

    def _migrate(self) -> None:
        """老库补列。文献库是本地工具，直接 ALTER 比要求用户重建省事。"""
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(lit_items)")}
        for col, decl in (("journal_key", "TEXT"), ("non_journal", "INTEGER NOT NULL DEFAULT 0"),
                          ("note_mtime", "REAL"), ("note_size", "INTEGER")):
            if col not in have:
                self.db.execute(f"ALTER TABLE lit_items ADD COLUMN {col} {decl}")
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(lit_journals)")}
        for col, decl in (("jci", "REAL"), ("cas_rank", "INTEGER"), ("cas_small", "TEXT"),
                          ("soaring_rank", "INTEGER"), ("soaring_small", "TEXT"),
                          ("soaring_top", "INTEGER"), ("other_ranks", "TEXT")):
            if col not in have and "id" in have:
                self.db.execute(f"ALTER TABLE lit_journals ADD COLUMN {col} {decl}")
        if "id" not in have:          # 旧版以 issn_l 为主键，整表重建
            create = next(st for st in TABLES.split(";")
                          if "CREATE TABLE IF NOT EXISTS lit_journals " in st)
            self.db.execute("DROP INDEX IF EXISTS lit_journals_name")
            self.db.execute("ALTER TABLE lit_journals RENAME TO lit_journals_old")
            self.db.execute(create)
            old_cols = [r["name"] for r in self.db.execute("PRAGMA table_info(lit_journals_old)")]
            new_cols = {r["name"] for r in self.db.execute("PRAGMA table_info(lit_journals)")}
            shared = [c for c in old_cols if c in new_cols and c not in ("id", "journal_key")]
            self.db.execute(f"INSERT INTO lit_journals (id, {', '.join(shared)}) "
                            f"SELECT issn_l, {', '.join(shared)} FROM lit_journals_old "
                            f"WHERE issn_l IS NOT NULL")
            self.db.execute("DROP TABLE lit_journals_old")
        # 补过列的老行，派生列要回填一遍，否则指标 JOIN 不上
        for r in self.db.execute("SELECT citekey, journal, doi, item_type FROM lit_items "
                                 "WHERE journal_key IS NULL").fetchall():
            self.db.execute("UPDATE lit_items SET journal_key=?, non_journal=? WHERE citekey=?",
                            (norm_name(r["journal"]), int(is_non_journal(dict(r))), r["citekey"]))
        self.db.execute("UPDATE lit_journals SET journal_key = COALESCE(journal_key, '')")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---------------- 条目 ----------------
    @staticmethod
    def _row_to_item(r: sqlite3.Row) -> dict:
        keys = r.keys()
        d = {k: r[k] for k in ITEM_FIELDS}
        for f in _JSON_FIELDS:
            d[f] = json.loads(d[f] or ("{}" if f == "meta" else "[]"))
        d["read"] = bool(d["read"])
        for k in ("added_at", "updated_at", "non_journal"):
            if k in keys:
                d[k] = r[k]
        d["non_journal"] = bool(d.get("non_journal"))
        if "metrics_source" in keys:
            for k in METRIC_FIELDS:
                d[k] = r[k]
            for b in ("cas_top", "soaring_top"):
                d[b] = None if d[b] is None else bool(d[b])
            d["other_ranks"] = json.loads(d["other_ranks"] or "{}")
        if "has_research_card" in keys:
            d["has_research_card"] = bool(r["has_research_card"])
        return d

    def put_item(self, item: dict) -> dict:
        """写入或覆盖一个条目。缺字段按 None 补齐，read 缺省为未读。

        同一个 DOI 落到不同 citekey 时必须报错：INSERT OR REPLACE 碰上 doi 唯一索引
        会静默删掉原有那一行，那就等于丢数据。
        """
        it = {k: item.get(k) for k in ITEM_FIELDS}
        it["citekey"] = (it["citekey"] or "").strip()
        if not it["citekey"]:
            raise ValueError("条目缺 citekey")
        if it["doi"]:
            clash = self.db.execute("SELECT citekey FROM lit_items WHERE doi=? AND citekey<>?",
                                    (it["doi"], it["citekey"])).fetchone()
            if clash:
                raise DuplicateDOI(f"DOI {it['doi']} 已属于 {clash['citekey']}，"
                                   f"不能再给 {it['citekey']}；要合并用 `ra lit dedupe --apply`")
        it["read"] = int(bool(it["read"]))
        it["journal_key"] = norm_name(it["journal"])
        it["non_journal"] = int(is_non_journal(item))
        for f in _JSON_FIELDS:
            it[f] = _j(it[f] if it[f] is not None else ({} if f == "meta" else []))
        old = self.db.execute("SELECT added_at, note_mtime, note_size FROM lit_items WHERE citekey=?",
                              (it["citekey"],)).fetchone()
        it["note_mtime"] = item.get("note_mtime", old["note_mtime"] if old else None)
        it["note_size"] = item.get("note_size", old["note_size"] if old else None)
        now = time.time()
        cols = ITEM_FIELDS + DERIVED_FIELDS + ("added_at", "updated_at")
        it["added_at"] = old["added_at"] if old else now
        it["updated_at"] = now
        with self.db:
            self.db.execute(
                f"INSERT OR REPLACE INTO lit_items ({', '.join(cols)}) "
                f"VALUES ({', '.join(':' + c for c in cols)})", it)
        return self.get_item(it["citekey"])

    def update_item(self, citekey: str, **changes) -> dict:
        it = self.get_item(citekey, with_metrics=False)
        if it is None:
            raise KeyError(citekey)
        it.update({k: v for k, v in changes.items() if k in ITEM_FIELDS or k in DERIVED_FIELDS})
        return self.put_item(it)

    def touch_note(self, citekey: str, path: str | Path) -> None:
        """记下笔记文件的 mtime+size。写完笔记后调用，下次 sync_notes 才不会重复解析。"""
        p = Path(path)
        if not p.exists():
            return
        st = p.stat()
        with self.db:
            self.db.execute("UPDATE lit_items SET note_mtime=?, note_size=? WHERE citekey=?",
                            (st.st_mtime, st.st_size, citekey))

    def get_item(self, key: str, *, with_metrics: bool = True) -> dict | None:
        """key 可以是 citekey、DOI、中文标题、PMID 或 arXiv 号。"""
        k = (key or "").strip()
        if not k:
            return None
        sel = f"SELECT i.*, {_METRIC_SELECT} FROM lit_items i {_JOIN}" if with_metrics \
            else "SELECT i.* FROM lit_items i"
        for where, arg in (("i.citekey=?", k), ("i.doi=?", k.lower()), ("i.title_zh=?", k),
                           ("i.pmid=?", k), ("i.arxiv=?", k)):
            r = self.db.execute(f"{sel} WHERE {where}", (arg,)).fetchone()
            if r:
                return self._row_to_item(r)
        return None

    def query(self, *, citekeys: list[str] | None = None, category: str | None = None,
              read: bool | None = None, jcr_q: str | None = None, if_min: float | None = None,
              cas_tier: str | None = None, cas_rank: int | None = None, cas_top: bool = False,
              tag: str | None = None, order_by: str = "added_at", desc: bool = True, limit: int | None = None,
              with_cards: bool = False) -> list[dict]:
        """一次 SQL 出结果：指标 JOIN、过滤与排序全部下推。"""
        # 只有文献线的库里没有 cards 表（研究线没跑过），这时该列恒为 0，
        # 但键必须照样出现，否则调用方要为两种 schema 写两套取值逻辑。
        card = ""
        if with_cards:
            card = (", EXISTS(SELECT 1 FROM cards c WHERE c.doi = i.doi AND c.status='active') "
                    "AS has_research_card") if self._has_cards else ", 0 AS has_research_card"
        sql = [f"SELECT i.*, {_METRIC_SELECT}{card} FROM lit_items i {_JOIN}"]
        where, args = [], []
        if citekeys is not None:
            if not citekeys:
                return []
            where.append(f"i.citekey IN ({', '.join('?' * len(citekeys))})")
            args += citekeys
        if category:
            where.append("i.category = ?")
            args.append(category)
        if read is not None:
            where.append("i.read = ?")
            args.append(int(read))
        if jcr_q:
            where.append("UPPER(j.jcr_q) = ?")
            args.append(jcr_q.upper())
        if if_min is not None:
            where.append("j.jcr_if >= ?")
            args.append(if_min)
        if cas_tier:
            # 接口返回带学科前缀的完整串，这里用子串匹配；要精确按分区号筛请用 cas_rank
            where.append("j.cas_tier LIKE ?")
            args.append(f"%{cas_tier}%")
        if cas_rank is not None:
            where.append("j.cas_rank = ?")
            args.append(cas_rank)
        if cas_top:
            where.append("j.cas_top = 1")
        if tag:
            where.append("EXISTS (SELECT 1 FROM json_each(i.tags) WHERE value = ?)")
            args.append(tag)
        if where:
            sql.append("WHERE " + " AND ".join(where))
        col = {"added_at": "i.added_at", "year": "i.year", "citekey": "i.citekey",
               "jcr_if": "j.jcr_if", "jci": "j.jci", "cas_rank": "j.cas_rank",
               "updated_at": "i.updated_at"}.get(order_by, "i.added_at")
        # 缺值一律排最后，与升降序无关
        sql.append(f"ORDER BY ({col} IS NULL), {col} {'DESC' if desc else 'ASC'}, i.citekey")
        if limit:
            sql.append("LIMIT ?")
            args.append(limit)
        return [self._row_to_item(r) for r in self.db.execute(" ".join(sql), args)]

    def items(self, *, category: str | None = None, read: bool | None = None,
              with_metrics: bool = True) -> list[dict]:
        if with_metrics:
            return self.query(category=category, read=read)
        sql, args = "SELECT i.* FROM lit_items i", []
        w = []
        if category:
            w.append("i.category=?")
            args.append(category)
        if read is not None:
            w.append("i.read=?")
            args.append(int(read))
        if w:
            sql += " WHERE " + " AND ".join(w)
        return [self._row_to_item(r) for r in self.db.execute(sql + " ORDER BY i.citekey", args)]

    def delete_item(self, citekey: str) -> bool:
        with self.db:
            n = self.db.execute("DELETE FROM lit_items WHERE citekey=?", (citekey,)).rowcount
            self.db.execute("DELETE FROM lit_fts WHERE citekey=?", (citekey,))
            self.db.execute("DELETE FROM lit_pdf_text WHERE citekey=?", (citekey,))
        return n > 0

    def categories(self) -> list[str]:
        return [r["category"] for r in self.db.execute(
            "SELECT category FROM lit_items WHERE category IS NOT NULL GROUP BY category")]

    def category_counts(self) -> dict:
        return {r["c"]: r["n"] for r in self.db.execute(
            "SELECT COALESCE(category,'(未分类)') c, COUNT(*) n FROM lit_items GROUP BY c ORDER BY c")}

    def citekey_taken(self, citekey: str) -> bool:
        return self.db.execute("SELECT 1 FROM lit_items WHERE citekey=?", (citekey,)).fetchone() is not None

    # ---------------- notes/ → 库 的增量对齐 ----------------
    def sync_notes(self) -> dict:
        """按 mtime+size 增量对齐 notes/ 与库。

        这是「Markdown 是真相源」这条约束的落地：用户在 Obsidian 里勾选已读、改分类、
        加标签之后，不需要记得跑 reindex，下一次读操作会自动把改动吃进来。
        只读文件、只写库，绝不反向覆盖 Markdown。
        """
        from . import config, notes, pdfs

        changed, dropped, problems = [], [], []
        seen: set[str] = set()
        rows = {r["citekey"]: r for r in self.db.execute(
            "SELECT citekey, note, note_mtime, note_size FROM lit_items")}
        by_path = {r["note"]: k for k, r in rows.items() if r["note"]}
        d = config.notes_dir()
        for p in sorted(d.glob("*.md")) if d.is_dir() else []:
            st = p.stat()
            rel = pdfs.rel(p)
            key = by_path.get(rel)
            known = rows.get(key) if key else None
            if known and known["note_mtime"] == st.st_mtime and known["note_size"] == st.st_size:
                seen.add(key)
                continue
            try:
                n = notes.read_note(p)
            except (ValueError, UnicodeDecodeError) as e:
                problems.append({"note": p.name, "error": repr(e)})
                continue
            fm = n["frontmatter"] or {}
            ck = fm.get("citekey")
            if not ck:
                problems.append({"note": p.name, "error": "frontmatter 缺 citekey"})
                continue
            old = self.get_item(ck, with_metrics=False)
            item = self.item_from_frontmatter(fm, p, old)
            try:
                self.put_item(item)
            except DuplicateDOI as e:
                problems.append({"note": p.name, "error": str(e)})
                continue
            self.touch_note(ck, p)
            self.index_item_from_files(ck)
            seen.add(ck)
            changed.append(ck)
        for key, r in rows.items():
            if key in seen:
                continue
            p = pdfs.abs_(r["note"]) if r["note"] else None
            if r["note"] and (p is None or not p.exists()):
                dropped.append(key)
        return {"changed": changed, "missing_note": dropped, "problems": problems}

    @staticmethod
    def item_from_frontmatter(fm: dict, path: Path, old: dict | None) -> dict:
        from modules.retriever.sources import norm_doi

        from . import pdfs

        item = {k: fm.get(k) for k in ITEM_FIELDS if k not in ("meta", "note")}
        item["doi"] = norm_doi(item.get("doi"))
        item["note"] = pdfs.rel(path)
        # meta 里只有 author_parts 这类非展示字段，YAML 不存；从 frontmatter 的书目字段重建
        item["meta"] = dict((old or {}).get("meta") or {})
        for k in ("volume", "issue", "pages", "publisher"):
            if fm.get(k) is not None:
                item["meta"][k] = fm[k]
        name = str(fm.get("pdf") or "").strip("[]")
        cand = pdfs.category_dir(item.get("category")) / name if name else None
        item["pdf"] = pdfs.rel(cand) if cand and cand.is_file() else (old or {}).get("pdf")
        return item

    # ---------------- 期刊指标 ----------------
    @staticmethod
    def _journal_id(issn_l: str | None, name: str | None) -> str:
        issn = norm_issn(issn_l)
        if issn:
            return issn
        key = norm_name(name)
        if not key:
            raise ValueError("期刊记录既没有 ISSN-L 也没有刊名")
        return f"name:{key}"

    def put_journal(self, rec: dict) -> dict:
        """写入期刊指标缓存。没有 ISSN-L 时按归一化刊名存，不再因此丢掉 EasyScholar 的结果。"""
        issn_l = norm_issn(rec.get("issn_l"))
        jid = self._journal_id(issn_l, rec.get("name"))
        aliases = [a for a in (rec.get("aliases") or []) if a]
        row = {
            "id": jid, "issn_l": issn_l, "name": rec.get("name"),
            "journal_key": norm_name(rec.get("name")), "aliases": _j(aliases),
            "jcr_if": rec.get("jcr_if"), "jcr_if5": rec.get("jcr_if5"), "jcr_q": rec.get("jcr_q"),
            "jcr_edition": rec.get("jcr_edition"), "jci": rec.get("jci"),
            "cas_tier": rec.get("cas_tier"), "cas_rank": rec.get("cas_rank"),
            "cas_small": rec.get("cas_small"),
            "cas_top": None if rec.get("cas_top") is None else int(bool(rec["cas_top"])),
            "cas_edition": rec.get("cas_edition"), "soaring_tier": rec.get("soaring_tier"),
            "soaring_rank": rec.get("soaring_rank"), "soaring_small": rec.get("soaring_small"),
            "soaring_top": None if rec.get("soaring_top") is None else int(bool(rec["soaring_top"])),
            "warning": rec.get("warning"), "other_ranks": _j(rec.get("other_ranks") or {}),
            "openalex_citedness_2yr": rec.get("openalex_citedness_2yr"),
            "source": rec.get("source"), "detail": _j(rec.get("detail") or {}), "fetched_at": time.time(),
        }
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO lit_journals ({}) VALUES ({})".format(
                ", ".join(row), ", ".join(f":{k}" for k in row)), row)
            for a in aliases:
                if (ak := norm_name(a)) and ak != row["journal_key"]:
                    self.db.execute("INSERT OR REPLACE INTO lit_journal_alias VALUES (?,?)", (ak, jid))
        return self.get_journal(jid) or {}

    def get_journal(self, key: str | None) -> dict | None:
        """key 可以是 ISSN-L、内部 id，或刊名。"""
        if not key:
            return None
        for sql, arg in (("SELECT * FROM lit_journals WHERE issn_l=?", norm_issn(key)),
                         ("SELECT * FROM lit_journals WHERE id=?", key),
                         ("SELECT * FROM lit_journals WHERE journal_key=?", norm_name(key)),
                         ("SELECT j.* FROM lit_journal_alias a JOIN lit_journals j ON j.id=a.id "
                          "WHERE a.journal_key=?", norm_name(key))):
            if arg:
                r = self.db.execute(sql, (arg,)).fetchone()
                if r:
                    return self._journal(r)
        return None

    def journal_for(self, item: dict) -> dict | None:
        if is_non_journal(item):
            return None
        return self.get_journal(item.get("issn_l")) or self.get_journal(item.get("journal"))

    def with_metrics(self, item: dict) -> dict:
        """单条补指标。批量查询请走 query()，它用一条 SQL 把指标 JOIN 出来。"""
        blank = dict.fromkeys(METRIC_FIELDS)
        rec = self.journal_for(item)
        return item | blank if not rec else item | {k: rec.get(k) for k in METRIC_FIELDS}

    @staticmethod
    def _journal(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["aliases"] = json.loads(d["aliases"] or "[]")
        d["detail"] = json.loads(d["detail"] or "{}")
        for b in ("cas_top", "soaring_top"):
            d[b] = None if d.get(b) is None else bool(d[b])
        d["other_ranks"] = json.loads(d.get("other_ranks") or "{}")
        d["metrics_source"] = d.get("source")
        return d

    # ---------------- 官方 JCR CSV ----------------
    def import_jcr(self, rows: list[dict], edition: str) -> int:
        n = 0
        with self.db:
            for r in rows:
                name = (r.get("name") or "").strip()
                if not name:
                    continue
                self.db.execute(
                    "INSERT OR REPLACE INTO lit_jcr (edition, name_key, category, name, issn, eissn, "
                    "jcr_if, jcr_q) VALUES (?,?,?,?,?,?,?,?)",
                    (edition, norm_name(name), r.get("category") or "", name,
                     norm_issn(r.get("issn")), norm_issn(r.get("eissn")), r.get("jcr_if"), r.get("jcr_q")))
                n += 1
        return n

    def jcr_lookup(self, *, issn: str | None = None, eissn: str | None = None,
                   name: str | None = None, edition: str | None = None) -> dict | None:
        """按 ISSN → eISSN → 归一化刊名依次查。多学科取最高分区（Q1 最高）。"""
        clauses = []
        if i := norm_issn(issn):
            clauses.append(("issn=? OR eissn=?", (i, i)))
        if e := norm_issn(eissn):
            clauses.append(("issn=? OR eissn=?", (e, e)))
        if k := norm_name(name):
            clauses.append(("name_key=?", (k,)))
        for where, args in clauses:
            q = f"SELECT * FROM lit_jcr WHERE ({where})"
            a = list(args)
            if edition:
                q += " AND edition=?"
                a.append(edition)
            rows = self.db.execute(q, a).fetchall()
            if rows:
                best = min(rows, key=lambda r: (r["jcr_q"] or "Q9", -(r["jcr_if"] or 0)))
                return {"name": best["name"], "issn": best["issn"], "eissn": best["eissn"],
                        "jcr_if": best["jcr_if"], "jcr_q": best["jcr_q"], "jcr_edition": best["edition"],
                        "categories": [{"category": r["category"], "jcr_q": r["jcr_q"],
                                        "jcr_if": r["jcr_if"]} for r in rows]}
        return None

    def jcr_editions(self) -> list[str]:
        return [r["edition"] for r in
                self.db.execute("SELECT edition FROM lit_jcr GROUP BY edition ORDER BY edition")]

    # ---------------- 全文索引 ----------------
    def index_item(self, citekey: str, *, title: str = "", title_zh: str = "",
                   body_zh: str = "", body_en: str = "") -> None:
        with self.db:
            self.db.execute("DELETE FROM lit_fts WHERE citekey=?", (citekey,))
            self.db.execute("INSERT INTO lit_fts VALUES (?,?,?,?,?)",
                            (citekey, title or "", title_zh or "", body_zh or "", body_en or ""))

    def pdf_text(self, citekey: str, path: Path | None) -> str:
        """PDF 全文按 path+mtime+size 缓存。改个阅读状态不该把几十页 PDF 重解析一遍。"""
        if path is None or not path.is_file():
            return ""
        st = path.stat()
        row = self.db.execute("SELECT path, mtime, size, text FROM lit_pdf_text WHERE citekey=?",
                              (citekey,)).fetchone()
        if row and row["path"] == str(path) and row["mtime"] == st.st_mtime and row["size"] == st.st_size:
            return row["text"] or ""
        from .meta import pdf_text as extract

        try:
            text = extract(path)
        except Exception:
            text = ""
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO lit_pdf_text VALUES (?,?,?,?,?)",
                            (citekey, str(path), st.st_mtime, st.st_size, text))
        return text

    def index_item_from_files(self, citekey: str) -> None:
        """从笔记与英文全文重建单条的全文索引。

        英文全文优先用研究线缓存的结构化全文（JATS/TEI），它比 PDF 抽取完整——
        出版社的 PDF 常把部分正文渲染成图像，只索引 PDF 会让英文检索漏掉整段 Results。
        只读磁盘缓存，不在索引路径里隐式联网。
        """
        from . import fulltext, notes, pdfs

        it = self.get_item(citekey, with_metrics=False)
        if it is None:
            return
        note_p = pdfs.abs_(it.get("note"))
        body_zh = notes.index_text(note_p) if note_p and note_p.exists() else ""
        pdf_p = pdfs.abs_(it.get("pdf"))
        pdf_txt = self.pdf_text(citekey, pdf_p if pdf_p and pdf_p.suffix.lower() == ".pdf" else None)
        structured = fulltext.cached_body(it.get("doi"))
        body_en = structured if len(structured) > len(pdf_txt) else pdf_txt
        self.index_item(citekey, title=it.get("title") or "", title_zh=it.get("title_zh") or "",
                        body_zh=body_zh, body_en=body_en)

    def indexed(self) -> int:
        return self.db.execute("SELECT COUNT(*) n FROM lit_fts").fetchone()["n"]

    def fts_match(self, query: str, limit: int = 500) -> list[tuple[str, float]]:
        """trigram 索引：中文可子串匹配。不足 3 字符的 query 退回 LIKE 扫描。"""
        q = (query or "").strip()
        if not q:
            return []
        if len(q) < 3:
            like = f"%{q}%"
            rows = self.db.execute(
                "SELECT citekey FROM lit_fts WHERE title LIKE ? OR title_zh LIKE ? OR body_zh LIKE ? "
                "OR body_en LIKE ? LIMIT ?", (like, like, like, like, limit)).fetchall()
            return [(r["citekey"], 0.0) for r in rows]
        rows = self.db.execute(
            "SELECT citekey, bm25(lit_fts, 0, 8.0, 8.0, 2.0, 1.0) AS score FROM lit_fts "
            "WHERE lit_fts MATCH ? ORDER BY score LIMIT ?", (fts_quote(q), limit)).fetchall()
        return [(r["citekey"], -r["score"]) for r in rows]

    # ---------------- 与研究线的交叉 ----------------
    def has_research_card(self, doi: str | None) -> bool:
        if not doi or not self._has_cards:
            return False
        return self.db.execute("SELECT 1 FROM cards WHERE doi=? AND status='active'",
                               (doi,)).fetchone() is not None

    def stats(self) -> dict:
        n = self.db.execute("SELECT COUNT(*) n, SUM(read) r, SUM(non_journal) p FROM lit_items").fetchone()
        return {
            "items": n["n"], "read": n["r"] or 0, "unread": n["n"] - (n["r"] or 0),
            "non_journal": n["p"] or 0,
            "categories": self.category_counts(),
            "journals_cached": self.db.execute("SELECT COUNT(*) n FROM lit_journals").fetchone()["n"],
            "jcr_editions": self.jcr_editions(),
            "indexed": self.indexed(),
            "pdf_text_cached": self.db.execute("SELECT COUNT(*) n FROM lit_pdf_text").fetchone()["n"],
            "with_pdf": self.db.execute(
                "SELECT COUNT(*) n FROM lit_items WHERE pdf IS NOT NULL").fetchone()["n"],
        }
