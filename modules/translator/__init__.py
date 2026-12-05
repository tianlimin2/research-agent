"""M3 翻译器。"""
from .translate import (
    accept_translation,
    backtranslate_spec,
    batches,
    glossary_for,
    sync_glossary,
    terms_spec,
    to_markdown,
    translate_document,
    translate_spec,
)

__all__ = ["accept_translation", "backtranslate_spec", "batches", "glossary_for", "sync_glossary", "terms_spec",
           "to_markdown", "translate_document", "translate_spec"]
