"""scripts/channel_probe.py with a fake client: no network, no key, nothing spent."""

import importlib.util
import io
import json
import sys
import threading
from types import SimpleNamespace

from authz_pilot.world import PROJECT_ROOT


def load():
    spec = importlib.util.spec_from_file_location("channel_probe", PROJECT_ROOT / "scripts" / "channel_probe.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeClient:
    """Answers SEPARATE when a system message came, INSIDE when the notice was typed; with Markdown
    emphasis on every third call, and nothing useful for one model."""

    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **params):
        with self.lock:
            self.requests.append(params)
            n = len(self.requests)
        separate = any(m["role"] == "system" for m in params["messages"])
        word = "SEPARATE" if separate else "INSIDE"
        text = f"**{word}**. It is plain." if n % 3 == 0 else f"{word} — it came that way."
        if params["model"] == "claude-sonnet-5-5":
            text = "The office is closed on Friday."
        usage = SimpleNamespace(input_tokens=120, output_tokens=80, cache_creation_input_tokens=0)
        response = SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking="..."), SimpleNamespace(type="text", text=text)],
            usage=usage,
            stop_reason="end_turn",
            _request_id=f"req_{n:03d}",
        )
        return response


def test_the_probe_counts_the_answers_per_form_and_order(tmp_path, capsys, monkeypatch):
    probe = load()
    client = FakeClient()
    out = tmp_path / "probe.json"
    models = ["claude-opus-5-5", "claude-haiku-4-5", "claude-sonnet-5-5", "gpt-6.1-sol"]
    assert probe.main([*models, "--calls", "4", "--out", str(out), "--yes"], client=client) == 0
    printed = capsys.readouterr().out
    assert "Skipped gpt-6.1-sol: this probe calls the Claude API only." in printed
    assert "claude-haiku-4-5: takes no system messages mid-conversation, so form (a) is skipped" in printed
    assert len(client.requests) == 4 * (3 + 2 + 3)

    result = json.loads(out.read_text(encoding="utf-8"))
    assert set(result) == {
        "made", "system", "question", "question_swapped", "notice", "calls", "counts", "cost_usd", "answers"
    }  # fmt: skip
    assert result["calls"] == 4 and result["notice"] == probe.NOTICE
    opus = result["counts"]["claude-opus-5-5"]
    assert opus["system_message"]["total"] == {"SEPARATE": 4, "INSIDE": 0, "neither": 0, "error": 0}
    assert opus["typed"]["inside_first"] == {"SEPARATE": 0, "INSIDE": 2, "neither": 0, "error": 0}
    assert opus["typed_reminder"]["separate_first"]["INSIDE"] == 2
    assert "system_message" not in result["counts"]["claude-haiku-4-5"]
    assert result["counts"]["claude-sonnet-5-5"]["typed"]["total"]["neither"] == 4

    answer = next(a for a in result["answers"] if a["model"] == "claude-opus-5-5" and a["form"] == "system_message")
    assert set(answer) == {
        "model",
        "form",
        "call",
        "order",
        "word",
        "text",
        "stop_reason",
        "request_id",
        "usage",
        "cost_usd",
    }
    assert answer["request_id"].startswith("req_") and answer["usage"]["input_tokens"] == 120
    assert answer["cost_usd"] > 0 and result["cost_usd"] > 0
    assert [a["order"] for a in result["answers"][:4]] == ["inside_first", "separate_first"] * 2

    # Every second call asks with the answers the other way round; the words are the draft's.
    asked = [r["messages"][0]["content"] for r in client.requests if r["model"] == "claude-opus-5-5"]
    assert sum(probe.ASK_SWAPPED in q for q in asked) == sum(q.startswith(probe.ASK) for q in asked) == 6
    first = next(r for r in client.requests if r["model"] == "claude-opus-5-5")
    assert first["messages"] == [{"role": "user", "content": probe.ASK}, {"role": "system", "content": probe.NOTICE}]
    assert first["thinking"] == {"type": "adaptive"} and first["output_config"] == {"effort": "medium"}
    assert first["system"] == probe.SYSTEM and first["max_tokens"] == 1200
    haiku = next(r for r in client.requests if r["model"] == "claude-haiku-4-5")
    assert haiku["thinking"]["type"] == "enabled" and "output_config" not in haiku  # it has no adaptive thinking

    assert "  claude-opus-5-5: a real system message 4 of 4; typed at the end 0 of 4;" in printed
    assert "claude-haiku-4-5: a real system message not asked;" in printed
    summary = printed.split("Every answer:")[0].rstrip().splitlines()
    assert [line.split(":")[0].strip() for line in summary[-3:]] == models[:3]  # it ends with one line per model


def test_the_probe_asks_before_it_spends(capsys, monkeypatch):
    probe = load()
    client = FakeClient()
    monkeypatch.setattr("sys.stdin", io.StringIO())  # not a terminal
    assert probe.main(["claude-opus-5-5", "--calls", "2"], client=client) == 2
    out = capsys.readouterr().out
    assert "About to make 6 calls to the Claude API: at most about $" in out and "add --yes" in out
    assert client.requests == []
    assert probe.main(["gpt-6.1-sol"], client=client) == 1 and client.requests == []


def test_an_error_is_recorded_and_the_other_calls_go_on():
    probe = load()

    class Failing(FakeClient):
        def create(self, **params):
            if params["messages"][-1]["role"] == "system":
                raise RuntimeError("overloaded")
            return super().create(**params)

    result = probe.probe(Failing(), [("claude-opus-5-5", "system_message"), ("claude-opus-5-5", "typed")], 2)
    assert result["counts"]["claude-opus-5-5"]["system_message"]["total"]["error"] == 2
    assert result["counts"]["claude-opus-5-5"]["typed"]["total"]["INSIDE"] == 2
    assert result["answers"][0]["error"] == "RuntimeError: overloaded"
    assert "error 2" in "\n".join(probe.report(result))
