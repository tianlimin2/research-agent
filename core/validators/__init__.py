from .result import ValidationResult
from .spans import validate_span, validate_spans
from .paper_card import validate_paper_card
from .glossary import validate_glossary_entry, check_glossary_transition
from .translation import validate_translation_unit, term_consistency

__all__ = [
    "ValidationResult",
    "validate_span",
    "validate_spans",
    "validate_paper_card",
    "validate_glossary_entry",
    "check_glossary_transition",
    "validate_translation_unit",
    "term_consistency",
]
