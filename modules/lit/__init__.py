"""文献管理：Obsidian Markdown 为真相源，SQLite 为索引与缓存。

分三层（见 docs/文献管理指南.md）：
  1. Obsidian 交互层  docs/literature/Literature.base + .obsidian/
  2. 确定性工具层    本包 + `ra lit ...`
  3. Skill 编排层    skills/literature/

与研究线（modules/retriever、modules/parser、modules/kb）共用同一个 kb sqlite：
文献条目的 doi 与 papers.doi 对齐，`ra lit search` 能顺带报出该篇是否已有研究卡片。
"""
from __future__ import annotations

from .store import LitStore

__all__ = ["LitStore"]
