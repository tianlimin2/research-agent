"""M2 获取与解析。"""
from .document import DocBuilder, ParsedDoc, split_sentences
from .fetch import fetch_document
from .jats import parse_jats
from .pdf import parse_pdf
from .tei import parse_tei

__all__ = ["DocBuilder", "ParsedDoc", "split_sentences", "fetch_document", "parse_jats", "parse_pdf", "parse_tei"]
