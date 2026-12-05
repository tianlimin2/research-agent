import json

import pytest

from rsi import controller


def _proposal(tmp_path, monkeypatch, target, content):
    monkeypatch.setattr(controller, "PROPOSALS", tmp_path)
    d = tmp_path / "p1"
    d.mkdir()
    (d / "new_content").write_text(content, encoding="utf-8")
    prop = {"id": "p1", "metric": "summary.coverage", "target_file": target}
    (d / "proposal.json").write_text(json.dumps(prop), encoding="utf-8")
    return d, prop


def test_workspace_single_file_change(tmp_path, monkeypatch):
    d, prop = _proposal(tmp_path, monkeypatch, "harness/prompts/summarize_card.md", "新的提示词")
    ws = controller._workspace(d, prop)
    assert (ws / "prompts/summarize_card.md").read_text(encoding="utf-8") == "新的提示词"
    assert (ws / "schemas/paper_card.json").exists()


def test_workspace_rejects_frozen(tmp_path, monkeypatch):
    d, prop = _proposal(tmp_path, monkeypatch, "harness/schemas/paper_card.json", "{}")
    with pytest.raises(RuntimeError):
        controller._workspace(d, prop)


def test_gate_math():
    assert controller._better("summary.coverage", 0.80, 0.70, 0.05)
    assert not controller._better("summary.coverage", 0.72, 0.70, 0.05)  # 在噪声带内
    assert controller._better("summary.hallucination_rate", 0.01, 0.05, 0.0)  # 越小越好
    assert controller._worse("summary.hallucination_rate", 0.05, 0.01, 0.0)


def test_merge_requires_passed(tmp_path, monkeypatch):
    _proposal(tmp_path, monkeypatch, "harness/prompts/summarize_card.md", "x")
    with pytest.raises(RuntimeError):
        controller.merge("p1", commit=False)
