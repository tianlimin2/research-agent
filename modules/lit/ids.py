"""标识归一化与「非期刊文献」判定。

单独一个模块是为了打断 store ↔ metrics 的循环引用：store 建表时要判定
non_journal，metrics 取指标时要用 norm_issn，两边都只依赖这里。
"""
from __future__ import annotations

import re
import unicodedata

from . import config

#: 预印本平台的 DOI 形态。bioRxiv/medRxiv 与 Cold Spring Harbor 正刊同前缀，靠日期式后缀区分。
PREPRINT_DOI = (
    re.compile(r"^10\.48550/"),                       # arXiv
    re.compile(r"^10\.1101/\d{4}\.\d{2}\.\d{2}\."),   # bioRxiv / medRxiv
    re.compile(r"^10\.21203/"),                       # Research Square
    re.compile(r"^10\.26434/"),                       # ChemRxiv
    re.compile(r"^10\.31234/|^10\.31219/"),           # PsyArXiv / OSF
    re.compile(r"^10\.20944/preprints"),              # Preprints.org
)
_DROP_WORDS = re.compile(r"\b(the|and|of|for|on|in|a|an)\b")
#: 保留拉丁字母数字与 CJK（含扩展区与中日韩标点之外的汉字），其余当分隔符
_KEEP = re.compile(r"[^a-z0-9\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def norm_name(name: str | None) -> str:
    """刊名归一化：去冠词与标点、折叠空白、小写。用于 JCR CSV 与别名匹配。

    必须保留 CJK：中文刊名若被当标点删掉，journal_key 就恒为空字符串，
    指标永远 JOIN 不上。
    """
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", name).lower()
    s = _DROP_WORDS.sub(" ", s)
    s = _KEEP.sub(" ", s)
    return " ".join(s.split())


def norm_issn(issn: str | None) -> str | None:
    if not issn:
        return None
    s = re.sub(r"[^0-9xX]", "", issn).upper()
    return f"{s[:4]}-{s[4:]}" if len(s) == 8 else None


def is_non_journal(item: dict) -> bool:
    """非期刊文献判定。命中则所有官方指标字段必须留空（防伪规则）。

    三重判定：item_type、刊名、DOI 形态。任一命中即算。
    """
    if (item.get("item_type") or "").lower() in config.NON_JOURNAL_TYPES:
        return True
    venue = (item.get("journal") or "").lower()
    if any(p in venue for p in config.PREPRINT_VENUES):
        return True
    doi = (item.get("doi") or "").lower()
    return any(p.search(doi) for p in PREPRINT_DOI)
