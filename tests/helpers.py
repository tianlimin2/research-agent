from pathlib import Path

from modules.parser.jats import parse_jats

FIXTURES = Path(__file__).parent / "fixtures"


def sample_doc():
    return parse_jats((FIXTURES / "sample_jats.xml").read_bytes())


def sid(doc, needle):
    """找到包含 needle 的句级 span id。"""
    return next(s["id"] for s in doc.sentences() if needle in s["text"])


def good_card_output(doc):
    return {
        "question": {"value": "种子诱导的纤维是否继承种子的折叠", "spans": [sid(doc, "Whether seeding")], "open_question": None},
        "method": {"value": "cryo-EM 成像与 RELION 4.0 螺旋重构", "spans": [sid(doc, "300 kV"), sid(doc, "RELION")], "open_question": None},
        "key_result": {"value": "种子诱导纤维在 3.1 Å 分辨率下与种子折叠一致", "spans": [sid(doc, "3.1")], "open_question": None},
        "limitation": {"value": "样本仅限单一蛋白", "spans": [sid(doc, "sample size")], "open_question": None},
        "confidence": 0.8, "relevance": None, "concepts": ["amyloid polymorphism", "seeding"], "methods_used": ["cryo-em"],
    }
