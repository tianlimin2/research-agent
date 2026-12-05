"""M5 知识库：SQLite + FTS5。

表：
  papers / documents / spans     原文与证据单元
  cards (+ cards_fts)            PaperCard，按 harness_version 保留历史，每篇一张 active
  glossary (+ glossary_history)  术语表；locked 只能由人改
  edges                          概念–论文–方法关系边
  translations                   段级双语对照
  review_queue                   人工队列（矛盾/重复结论、待确认术语、低置信度解析）
  failures                       失败库（校验未过的输出，RSI 的输入信号）
  rework                         人工返工记录（端到端指标）
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from core.validators import check_glossary_transition, validate_paper_card
from modules.common.config import kb_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
  doi TEXT PRIMARY KEY, title TEXT, year INTEGER, venue TEXT, source TEXT,
  fulltext_kind TEXT, parse_confidence REAL, flags TEXT, meta TEXT, added_at REAL
);
CREATE TABLE IF NOT EXISTS documents (doi TEXT PRIMARY KEY, text TEXT NOT NULL, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS spans (
  doi TEXT, id TEXT, section TEXT, char_start INTEGER, char_end INTEGER, text TEXT,
  PRIMARY KEY (doi, id)
);
CREATE TABLE IF NOT EXISTS cards (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doi TEXT NOT NULL, card TEXT NOT NULL,
  harness_version TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created_at REAL
);
CREATE INDEX IF NOT EXISTS cards_doi ON cards(doi, status);
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
  doi UNINDEXED, title, question, method, key_result, limitation, tokenize='porter unicode61'
);
CREATE TABLE IF NOT EXISTS glossary (
  en_key TEXT PRIMARY KEY, en TEXT NOT NULL, zh TEXT, status TEXT NOT NULL, do_not_translate INTEGER NOT NULL,
  note TEXT, first_seen TEXT, version INTEGER NOT NULL, updated_by TEXT, updated_at REAL
);
CREATE TABLE IF NOT EXISTS glossary_history (en_key TEXT, entry TEXT, actor TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS edges (
  src_type TEXT, src TEXT, rel TEXT, dst_type TEXT, dst TEXT, doi TEXT, spans TEXT,
  UNIQUE (src_type, src, rel, dst_type, dst, doi)
);
CREATE TABLE IF NOT EXISTS translations (
  doi TEXT, span_id TEXT, unit TEXT NOT NULL, harness_version TEXT, created_at REAL,
  PRIMARY KEY (doi, span_id)
);
CREATE TABLE IF NOT EXISTS review_queue (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, doi TEXT, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', resolution TEXT, created_at REAL, resolved_at REAL
);
CREATE TABLE IF NOT EXISTS failures (
  id INTEGER PRIMARY KEY AUTOINCREMENT, stage TEXT NOT NULL, doi TEXT, harness_version TEXT,
  errors TEXT NOT NULL, output TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS rework (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doi TEXT NOT NULL, field TEXT NOT NULL,
  before TEXT, after TEXT, harness_version TEXT, note TEXT, created_at REAL
);
"""


class CardRejected(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


def _j(o) -> str:
    return json.dumps(o, ensure_ascii=False)


class KB:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or kb_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ---------------- 原文 ----------------
    def put_document(self, doc) -> None:
        d = doc.to_dict()
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO papers VALUES (?,?,?,?,?,?,?,?,?,?)",
                (doc.doi, doc.title, doc.year, doc.venue, doc.source, doc.fulltext_kind, doc.parse_confidence,
                 _j(doc.flags), _j({"references": len(doc.references)}), time.time()),
            )
            self.db.execute("INSERT OR REPLACE INTO documents VALUES (?,?,?)", (doc.doi, doc.text, _j(d)))
            self.db.execute("DELETE FROM spans WHERE doi=?", (doc.doi,))
            self.db.executemany(
                "INSERT INTO spans VALUES (?,?,?,?,?,?)",
                [(s["doi"], s["id"], s["section"], s["char_start"], s["char_end"], s["text"]) for s in doc.spans],
            )

    def get_document(self, doi: str):
        from modules.parser.document import ParsedDoc

        row = self.db.execute("SELECT doc FROM documents WHERE doi=?", (doi,)).fetchone()
        return ParsedDoc.from_dict(json.loads(row["doc"])) if row else None

    # ---------------- 卡片 ----------------
    def put_card(self, card: dict, *, validate: bool = True) -> int:
        """写入前强制过校验器。不过就进失败库并抛 CardRejected。"""
        if validate:
            doc = self.get_document(card["doi"])
            if doc is None:
                raise CardRejected([f"{card['doi']}: 知识库里没有原文，无法校验 span"])
            v = validate_paper_card(card, doc.span_index(), doc.text)
            if not v.ok:
                self.add_failure("kb_put_card", card["doi"], card.get("harness_version"), v.errors, card)
                raise CardRejected(v.errors)
        with self.db:
            self.db.execute("UPDATE cards SET status='superseded' WHERE doi=? AND status='active'", (card["doi"],))
            cur = self.db.execute(
                "INSERT INTO cards (doi, card, harness_version, status, created_at) VALUES (?,?,?,?,?)",
                (card["doi"], _j(card), card["harness_version"], "active", time.time()),
            )
            self.db.execute("DELETE FROM cards_fts WHERE doi=?", (card["doi"],))
            self.db.execute(
                "INSERT INTO cards_fts VALUES (?,?,?,?,?,?)",
                (card["doi"], card["title"], *(card[f]["value"] or "" for f in ("question", "method", "key_result", "limitation"))),
            )
            return cur.lastrowid

    def get_card(self, doi: str) -> dict | None:
        row = self.db.execute("SELECT card FROM cards WHERE doi=? AND status='active'", (doi,)).fetchone()
        return json.loads(row["card"]) if row else None

    def cards(self, harness_version: str | None = None) -> list[dict]:
        q, args = "SELECT card FROM cards WHERE status='active'", ()
        if harness_version:
            q, args = q + " AND harness_version=?", (harness_version,)
        return [json.loads(r["card"]) for r in self.db.execute(q, args)]

    def stale_cards(self, current_version: str) -> list[str]:
        """由旧版 harness 生成、需要重跑的论文。"""
        from modules.common.config import same_harness

        rows = self.db.execute("SELECT doi, harness_version FROM cards WHERE status='active'")
        return [r["doi"] for r in rows if not same_harness(r["harness_version"], current_version)]

    def search(self, query: str, limit: int = 20) -> list[dict]:
        terms = re.findall(r"\w+", query)
        if not terms:
            return []
        fts = " OR ".join(f'"{t}"' for t in terms)
        rows = self.db.execute(
            "SELECT doi, bm25(cards_fts) AS score FROM cards_fts WHERE cards_fts MATCH ? ORDER BY score LIMIT ?",
            (fts, limit),
        ).fetchall()
        out = []
        for r in rows:
            c = self.get_card(r["doi"])
            if c:
                out.append(c | {"_score": -r["score"]})
        return out

    # ---------------- 关系边 ----------------
    def add_edges(self, doi: str, edges: list[dict]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO edges VALUES (?,?,?,?,?,?,?)",
                [(e["src_type"], e["src"].strip().lower(), e["rel"], e["dst_type"], e["dst"].strip().lower(), doi,
                  _j(e.get("spans", []))) for e in edges],
            )

    def neighbors(self, node: str) -> list[dict]:
        n = node.strip().lower()
        return [dict(r) for r in self.db.execute("SELECT * FROM edges WHERE src=? OR dst=?", (n, n))]

    # ---------------- 术语表 ----------------
    def glossary(self, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM glossary" + (" WHERE status=?" if status else "")
        rows = self.db.execute(q, (status,) if status else ())
        return [self._g(r) for r in rows]

    def glossary_get(self, en: str) -> dict | None:
        r = self.db.execute("SELECT * FROM glossary WHERE en_key=?", (en.strip().lower(),)).fetchone()
        return self._g(r) if r else None

    @staticmethod
    def _g(r) -> dict:
        return {"en": r["en"], "zh": r["zh"], "status": r["status"], "do_not_translate": bool(r["do_not_translate"]),
                "note": r["note"], "first_seen": r["first_seen"], "version": r["version"]}

    def glossary_put(self, entry: dict, actor: str) -> dict:
        """actor='agent' 时 locked 词条不可改、不能设 locked（由冻结区校验器判定）。"""
        old = self.glossary_get(entry["en"])
        new = dict(entry)
        new["version"] = (old["version"] + 1) if old else 1
        new.setdefault("note", None)
        new.setdefault("first_seen", old["first_seen"] if old else None)
        v = check_glossary_transition(old, new, actor)
        if not v.ok:
            raise PermissionError("; ".join(v.errors))
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO glossary VALUES (?,?,?,?,?,?,?,?,?,?)",
                (new["en"].strip().lower(), new["en"], new["zh"], new["status"], int(new["do_not_translate"]),
                 new["note"], new["first_seen"], new["version"], actor, time.time()),
            )
            self.db.execute("INSERT INTO glossary_history VALUES (?,?,?,?)",
                            (new["en"].strip().lower(), _j(new), actor, time.time()))
        return new

    # ---------------- 译文 ----------------
    def put_translation(self, doi: str, unit: dict, harness_version: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO translations VALUES (?,?,?,?,?)",
                            (doi, unit["span_id"], _j(unit), harness_version, time.time()))

    def translations(self, doi: str) -> list[dict]:
        rows = self.db.execute("SELECT unit FROM translations WHERE doi=?", (doi,)).fetchall()
        units = [json.loads(r["unit"]) for r in rows]
        return sorted(units, key=lambda u: int(u["span_id"][1:]))

    # ---------------- 队列 / 失败库 / 返工 ----------------
    def enqueue(self, kind: str, payload: dict, doi: str | None = None) -> int:
        with self.db:
            return self.db.execute("INSERT INTO review_queue (kind, doi, payload, created_at) VALUES (?,?,?,?)",
                                   (kind, doi, _j(payload), time.time())).lastrowid

    def queue(self, status: str = "open", kind: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM review_queue WHERE status=?", [status]
        if kind:
            q += " AND kind=?"
            args.append(kind)
        return [dict(r) | {"payload": json.loads(r["payload"])} for r in self.db.execute(q + " ORDER BY id", args)]

    def resolve(self, item_id: int, resolution: str) -> None:
        with self.db:
            self.db.execute("UPDATE review_queue SET status='resolved', resolution=?, resolved_at=? WHERE id=?",
                            (resolution, time.time(), item_id))

    def add_failure(self, stage: str, doi: str | None, harness_version: str | None, errors: list[str], output) -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO failures (stage, doi, harness_version, errors, output, created_at) VALUES (?,?,?,?,?,?)",
                (stage, doi, harness_version, _j(errors), _j(output), time.time())).lastrowid

    def failures(self, limit: int = 100, stage: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM failures", []
        if stage:
            q, args = q + " WHERE stage=?", [stage]
        rows = self.db.execute(q + " ORDER BY id DESC LIMIT ?", args + [limit])
        return [dict(r) | {"errors": json.loads(r["errors"]), "output": json.loads(r["output"] or "null")} for r in rows]

    def record_rework(self, doi: str, field: str, before, after, note: str | None = None) -> int:
        card = self.get_card(doi)
        hv = card["harness_version"] if card else None
        with self.db:
            return self.db.execute(
                "INSERT INTO rework (doi, field, before, after, harness_version, note, created_at) VALUES (?,?,?,?,?,?,?)",
                (doi, field, _j(before), _j(after), hv, note, time.time())).lastrowid

    def rework_stats(self, since: float | None = None) -> dict:
        """每 10 篇卡片需人工修正的卡片数（按自然月）。"""
        rows = self.db.execute(
            "SELECT strftime('%Y-%m', created_at, 'unixepoch') AS month, COUNT(DISTINCT doi) AS n FROM cards "
            "GROUP BY month").fetchall()
        made = {r["month"]: r["n"] for r in rows}
        rows = self.db.execute(
            "SELECT strftime('%Y-%m', created_at, 'unixepoch') AS month, COUNT(DISTINCT doi) AS n FROM rework "
            + ("WHERE created_at >= ? " if since else "") + "GROUP BY month", (since,) if since else ()).fetchall()
        fixed = {r["month"]: r["n"] for r in rows}
        return {m: {"cards": made.get(m, 0), "reworked": fixed.get(m, 0),
                    "per_10": round(10 * fixed.get(m, 0) / made[m], 2) if made.get(m) else None}
                for m in sorted(set(made) | set(fixed))}
