"""PDF 归档：按文章英文原题重命名，放进 papers/<分类>/。

版权文件一律不进 Git（.gitignore 忽略 /docs/literature/papers/），所以这里只做
本地文件操作，不做任何上传。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from core.frozen import REPO_ROOT

from . import config
from .notes import safe_filename


def pdf_filename(title: str, *, suffix: str = "", ext: str = ".pdf") -> str:
    base = safe_filename(title, ext="")
    return f"{base}{(' - ' + suffix) if suffix else ''}{ext}"


def category_dir(category: str | None) -> Path:
    return config.papers_dir() / (category or "未分类")


def rel(p: str | Path) -> str:
    """转成仓库相对路径再存库，便于换机器和进 Git 的笔记互相对应。"""
    p = Path(p)
    try:
        return str(p.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        return str(p)


def abs_(p: str | Path | None) -> Path | None:
    if not p:
        return None
    q = Path(p)
    return q if q.is_absolute() else REPO_ROOT / q


def store(src: str | Path, title: str, category: str | None, *, move: bool = False,
          suffix: str = "", overwrite: bool = False) -> Path:
    """把 src 放进 papers/<分类>/<英文原题>.pdf，返回目标绝对路径。"""
    s = Path(src).expanduser()
    if not s.is_file():
        raise FileNotFoundError(f"{s} 不存在")
    d = category_dir(category)
    d.mkdir(parents=True, exist_ok=True)
    dst = d / pdf_filename(title, suffix=suffix, ext=s.suffix.lower() or ".pdf")
    if dst.exists() and not overwrite and dst.resolve() != s.resolve():
        stem, ext = dst.stem, dst.suffix
        for i in range(2, 100):
            alt = d / f"{stem} ({i}){ext}"
            if not alt.exists():
                dst = alt
                break
    if dst.resolve() == s.resolve():
        return dst
    shutil.move(str(s), dst) if move else shutil.copy2(s, dst)
    return dst


def relocate(current: str | Path | None, title: str, new_category: str | None) -> Path | None:
    """换分类时把已归档的 PDF 搬到新分类目录。文件不在就返回 None。"""
    p = abs_(current)
    if p is None or not p.is_file():
        return None
    target_dir = category_dir(new_category)
    if p.parent.resolve() == target_dir.resolve():
        return p
    return store(p, title, new_category, move=True)


def retitle(current: str | Path | None, new_title: str, category: str | None) -> Path | None:
    """英文原题变了（例如先用占位标题入库）时重命名已归档文件。"""
    p = abs_(current)
    if p is None or not p.is_file():
        return None
    dst = category_dir(category) / pdf_filename(new_title, ext=p.suffix)
    if dst.resolve() == p.resolve():
        return p
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(f"{dst.name} 已存在")
    p.rename(dst)
    return dst


def find(title: str, category: str | None) -> Path | None:
    """按英文原题在分类目录里找已存在的 PDF（reindex 用）。"""
    d = category_dir(category)
    if not d.is_dir():
        return None
    want = pdf_filename(title).lower()
    for p in d.iterdir():
        if p.is_file() and p.name.lower() == want:
            return p
    stem = safe_filename(title, ext="").lower()
    for p in sorted(d.iterdir()):
        if p.is_file() and p.suffix.lower() == ".pdf" and p.stem.lower().startswith(stem[:60]):
            return p
    return None


def inventory() -> list[Path]:
    d = config.papers_dir()
    return sorted(p for p in d.rglob("*") if p.is_file() and not p.name.startswith(".")) if d.is_dir() else []


def page_count(pdf: str | Path) -> int | None:
    try:
        import pymupdf as fitz            # pymupdf >= 1.24 的新名字，避免 fitz 的 FutureWarning
    except ImportError:                   # pragma: no cover
        import fitz

    try:
        with fitz.open(pdf) as doc:
            return doc.page_count
    except Exception:
        return None


def page_text(pdf: str | Path, page: int) -> str:
    """1 起算的页码。lit-explain 核验原文引文与页码时用。"""
    try:
        import pymupdf as fitz            # pymupdf >= 1.24 的新名字，避免 fitz 的 FutureWarning
    except ImportError:                   # pragma: no cover
        import fitz

    with fitz.open(pdf) as doc:
        if not 1 <= page <= doc.page_count:
            raise IndexError(f"页码 {page} 超出 1..{doc.page_count}")
        return re.sub(r"[ \t]+", " ", doc[page - 1].get_text())
