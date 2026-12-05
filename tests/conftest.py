import pytest

from modules.agent import runtime


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("RA_KB_PATH", str(tmp_path / "kb.sqlite"))
    monkeypatch.setenv("RA_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("RA_TRACES_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("RA_LIT_DIR", str(tmp_path / "literature"))
    monkeypatch.setenv("RA_LIT_CONFIG", str(tmp_path / "lit.json"))
    monkeypatch.setenv("RA_OBSIDIAN_DIR", str(tmp_path / "obsidian"))
    monkeypatch.setenv("RA_LIT_EXPLAIN_DIR", str(tmp_path / "lit_explain"))
    monkeypatch.delenv("RA_HARNESS_DIR", raising=False)
    monkeypatch.delenv("RA_EXECUTOR", raising=False)
    for v in ("RA_LIT_EASYSCHOLAR_KEY", "RA_LIT_OPENALEX_KEY", "RA_LIT_MAILTO"):
        monkeypatch.delenv(v, raising=False)
    yield
    runtime.set_backend(None)


class FakeAgent:
    """替身无头 agent：按任务类型依次返回预设输出；记录收到的提示词。"""

    def __init__(self, responses: dict[str, list]):
        self.responses = {k: list(v) for k, v in responses.items()}
        self.calls = []

    def __call__(self, spec, prompt):
        self.calls.append({"kind": spec.kind, "prompt": prompt})
        queue = self.responses[spec.kind]
        out = queue.pop(0) if len(queue) > 1 else queue[0]
        return out(prompt) if callable(out) else out


@pytest.fixture
def fake_agent():
    def make(responses):
        f = FakeAgent(responses)
        runtime.set_backend(f)
        return f

    return make
