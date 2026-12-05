import pytest

from core import runner
from core.frozen import is_frozen, is_mutable


@pytest.mark.parametrize("path", ["harness/prompts/summarize_card.md", "harness/tools/literature_sources.md", "harness/routing.yaml"])
def test_mutable(path):
    assert is_mutable(path) and not is_frozen(path)


@pytest.mark.parametrize("path", ["harness/schemas/paper_card.json", "core/validators/spans.py", "eval/holdout/summary.jsonl",
                                  "core/judge.py", "rsi/controller.py", "modules/pipeline.py"])
def test_not_mutable(path):
    assert not is_mutable(path)


def test_holdout_locked():
    with pytest.raises(runner.HoldoutLocked):
        runner.run_suite("summary", "holdout")
