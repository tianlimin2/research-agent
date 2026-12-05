"""期刊指标：JCR IF、JCR 分区、中科院升级版分区（含 Top）、新锐分区、预警状态。

三级数据源，优先级从高到低：
  1. jcr_csv     学校图书馆导出的官方 Clarivate JCR 表（`ra lit import-jcr`），覆盖同刊 IF 与分区
  2. easyscholar EasyScholar 开放接口，一次补齐 JCR / 中科院 / 新锐 / 预警
  3. openalex    无密钥兜底，只记 openalex_citedness_2yr（两年篇均被引），绝不混充官方 IF

防伪规则：预印本、会议论文集、图书章节等非期刊文献，所有分区与 IF 字段强制置空，
由 `ra lit check` 静态校验（发现预印本带 IF 即报 lit.preprint_has_if）。

EasyScholar 的返回字段名没有公开文档。这里用别名表容错映射，并把整个 officialRank
原样存进 lit_journals.detail；若将来字段改名，在 ~/.config/research-agent/lit.json 里加
  "easyscholar_fields": {"jcr_if": ["sciif", "新字段名"], ...}
即可覆盖下面的默认别名，不必改代码。`ra lit metrics --journal X --raw` 可看原始返回。
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from modules.common import http

from . import config
from .ids import PREPRINT_DOI, is_non_journal, norm_issn  # noqa: F401  (is_non_journal 对外转发)

EASYSCHOLAR = "https://www.easyscholar.cc/open/getPublicationRank"
OPENALEX_SOURCES = "https://api.openalex.org/sources"

#: 规范字段 → EasyScholar 可能用的键名（按优先顺序试）
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "jcr_if": ("sciif", "if", "impactFactor", "jcrIf"),
    "jcr_if5": ("sciif5", "if5", "impactFactor5"),
    "jcr_q": ("sci", "jcr", "jcrQuartile", "quartile"),
    "cas_tier": ("sciUp", "sciBase", "cas", "zky", "zkyUp"),
    "cas_top": ("sciUpTop", "sciTop", "top", "zkyTop"),
    "soaring_tier": ("sciXinRui", "xinrui", "xinRui", "sciUpXinRui", "ruiKan"),
    "warning": ("sciwarn", "sciWarn", "warning", "yujing", "warnLevel"),
}
_TIER_RE = re.compile(r"^(\d\s*区|Q[1-4])", re.I)


class MetricsUnavailable(RuntimeError):
    """没有可用的数据源（通常是没配 EasyScholar 密钥，或刊名查不到）。"""


def _num(v) -> float | None:
    if v in (None, "", "-", "—", "N/A", "n/a"):
        return None
    try:
        return float(str(v).replace(",", "").replace("<", "").strip())
    except ValueError:
        return None


def _pick(d: dict, names) -> str | None:
    for n in names:
        v = d.get(n)
        if v not in (None, "", "-", "—"):
            return str(v).strip()
    return None


def _aliases() -> dict[str, tuple[str, ...]]:
    over = config.load().get("easyscholar_fields") or {}
    out = dict(FIELD_ALIASES)
    for k, v in over.items():
        if k in out:
            out[k] = tuple(v) + out[k] if isinstance(v, (list, tuple)) else (str(v),) + out[k]
    return out


def _top_flag(v: str | None) -> bool | None:
    if v is None:
        return None
    s = v.strip().lower()
    if s in ("", "否", "no", "false", "0", "non-top"):
        return False
    return True


# ---------------- EasyScholar ----------------
def easyscholar_raw(name: str, key: str) -> dict:
    data = http.get_json(EASYSCHOLAR, {"secretKey": key, "publicationName": name})
    if str(data.get("code")) not in ("200", "0"):
        raise MetricsUnavailable(f"EasyScholar 返回 code={data.get('code')} msg={data.get('msg')!r}")
    return data.get("data") or {}


def from_easyscholar(payload: dict) -> dict:
    """把 officialRank 映射成规范字段。customRank 一律不当官方等级，只存进 detail。"""
    official = (payload.get("officialRank") or {})
    flat: dict = {}
    for scope in ("select", "all"):          # select 是接口挑好的主学科，优先
        for k, v in (official.get(scope) or {}).items():
            flat.setdefault(k, v)
    al = _aliases()
    cas = _pick(flat, al["cas_tier"])
    out = {
        "jcr_if": _num(_pick(flat, al["jcr_if"])),
        "jcr_if5": _num(_pick(flat, al["jcr_if5"])),
        "jcr_q": (_pick(flat, al["jcr_q"]) or None),
        "cas_tier": cas,
        "cas_top": _top_flag(_pick(flat, al["cas_top"])),
        "soaring_tier": _pick(flat, al["soaring_tier"]),
        "warning": _pick(flat, al["warning"]),
        "source": "easyscholar",
        "detail": {"officialRank": official, "customRank": payload.get("customRank") or {}},
    }
    # 分区字段偶尔返回整串说明，只保留开头的「N区」或「QN」
    for f in ("jcr_q", "cas_tier", "soaring_tier"):
        if out[f] and (m := _TIER_RE.match(out[f])):
            out[f] = m.group(1).replace(" ", "").upper() if m.group(1)[0] in "Qq" else m.group(1).replace(" ", "")
    if out["cas_top"] is None and cas and "top" in cas.lower():
        out["cas_top"] = True
    return out


# ---------------- OpenAlex 兜底 ----------------
def from_openalex(issn_l: str | None, name: str | None) -> dict | None:
    data = None
    if issn_l:
        try:
            data = http.get_json(f"{OPENALEX_SOURCES}/issn:{issn_l}")
        except Exception:
            data = None
    if data is None and name:
        try:
            res = http.get_json(OPENALEX_SOURCES, {"search": name, "per-page": 1})
            data = (res.get("results") or [None])[0]
        except Exception:
            return None
    if not data:
        return None
    stats = data.get("summary_stats") or {}
    return {
        "name": data.get("display_name"),
        "issn_l": norm_issn(data.get("issn_l")) or issn_l,
        "aliases": [a for a in [data.get("abbreviated_title"), *(data.get("alternate_titles") or [])] if a],
        "openalex_citedness_2yr": _num(stats.get("2yr_mean_citedness")),
        "source": "openalex",
        "detail": {"openalex": {"id": (data.get("id") or "").rsplit("/", 1)[-1],
                                "h_index": stats.get("h_index"), "works_count": data.get("works_count"),
                                "is_oa": data.get("is_oa"), "is_in_doaj": data.get("is_in_doaj")}},
    }


# ---------------- 官方 JCR CSV ----------------
_CSV_COLS = {
    "name": ("journal name", "full journal title", "journal title", "name", "publication name", "journal"),
    "issn": ("issn",),
    "eissn": ("eissn", "e-issn", "online issn", "issn-online"),
    "jcr_if": ("2024 jif", "2025 jif", "2026 jif", "jif", "journal impact factor", "impact factor",
               "if", "2023 jif"),
    "jcr_q": ("jif quartile", "quartile", "jcr quartile"),
    "category": ("category", "web of science categories", "category name", "wos category"),
}


def read_jcr_csv(path: str | Path) -> list[dict]:
    """读 Clarivate JCR 导出表。列名在各版本间会变，按别名匹配，匹配不到就报错。"""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-16", "gbk", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path}: 无法判断文件编码")
    lines = text.splitlines()
    # Clarivate 的导出常有前言行，找真正的表头
    start = next((i for i, ln in enumerate(lines[:30])
                  if any(c in ln.lower() for c in ("journal name", "full journal title", "issn"))), 0)
    rows = list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))
    if not rows:
        raise ValueError(f"{path}: 没读到数据行")
    head = {(k or "").strip().lower(): k for k in rows[0]}
    cols = {}
    for field, names in _CSV_COLS.items():
        cols[field] = next((head[n] for n in names if n in head), None)
    if not cols["name"]:
        raise ValueError(f"{path}: 找不到刊名列，表头是 {list(head)[:12]}")
    out = []
    for r in rows:
        name = (r.get(cols["name"]) or "").strip()
        if not name or name.lower().startswith("copyright"):
            continue
        out.append({
            "name": name,
            "issn": (r.get(cols["issn"]) or "").strip() if cols["issn"] else None,
            "eissn": (r.get(cols["eissn"]) or "").strip() if cols["eissn"] else None,
            "jcr_if": _num(r.get(cols["jcr_if"])) if cols["jcr_if"] else None,
            "jcr_q": ((r.get(cols["jcr_q"]) or "").strip().upper() or None) if cols["jcr_q"] else None,
            "category": (r.get(cols["category"]) or "").strip() if cols["category"] else "",
        })
    return out


# ---------------- 组合 ----------------
def fetch(item: dict, store, *, force: bool = False) -> dict:
    """为一个条目取期刊指标并写入缓存。返回规范指标 dict（非期刊文献全空）。

    `force` 为真时忽略已有缓存重新取。
    """
    from .store import METRIC_FIELDS

    blank = dict.fromkeys(METRIC_FIELDS)
    if is_non_journal(item):
        return blank | {"metrics_source": None}
    issn_l, name = item.get("issn_l"), item.get("journal")
    if not force:
        if cached := store.journal_for(item):
            return {k: cached.get(k) for k in METRIC_FIELDS}

    rec: dict = {"issn_l": issn_l, "name": name, "aliases": [], "detail": {}}
    jsrc = (item.get("meta") or {}).get("journal_source") or {}
    if jsrc:
        rec["name"] = jsrc.get("display_name") or name
        rec["aliases"] = [a for a in [jsrc.get("abbreviated_title"), *(jsrc.get("alternate_titles") or [])] if a]

    # 3. OpenAlex 兜底先取（只提供非官方指标，并补全 ISSN-L 与别名）
    if oa := from_openalex(issn_l, name):
        rec["issn_l"] = rec["issn_l"] or oa["issn_l"]
        rec["name"] = rec["name"] or oa["name"]
        rec["aliases"] = list(dict.fromkeys(rec["aliases"] + oa["aliases"]))
        rec["openalex_citedness_2yr"] = oa["openalex_citedness_2yr"]
        rec["detail"] |= oa["detail"]
        rec["source"] = "openalex"

    # 2. EasyScholar
    key = config.load().get("easyscholar_key")
    if key and rec["name"]:
        try:
            es = from_easyscholar(easyscholar_raw(rec["name"], key))
            filled = {k: v for k, v in es.items()
                      if k not in ("detail", "source") and v is not None}
            rec |= filled
            rec["detail"] |= es["detail"]
            # 刊名查不到时接口会返回空的 officialRank；那时不能声称指标来自 EasyScholar
            if filled:
                rec["source"] = "easyscholar"
            else:
                rec["detail"] |= {"easyscholar_miss": f"{rec['name']} 在 EasyScholar 没有官方等级"}
        except Exception as e:                       # 密钥失效、限流或刊名查不到都不该中断入库
            rec["detail"] |= {"easyscholar_error": repr(e)}

    # 1. 官方 JCR CSV 覆盖
    if jcr := store.jcr_lookup(issn=rec["issn_l"], eissn=(item.get("meta") or {}).get("issn", [None])[0],
                               name=rec["name"]):
        rec |= {"jcr_if": jcr["jcr_if"], "jcr_q": jcr["jcr_q"], "jcr_edition": jcr["jcr_edition"]}
        rec["detail"] |= {"jcr_csv": jcr}
        rec["source"] = "jcr_csv"

    # ISSN-L 只是消歧手段，不是取指标的前提：锁不定时按归一化刊名入缓存，
    # 否则 OpenAlex 不认识的刊会连 EasyScholar 已经取回的分区一起丢掉。
    if not rec.get("issn_l") and not rec.get("name"):
        raise MetricsUnavailable("既没有 ISSN-L 也没有刊名，无从取指标")
    saved = store.put_journal(rec)
    out = {k: saved.get(k) for k in METRIC_FIELDS}
    if not rec.get("issn_l"):
        out["metrics_source"] = saved.get("metrics_source")
    if all(v is None for v in out.values()):
        raise MetricsUnavailable(
            f"{name or '(无刊名)'}: 三级数据源都没给出指标"
            + ("（没配 EasyScholar 密钥，拿不到 JCR 分区与中科院分区）" if not key else ""))
    return out
