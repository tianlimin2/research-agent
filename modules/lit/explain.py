"""带页码/图号与原文引文强校验的结构化证据笔记（docs/lit_explain/*.json）。

与研究线的 PaperCard 的分工：
  - PaperCard 绑定的是解析出的句级 span（`core/validators/paper_card.py` 校验），用于入库比对；
  - lit_explain 绑定的是 PDF 的物理页码与图号，用于人要「核对这句话在第几页」的场合。

校验规则（check_citations）：每条 evidence 的 quote 必须在该页文本里逐字出现（只做空白、
连字符与常见连字/引号的归一化）。对不上就报错，不写盘。
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from pathlib import Path

import jsonschema

from modules.common.config import harness_dir

from . import config, pdfs
from .notes import safe_filename

_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "’": "'", "‘": "'",
              "“": '"', "”": '"', "–": "-", "—": "-", "−": "-", "­": ""}


def schema() -> dict:
    return json.loads((harness_dir() / "schemas" / "lit_explain.json").read_text(encoding="utf-8"))


def normalize(s: str) -> str:
    """归一化到可比较的形态：去连字符换行、折叠空白、统一连字与引号。"""
    out = unicodedata.normalize("NFKC", s or "")
    for k, v in _LIGATURES.items():
        out = out.replace(k, v)
    out = re.sub(r"-\s*\n\s*", "", out)          # 跨行连字符断词
    out = re.sub(r"\s+", " ", out)
    return out.strip().lower()


def explain_path(citekey: str) -> Path:
    return config.explain_dir() / safe_filename(citekey, ext=".json")


def check_citations(doc: dict, *, pdf: str | Path | None = None) -> dict:
    """逐条核验页码与原文引文。返回 {ok, errors, findings}。"""
    errors: list[str] = []
    findings: list[dict] = []
    jsonschema.validate(doc, schema())
    path = pdfs.abs_(pdf or doc.get("pdf"))
    if path is None or not path.is_file():
        return {"ok": False, "errors": [f"PDF 不在：{pdf or doc.get('pdf')}"], "findings": []}
    pages: dict[int, str] = {}
    n_pages = pdfs.page_count(path) or 0
    for claim in doc["claims"]:
        if not claim.get("evidence"):
            errors.append(f"{claim['id']}: 没有 evidence，每条论断至少要有一条带页码的原文引文")
            continue
        for i, ev in enumerate(claim["evidence"]):
            page = ev["page"]
            where = f"{claim['id']}#{i + 1} p.{page}"
            if not 1 <= page <= n_pages:
                errors.append(f"{where}: 页码超出 1..{n_pages}")
                continue
            if page not in pages:
                pages[page] = normalize(pdfs.page_text(path, page))
            quote = normalize(ev["quote"])
            if len(quote) < 12:
                errors.append(f"{where}: 引文太短（{len(quote)} 字符），至少 12 个字符才能唯一定位")
                continue
            hit = quote in pages[page]
            if not hit:
                errors.append(f"{where}: 引文在该页找不到 → {ev['quote'][:80]!r}")
            findings.append({"claim": claim["id"], "page": page, "figure": ev.get("figure"),
                             "verified": hit, "quote_chars": len(quote)})
    return {"ok": not errors, "errors": errors, "findings": findings,
            "stats": {"claims": len(doc["claims"]), "evidence": len(findings),
                      "verified": sum(1 for f in findings if f["verified"]), "pdf_pages": n_pages}}


def write(doc: dict, *, strict: bool = True) -> dict:
    """校验通过才写盘。strict=False 只用于人工检查，仍然会把失败条目报出来。"""
    res = check_citations(doc)
    if strict and not res["ok"]:
        return res | {"written": None}
    doc = doc | {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                 "verified": all(f["verified"] for f in res["findings"]) if res["findings"] else False}
    p = explain_path(doc["citekey"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res | {"written": pdfs.rel(p)}


def load(citekey: str) -> dict | None:
    p = explain_path(citekey)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def verify_all() -> dict:
    """重跑 docs/lit_explain/ 下所有证据笔记的引文校验（PDF 换版后用）。"""
    out, bad = [], 0
    d = config.explain_dir()
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            res = check_citations(doc)
        except (json.JSONDecodeError, jsonschema.ValidationError) as e:
            out.append({"file": p.name, "ok": False, "errors": [repr(e)]})
            bad += 1
            continue
        out.append({"file": p.name, "citekey": doc.get("citekey"), "ok": res["ok"],
                    "errors": res["errors"], "stats": res.get("stats")})
        bad += not res["ok"]
    return {"ok": bad == 0, "files": out, "failed": bad}
