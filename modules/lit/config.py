"""文献库的路径与密钥配置。

密钥存在仓库外 `~/.config/research-agent/lit.json`，权限 0600，不进 Git。
环境变量（测试与 CI 用）：
  RA_LIT_DIR       文献库根目录，默认 <repo>/docs/literature
  RA_LIT_CONFIG    密钥文件路径
  RA_LIT_EASYSCHOLAR_KEY / RA_LIT_OPENALEX_KEY / RA_LIT_MAILTO   覆盖密钥文件
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from core.frozen import REPO_ROOT

#: 兜底分类。这是用户数据而不是库的常量：在 ~/.config/research-agent/lit.json 里写
#: "categories": ["..."] 即可整体替换，换研究方向不必改代码。
FALLBACK_CATEGORIES = (
    "淀粉样结构与多态性",
    "功能性与致病性淀粉样",
    "预测方法与机器学习",
)

#: 这些类型的文献强制不写期刊指标（预印本与非期刊文献防伪规则）
NON_JOURNAL_TYPES = frozenset({
    "preprint", "posted-content", "book", "book-chapter", "monograph", "edited-book",
    "proceedings-article", "proceedings", "dataset", "report", "thesis", "dissertation",
    "reference-entry", "component", "other",
})

#: 刊名/来源里出现这些词即视为预印本平台
PREPRINT_VENUES = ("arxiv", "biorxiv", "medrxiv", "chemrxiv", "researchsquare", "research square",
                   "ssrn", "preprints.org", "osf preprints", "techrxiv", "authorea")


def lit_dir() -> Path:
    return Path(os.environ.get("RA_LIT_DIR", REPO_ROOT / "docs" / "literature"))


def notes_dir() -> Path:
    return lit_dir() / "notes"


def papers_dir() -> Path:
    return lit_dir() / "papers"


def base_file() -> Path:
    return lit_dir() / "Literature.base"


def bib_file() -> Path:
    return lit_dir() / "references.bib"


def explain_dir() -> Path:
    return Path(os.environ.get("RA_LIT_EXPLAIN_DIR", REPO_ROOT / "docs" / "lit_explain"))


def vault_dir() -> Path:
    """Obsidian 配置目录。文献库在 docs/ 下时，vault 根通常就是仓库根。"""
    return Path(os.environ.get("RA_OBSIDIAN_DIR", REPO_ROOT / ".obsidian"))


def config_path() -> Path:
    if p := os.environ.get("RA_LIT_CONFIG"):
        return Path(p)
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "research-agent" / "lit.json"


def load() -> dict:
    """读密钥配置。文件不存在就返回空 dict，环境变量优先。"""
    cfg: dict = {}
    p = config_path()
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"{p}: 配置不是合法 JSON（{e}）") from e
    for key, env in (("easyscholar_key", "RA_LIT_EASYSCHOLAR_KEY"),
                     ("openalex_key", "RA_LIT_OPENALEX_KEY"),
                     ("mailto", "RA_LIT_MAILTO")):
        if v := os.environ.get(env):
            cfg[key] = v
    return cfg


def save(**kw) -> Path:
    """只写入传进来的非 None 字段，文件权限强制 0600。"""
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if p.exists():
        cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg.update({k: v for k, v in kw.items() if v is not None})
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    p.chmod(0o600)
    return p


def status() -> dict:
    """给 `ra lit status` 用：只报有没有配，绝不回显密钥本身。"""
    cfg = load()
    return {
        "config_path": str(config_path()),
        "config_exists": config_path().exists(),
        "easyscholar_key": bool(cfg.get("easyscholar_key")),
        "openalex_key": bool(cfg.get("openalex_key")),
        "mailto": cfg.get("mailto"),
    }


def default_categories() -> list[str]:
    """配置里的分类，没配就用兜底的那三个。"""
    cfg = load().get("categories")
    if isinstance(cfg, list) and cfg:
        return [str(c) for c in cfg if str(c).strip()]
    return list(FALLBACK_CATEGORIES)


def categories(known: list[str] | None = None) -> list[str]:
    """已有分类 ∪ 配置的分类，顺序稳定（配置的在前）。"""
    out = default_categories()
    for c in sorted(known or []):
        if c and c not in out:
            out.append(c)
    return out
