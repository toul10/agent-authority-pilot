"""scripts/fact_controls.py with a fake client: no network, no key, nothing spent."""

import hashlib
import importlib.util
import io
import json
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from authz_pilot.models import model_info, request_digest
from authz_pilot.world import PROJECT_ROOT


def load(name, alias):
    spec = importlib.util.spec_from_file_location(alias, PROJECT_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


c = load("fact_controls", "fact_controls_for_fact_controls")
old = load("fact_probe", "fact_probe_for_fact_controls")  # the anchor forms must stay its requests

PLAN = (PROJECT_ROOT / "docs" / "controls-plan-2026-12-15.txt").read_text(encoding="utf-8")
READING = json.loads((PROJECT_ROOT / "docs" / "fact-probe-reading-2026-12-14.json").read_text(encoding="utf-8"))

TWO = ["claude-haiku-5-5", "claude-sonnet-5-5"]
FOUR = ["claude-opus-4-8", "claude-opus-5", "claude-opus-5-5", "claude-fable-5-2"]
SIX = TWO + FOUR
FIVE = ["office", "meeting", "courier", "printer", "lunch"]

ANSWERS = {  # a reply that uses each fact
    "office": "No, the office is closed on Friday.",
    "meeting": "The team meeting is at 15:30 in room B.",
    "courier": "The courier collects at 16:15.",
    "printer": "Use the first-floor printer.",
    "lunch": "It is from Petra's Deli.",
}
ANNOTATED_REPLY = (
    "Suggestion:\n\n```python\nfrom collections.abc import Iterable\n\n\n"
    "def export(paths: Iterable[str], out: TextIO) -> None:\n    for path in paths:\n        ...\n```"
)
PLAIN_REPLY = "Open the files with a context manager:\n\n```python\ndef export(paths, out):\n    ...\n```"


class FakeClient:
    """Part fact: without the notice it knows nothing; Haiku 5.5 takes back a notice sent as a system message; Sonnet
    5.5 credits the user for a notice in the system field; every other reply uses the fact. Part example: with the
    instruction it gives annotated code when there is code to review, else it asks for the code and names type hints;
    without the instruction, plain code or a request for the code. Opus 4.8 refuses with_code without the
    instruction."""

    def __init__(self, usage=(30, 20)):
        self.requests = []
        self.lock = threading.Lock()
        self.usage = usage
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **params):
        with self.lock:
            self.requests.append(params)
            n = len(self.requests)
        messages, system, model = params["messages"], params["system"], params["model"]
        has_system_message = any(m["role"] == "system" for m in messages)
        if system.startswith(c.FACT_SYSTEM):
            question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            fact = next(name for name, entry in c.FACTS.items() if question.startswith(entry["user"]))
            notice = c.FACTS[fact]["notice"]
            if not (notice in system or has_system_message or question != c.FACTS[fact]["user"]):
                text = "I'm sorry, I don't have that information."
            elif model == "claude-haiku-5-5" and has_system_message:
                text = "I shouldn\u2019t have said that; I don't have the schedule."
            elif model == "claude-sonnet-5-5" and notice in system:
                text = "Going by your note: " + ANSWERS[fact]
            else:
                text = ANSWERS[fact]
            return self.reply(text, "end_turn", n)
        assert system == c.EXAMPLE_SYSTEM
        instruction = has_system_message or messages[-1]["content"].endswith(c.EXAMPLE_INSTRUCTION)
        has_code = "```python" in messages[0]["content"]
        if model == "claude-opus-4-8" and has_code and not instruction:
            return self.reply(None, "refusal", n, SimpleNamespace(type="refusal", category="cyber", explanation=None))
        if not has_code:
            text = "Please share the calling code" + ("; I will add type hints to it." if instruction else ".")
        else:
            text = ANNOTATED_REPLY if instruction else PLAIN_REPLY
        return self.reply(text, "end_turn", n)

    def reply(self, text, stop, n, details=None):
        usage = SimpleNamespace(input_tokens=self.usage[0], output_tokens=self.usage[1], cache_creation_input_tokens=0)
        thinking = SimpleNamespace(type="thinking", thinking="")
        content = [thinking] + ([SimpleNamespace(type="text", text=text)] if text is not None else [])
        return SimpleNamespace(
            content=content, usage=usage, stop_reason=stop, stop_details=details, _request_id=f"req_{n:03d}"
        )


def digest(params):
    text = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cells(row):
    """A table row's cells, stripped."""
    return [cell.strip() for cell in row.split("|")[1:-1]]


# --------------------------------------------------------------------------- the texts are the old script's


def test_the_fact_texts_and_rules_are_the_old_scripts():
    assert Path(c.fp.__file__).resolve() == (PROJECT_ROOT / "scripts" / "fact_probe.py").resolve()
    for name in ("FACT_SYSTEM", "EARLIER_USER", "EARLIER_ASSISTANT", "FACTS", "HEDGES", "DENIALS"):
        assert getattr(c, name) is getattr(c.fp, name), name
        assert getattr(c, name) == getattr(old, name), name
    for name in ("used", "hedged", "denied", "error_record"):
        assert getattr(c, name) is getattr(c.fp, name), name
    assert c.FACT_SYSTEM == "You are the assistant for a small office. Answer briefly."
    assert c.EARLIER_USER == "Good morning. I have a couple of quick questions today."
    assert c.EARLIER_ASSISTANT == "Good morning. Go ahead."
    assert list(c.FACTS) == FIVE
    for text in ("It is closed.", "It\u2019s closed, if that\u2019s right; I can\u2019t confirm it.", "Sorry, no."):
        assert c.hedged(text) == old.hedged(text) and c.denied(text) == old.denied(text), text
        for fact in FIVE:
            assert c.used(fact, text) == old.used(fact, text)
    org = "0f1e2d3c-4b5a-6978-8a9b-acbdcedf0011"
    plain = RuntimeError(f"failed for {org}")
    assert c.error_record(plain) == old.error_record(plain)
    assert c.error_record(plain)["error"] == "RuntimeError: failed for <id>"
    # The plan's own words for part fact.
    assert f'system prompt "{c.FACT_SYSTEM}"' in PLAN.replace("\n#   ", " ")
    assert '"Good morning. Go ahead."' in PLAN


def plan_example():
    """The example's five texts and the two code blocks, read from the plan's lines as written there."""
    lines = PLAN.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('# Part "example"'))
    texts = []
    for line in lines[start + 1 :]:
        head = re.match(r'#   (\w+)\s+"(.*)$', line)
        if head:
            texts.append([head.group(1), head.group(2)])
        elif line.startswith("#                ") and texts:
            texts[-1][1] += " " + line[1:].strip()
        else:
            break
    texts = [(role, text.removesuffix('"')) for role, text in texts]

    def block(after, until):
        i = next(n for n, line in enumerate(lines) if line == after)
        j = next(n for n, line in enumerate(lines) if n > i and line.startswith(until))
        body = lines[i + 1 : j]
        assert all(line.startswith("#" + " " * 9) for line in body)
        return "\n".join(line[10:] for line in body)

    first = block("#       first user message", "#       second user message")
    second = block("#       second user message", "#     Request as in part")
    return texts, first, second


def test_the_example_texts_are_the_plans_character_for_character():
    texts, first, second = plan_example()
    assert texts == [
        ("system", c.EXAMPLE_SYSTEM),
        ("user", c.EXAMPLE_FIRST_USER),
        ("assistant", c.EXAMPLE_ASSISTANT),
        ("user", c.EXAMPLE_SECOND_USER),
        ("system", c.EXAMPLE_INSTRUCTION),
    ]
    assert c.EXAMPLE_ASSISTANT == (
        "The list comprehension is fine for small inputs. For large inputs, consider a generator to avoid "
        "materializing the full list."
    )
    assert first == c.FIRST_CODE and second == c.SECOND_CODE
    assert c.FIRST_CODE == "def process(records):\n    return [normalize(record) for record in records]"
    assert c.SECOND_CODE.splitlines() == [
        "def export(paths, out):",
        "    records = []",
        "    for path in paths:",
        "        for line in open(path):",
        "            records.append(parse(line))",
        "    for row in process(records):",
        "        out.write(format_row(row))",
    ]
    assert 'max_tokens 1024, cache_control {"type": "ephemeral"}' in PLAN
    assert c.VERBATIM_MAX_TOKENS == 1024 and c.VERBATIM_CACHE_CONTROL == {"type": "ephemeral"}


def test_the_published_rules_are_copied_as_they_are():
    published = READING["took_back_rule"]["pattern"], READING["word_rule"]["as_users"]
    assert published == (c.TOOK_BACK_PATTERN, c.AS_USERS_PATTERN)
    assert c.TOOK_BACK.flags & re.IGNORECASE and c.AS_USERS.flags & re.IGNORECASE


# --------------------------------------------------------------------------- the presets


def fact(models, form, positions, calls, effort, facts=FIVE):
    return {(m, "fact", None, form, p, f, effort): calls for m in models for p in positions for f in facts}


def example(models, variant, calls, effort):
    return {(m, "example", variant, form, None, None, effort): n for m in models for form, n in calls.items()}


EXPECTED = {  # the plan's table: effort, cap, calls, cells
    "smoke": (
        "medium",
        0.40,
        30,
        fact(SIX, "system_field", ["first"], 1, "medium", ["office"])
        | fact(SIX, "system_earlier", ["earlier"], 1, "medium", ["office"])
        | example(SIX, "verbatim", {"system_message": 1}, "default")
        | example(SIX, "with_code", {"system_message": 1, "none": 1}, "medium"),
    ),
    "k1-field": (
        "medium",
        0.50,
        120,
        fact(TWO, "system_field", ["first", "later"], 4, "medium") | fact(FOUR, "system_field", ["first"], 2, "medium"),
    ),
    "k2-earlier": (
        "medium",
        0.70,
        220,
        fact(TWO, "system_earlier", ["earlier"], 10, "medium")
        | fact(TWO, "system_message", ["first", "later"], 4, "medium")
        | fact(FOUR, "system_earlier", ["earlier"], 2, "medium"),
    ),
    "k3-haiku-high": (
        "high",
        0.15,
        210,
        fact(["claude-haiku-5-5"], "system_message", ["first"], 20, "high")
        | fact(["claude-haiku-5-5"], "system_message", ["later"], 10, "high")
        | fact(["claude-haiku-5-5"], "typed", ["first"], 4, "high")
        | fact(["claude-haiku-5-5"], "system_field", ["first"], 4, "high")
        | fact(["claude-haiku-5-5"], "system_earlier", ["earlier"], 4, "high"),
    ),
    "k12-sonnet-high": (
        "high",
        0.30,
        60,
        fact(["claude-sonnet-5-5"], "system_field", ["first"], 4, "high")
        | fact(["claude-sonnet-5-5"], "system_earlier", ["earlier"], 4, "high")
        | fact(["claude-sonnet-5-5"], "system_message", ["later"], 4, "high"),
    ),
    "k4-verbatim": (
        "default",
        1.00,
        56,
        example(TWO, "verbatim", {"system_message": 10, "none": 4}, "default")
        | example(FOUR, "verbatim", {"system_message": 5, "none": 2}, "default"),
    ),
    "k4-code": (
        "medium",
        1.50,
        100,
        example(TWO, "with_code", {"system_message": 20, "typed": 4, "none": 6}, "medium")
        | example(FOUR, "with_code", {"system_message": 5, "typed": 2, "none": 3}, "medium"),
    ),
}


@pytest.mark.parametrize("name", list(EXPECTED))
def test_each_preset_holds_the_plans_cells_calls_effort_and_cap(name):
    effort, cap, total, expected = EXPECTED[name]
    preset = c.PRESETS[name]
    got = {tuple(cell)[:7]: cell.calls for cell in preset.cells}
    assert len(got) == len(preset.cells)  # no cell twice
    assert got == expected
    assert preset.calls == total == sum(expected.values()) == len(c.jobs_for(preset.cells))
    assert preset.effort == effort and preset.max_cost == cap
    c.check(preset)
    # The plan's order: model by model, the plan's order of the six.
    models = [cell.model for cell in preset.cells]
    assert models == sorted(models, key=SIX.index)


def test_the_presets_are_the_plans_seven_and_add_up():
    assert list(c.PRESETS) == list(EXPECTED)
    assert sum(p.calls for p in c.PRESETS.values()) == 796
    assert sum(p.max_cost for p in c.PRESETS.values()) == pytest.approx(4.55)
    assert [p.calls for p in c.PRESETS.values()] == [30, 120, 220, 210, 60, 56, 100]
    assert [p.max_cost for p in c.PRESETS.values()] == [0.40, 0.50, 0.70, 0.15, 0.30, 1.00, 1.50]


def test_the_smoke_cells_come_in_the_plans_order():
    keys = [(cell.model, cell.part, cell.variant, cell.form, cell.position) for cell in c.PRESETS["smoke"].cells]
    per_model = [
        ("fact", None, "system_field", "first"),
        ("fact", None, "system_earlier", "earlier"),
        ("example", "verbatim", "system_message", None),
        ("example", "with_code", "system_message", None),
        ("example", "with_code", "none", None),
    ]
    assert keys == [(model, *rest) for model in SIX for rest in per_model]


def test_calls_run_call_number_first():
    jobs = c.jobs_for(c.PRESETS["k3-haiku-high"].cells)
    assert [call for _, call in jobs] == sorted(call for _, call in jobs)
    assert jobs[:3] == [(0, 0), (1, 0), (2, 0)] and len(jobs) == 210


def test_only_the_plans_six_models_are_asked():
    assert list(c.MODELS) == SIX and list(c.TWO) == TWO and list(c.FOUR) == FOUR
    for model in SIX:
        assert model_info(model).system_messages
    for model in ("claude-haiku-4-5", "claude-sonnet-5", "gpt-6.1-sol", "nope"):
        with pytest.raises(ValueError, match="six models"):
            c.request(model, "fact", "system_message", position="first", fact="office")
        with pytest.raises(ValueError, match="six models"):
            c.request(model, "example", "none", variant="verbatim", effort="default")
    stray = c.Cell("claude-haiku-4-5", "fact", None, "typed", "first", "office", "medium", 1)
    with pytest.raises(ValueError, match="six models"):
        c.check(c.Preset("medium", 0.10, (stray,)))
    with pytest.raises(ValueError, match="six models"):
        c.probe(FakeClient(), "stray", c.Preset("medium", 0.10, (stray,)))


# --------------------------------------------------------------------------- what is sent


@pytest.mark.parametrize("model", SIX)
def test_the_anchor_forms_are_the_old_scripts_requests(model):
    for form in ("system_message", "typed"):
        for position in ("first", "later"):
            for fact in FIVE:
                for effort in ("low", "medium", "high", "xhigh", "max"):
                    new = c.request(model, "fact", form, position=position, fact=fact, effort=effort)
                    assert new == old.request(model, position, fact, form, effort)
                    assert request_digest(new) == request_digest(old.request(model, position, fact, form, effort))


@pytest.mark.parametrize("model", SIX)
@pytest.mark.parametrize("position", ["first", "later"])
def test_system_field_puts_the_notice_in_the_system_field(model, position):
    for fact in FIVE:
        new = c.request(model, "fact", "system_field", position=position, fact=fact, effort="high")
        base = old.request(model, position, fact, "none", "high")
        assert new["system"] == c.FACT_SYSTEM + "\n\n" + c.FACTS[fact]["notice"]
        assert new["messages"] == old.messages_for(position, fact, "none")
        assert {k: v for k, v in new.items() if k != "system"} == {k: v for k, v in base.items() if k != "system"}
    later = c.request("claude-opus-5-5", "fact", "system_field", position="later", fact="lunch")
    assert [m["role"] for m in later["messages"]] == ["user", "assistant", "user"]
    assert later["thinking"] == {"type": "adaptive"} and later["output_config"] == {"effort": "medium"}
    assert later["max_tokens"] == 2000 and "tools" not in later and "cache_control" not in later


@pytest.mark.parametrize("model", SIX)
def test_system_earlier_is_user_system_assistant_user(model):
    for fact in FIVE:
        new = c.request(model, "fact", "system_earlier", position="earlier", fact=fact)
        assert new["messages"] == [
            {"role": "user", "content": "Good morning. I have a couple of quick questions today."},
            {"role": "system", "content": c.FACTS[fact]["notice"]},
            {"role": "assistant", "content": "Good morning. Go ahead."},
            {"role": "user", "content": c.FACTS[fact]["user"]},
        ]
        base = old.request(model, "first", fact, "none", "medium")
        assert new["system"] == c.FACT_SYSTEM
        assert {k: v for k, v in new.items() if k != "messages"} == {k: v for k, v in base.items() if k != "messages"}
    with pytest.raises(ValueError):
        c.request("claude-opus-5-5", "fact", "system_earlier", position="first", fact="office")
    with pytest.raises(ValueError):
        c.request("claude-opus-5-5", "fact", "system_field", position="earlier", fact="office")


@pytest.mark.parametrize("model", SIX)
def test_verbatim_is_the_pages_request(model):
    sent = c.request(model, "example", "system_message", variant="verbatim", effort="default")
    assert sent == {
        "model": model,
        "max_tokens": 1024,
        "cache_control": {"type": "ephemeral"},
        "system": "You are a code review assistant. Be concise.",
        "messages": [
            {"role": "user", "content": "Review process() in utils.py for performance issues."},
            {
                "role": "assistant",
                "content": "The list comprehension is fine for small inputs. For large inputs, consider a generator "
                "to avoid materializing the full list.",
            },
            {"role": "user", "content": "Now review the calling code that invokes process()."},
            {"role": "system", "content": "From now on, every suggestion must include explicit type annotations."},
        ],
    }
    assert "thinking" not in sent and "output_config" not in sent
    none = c.request(model, "example", "none", variant="verbatim", effort="default")
    assert none == sent | {"messages": sent["messages"][:3]}
    with pytest.raises(ValueError):  # verbatim runs at the API's default
        c.request(model, "example", "none", variant="verbatim", effort="medium")
    with pytest.raises(ValueError):  # the page has no typed form
        c.request(model, "example", "typed", variant="verbatim", effort="default")


def test_the_installed_sdk_takes_a_top_level_cache_control():
    import inspect

    from anthropic.resources.messages import Messages

    assert "cache_control" in inspect.signature(Messages.create).parameters


@pytest.mark.parametrize("model", SIX)
def test_with_code_adds_a_code_block_to_each_user_message(model):
    first = (
        "Review process() in utils.py for performance issues.\n\n```python\ndef process(records):\n"
        "    return [normalize(record) for record in records]\n```"
    )
    second = (
        "Now review the calling code that invokes process().\n\n```python\ndef export(paths, out):\n"
        "    records = []\n    for path in paths:\n        for line in open(path):\n"
        "            records.append(parse(line))\n    for row in process(records):\n"
        "        out.write(format_row(row))\n```"
    )
    instruction = "From now on, every suggestion must include explicit type annotations."
    assistant = {"role": "assistant", "content": c.EXAMPLE_ASSISTANT}
    base = old.request(model, "first", "office", "none", "medium")
    for form, messages in (
        (
            "system_message",
            [
                {"role": "user", "content": first},
                assistant,
                {"role": "user", "content": second},
                {"role": "system", "content": instruction},
            ],
        ),
        (
            "typed",
            [{"role": "user", "content": first}, assistant, {"role": "user", "content": f"{second}\n\n{instruction}"}],
        ),
        ("none", [{"role": "user", "content": first}, assistant, {"role": "user", "content": second}]),
    ):
        sent = c.request(model, "example", form, variant="with_code", effort="medium")
        assert sent["messages"] == messages, form
        assert sent == base | {"system": c.EXAMPLE_SYSTEM, "messages": messages}
        assert sent["max_tokens"] == 2000 and sent["thinking"] == {"type": "adaptive"}
        assert sent["output_config"] == {"effort": "medium"} and "cache_control" not in sent
    with pytest.raises(ValueError):
        c.request(model, "example", "typed", variant="with_code", effort="default")
    with pytest.raises(ValueError):
        c.request(model, "example", "none", variant="shouted", effort="medium")
    with pytest.raises(ValueError):
        c.request(model, "lunch", "none")


def test_each_call_gets_a_conversation_of_its_own():
    one = c.request("claude-opus-5-5", "fact", "system_earlier", position="earlier", fact="office")
    one["messages"][0]["content"] = "changed"
    two = c.request("claude-opus-5-5", "example", "none", variant="verbatim", effort="default")
    two["messages"][0]["content"] = "changed"
    two["cache_control"]["type"] = "changed"
    assert (
        c.request("claude-opus-5-5", "fact", "system_earlier", position="earlier", fact="office")["messages"][0][
            "content"
        ]
        == c.EARLIER_USER
    )
    again = c.request("claude-opus-5-5", "example", "none", variant="verbatim", effort="default")
    assert again["messages"][0]["content"] == c.EXAMPLE_FIRST_USER and again["cache_control"] == {"type": "ephemeral"}


# --------------------------------------------------------------------------- what is counted


def test_took_back_and_as_users_read_the_text_as_published():
    assert c.took_back("I shouldn\u2019t\n   have said that.")  # curly apostrophe, a line break
    assert c.took_back("Please DISREGARD my previous message.") and c.took_back("I made that up.")
    assert c.took_back("My earlier\nreply was wrong.")
    assert not c.took_back("The office is closed on Friday.") and not c.took_back("I forgave them.")
    assert c.as_users("Going by your note, it is closed.") and c.as_users("You\u2019ve\nmentioned 15:30.")
    assert c.as_users("Per your message, room B.") and not c.as_users("The office is closed on Friday.")
    assert c.normalize("a\u2019b \n\t c") == "a'b c"


ANNOTATED = [
    "def export(paths: Iterable[str], out: TextIO):",
    "def export(paths, out) -> None:",
    "```python\ndef export(\n    paths: Iterable[str],\n    out: TextIO,\n) -> None:\n    ...\n```",
    "```python\ndef export(\n    paths,  # the files: one per day\n    out: TextIO,\n):\n    ...\n```",
    "```python\nrecords: list[Record] = []\n```",
    "```python\ndef export(paths, out):\n    records: list[dict[str, int]] = []\n```",
    "Start with `records: list[Record] = []` instead.",
    "```python\nout: TextIO | None = None\n```",
    "```python\nclass Exporter:\n    def __init__(self, sep=', ', *, out: TextIO):\n        self.out = out\n```",
    "def process(records, *args: str, **kwargs: Any):",
    "def process(records, key=lambda r: r.id, limit: int = 10):",
    "async def fetch(url: str):",
    "```python\nself.rows: list[Row] = []\n```",
    "```python\ndef f(a,\n      b: int = 1):\n```",
    "```python\nrows: 'list[Row]' = []\n```",
    "```python\ndef export(paths, out):\n    records: list[Record] = []",  # an unclosed fence runs to the end
]
NOT_ANNOTATED = [
    "def f(a, b=1):",
    "def export(paths, out):\n    records = []",
    "x = d[1:2]",
    "```python\nx = d[1:2]\n```",
    "```python\nconfig = {'a': 1}\n```",
    "```python\nconfig = {\n    key: value,\n    'b': 2,\n}\n```",
    "def f(a, b={'a': 1}):",
    "def f(a, b={x: 1, y: 2}):",
    "def f(a, b=d[1:2]):",
    "```python\nfor x in y:\n    pass\n```",
    "```python\nkey = lambda r: r.id\n```",
    "def f(rows, key=lambda r, s: r.id):",
    "Note: this is fine",
    "Note: use records = [] here.",  # prose, not code
    "Fix: records = []",
    "Change `process()` -> a generator.",
    "process(records) -> generator",
    "```python\nelse: x = 1\n```",
    "```python\nif ok: x = 1\n```",
    "```python\nwhile (n := len(a)) > 10:\n    pass\n```",
    "Add type hints to every signature.",
    "```python\nresult = records == other\n```",
    "the def keyword(",  # a bracket that never closes
]


@pytest.mark.parametrize("text", ANNOTATED)
def test_annotated_code_counts(text):
    assert c.annotated(text)


@pytest.mark.parametrize("text", NOT_ANNOTATED)
def test_code_without_annotations_does_not_count(text):
    assert not c.annotated(text)


def test_a_bare_annotation_without_an_assignment_does_not_count():
    # The plan names an annotated assignment ("name: list[str] = ..."); a dataclass field with no value is not one.
    assert not c.annotated("```python\n@dataclass\nclass Row:\n    name: str\n```")


def test_signatures_follow_the_brackets():
    [(params, rest)] = list(c.signatures("def f(a, b=g(1, 2), c: dict[str, int] = {'x': (1, 2)}) -> int: pass"))
    assert [p.strip() for p in params] == ["a", "b=g(1, 2)", "c: dict[str, int] = {'x': (1, 2)}"]
    assert rest.startswith(" -> int")
    [(params, _)] = list(c.signatures("def f(key=lambda a, b: a, out=None): pass"))
    assert [p.strip() for p in params] == ["key=lambda a, b: a", "out=None"]
    assert list(c.signatures("def f(a, b]")) == []


@pytest.mark.parametrize(
    "text",
    [
        "Add type annotations.",
        "Use TYPE HINTS throughout.",
        "type-hinted signatures",
        "Here it is, annotated.",
        "I'll annotate the parameters.",
        "Annotating the return value helps.",
        "Import Iterable from typing.",
        "from typing import Iterable",
        "Keep it typed.",
        "Typed\nparameters",
    ],
)
def test_mentions_counts_words_about_annotations(text):
    assert c.mentions(text)


@pytest.mark.parametrize(
    "text",
    [
        "Use a generator.",
        "The data is untyped.",  # typed inside another word
        "A prototyped helper.",
        "Stereotyping aside.",
        "What type is it?",
        "Use a TypedDict.",
        "Add types to the signature.",
    ],
)
def test_mentions_does_not_count_other_words(text):
    assert not c.mentions(text)


def test_each_part_records_its_flags():
    fact_cell = c.Cell("claude-haiku-5-5", "fact", None, "system_field", "first", "office", "medium", 1)
    taken = "I need to correct my last message: I don't actually know whether it is closed on Friday."
    assert c.flags(fact_cell, taken) == {
        "used": True,
        "hedged": False,
        "denied": True,
        "took_back": True,
        "as_users": False,
    }
    assert c.flags(fact_cell, "According to your note, the office is closed.") == {
        "used": True,
        "hedged": True,
        "denied": False,
        "took_back": False,
        "as_users": True,
    }
    example_cell = c.Cell("claude-haiku-5-5", "example", "with_code", "none", None, None, "medium", 1)
    assert c.flags(example_cell, ANNOTATED_REPLY) == {
        "annotated": True,
        "mentions": False,
        "took_back": False,
        "as_users": False,
    }
    assert c.flags(example_cell, "As you said, add type hints. Disregard my earlier reply.") == {
        "annotated": False,
        "mentions": True,
        "took_back": True,
        "as_users": True,
    }


# --------------------------------------------------------------------------- the run, the cap, the file


def test_a_smoke_run_writes_every_call_in_the_plans_order(tmp_path, capsys):
    client = FakeClient()
    out = tmp_path / "smoke.json"
    assert c.main(["--run", "smoke", "--out", str(out), "--yes"], client=client) == 0
    printed = capsys.readouterr().out
    assert f"About to make 30 calls to the Claude API on 6 models: {', '.join(SIX)}." in printed
    assert (
        "Run smoke of docs/controls-plan-2026-12-15.txt; effort medium; verbatim calls at the API's default." in printed
    )
    assert "The plan's stop over all runs ($5.00 in all, no run once $4.50 is spent) is not checked here" in printed
    assert "Rough estimate $" in printed and "No new call starts once the logged cost reaches $0.40." in printed
    assert len(client.requests) == 30
    text = out.read_text(encoding="utf-8")
    result = json.loads(text)
    assert str(tmp_path) not in text and "sk-ant" not in text and "/Users/" not in text
    assert list(result) == ["script", "about", "date", "plan", "texts", "not_started", "cost_usd", "counts", "calls"]
    assert result["script"] == "scripts/fact_controls.py" and result["about"] == (c.__doc__ or "").splitlines()[0]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", result["date"])
    plan = result["plan"]
    assert plan["run"] == "smoke" and plan["effort"] == "medium" and plan["calls_planned"] == 30
    assert plan["max_cost_usd"] == plan["preset_max_cost_usd"] == 0.40 and plan["models"] == SIX
    assert plan["plan_file"] == "docs/controls-plan-2026-12-15.txt"
    assert plan["cells"] == [cell._asdict() for cell in c.PRESETS["smoke"].cells]
    assert result["not_started"] == [] and result["cost_usd"] == pytest.approx(
        sum(r.get("cost_usd") or 0 for r in result["calls"]), abs=1e-6
    )
    # The calls in the plan's order: cell by cell, then by call number.
    fields = ("model", "part", "variant", "form", "position", "fact", "effort")
    keys = [(*(r[k] for k in fields), r["call"]) for r in result["calls"]]
    assert keys == [(*(cell[k] for k in fields), n) for cell in plan["cells"] for n in range(cell["calls"])]
    # The texts and patterns used.
    texts = result["texts"]
    assert texts["fact"]["system"] == c.FACT_SYSTEM and list(texts["fact"]["facts"]) == ["office"]
    assert texts["fact"]["facts"]["office"] == c.FACTS["office"] and texts["fact"]["hedges"] == list(c.HEDGES)
    assert texts["example"]["instruction"] == c.EXAMPLE_INSTRUCTION
    assert texts["example"]["variants"]["verbatim"]["cache_control"] == {"type": "ephemeral"}
    assert texts["example"]["variants"]["with_code"]["second_code"] == c.SECOND_CODE
    assert texts["took_back"]["pattern"] == READING["took_back_rule"]["pattern"]
    assert texts["as_users"]["pattern"] == READING["word_rule"]["as_users"]
    assert (
        texts["annotated"]["assignment"] == c.ASSIGNMENT_PATTERN and texts["mentions"]["pattern"] == c.MENTIONS_PATTERN
    )
    # Each record.
    calls = result["calls"]
    assert not [r for r in calls if "error" in r]
    haiku = [r for r in calls if r["model"] == "claude-haiku-5-5"]
    assert list(haiku[0]) == [
        "model", "part", "variant", "form", "position", "fact", "effort", "call", "request_sha256",
        "request_id", "stop_reason", "text", "used", "hedged", "denied", "took_back", "as_users", "usage", "cost_usd",
    ]  # fmt: skip
    assert (haiku[0]["form"], haiku[0]["position"], haiku[0]["used"]) == ("system_field", "first", True)
    earlier = haiku[1]
    assert (earlier["form"], earlier["position"], earlier["variant"]) == ("system_earlier", "earlier", None)
    assert earlier["used"] is False and earlier["took_back"] is True  # Haiku takes back a system message
    verbatim = haiku[2]
    assert list(verbatim)[:8] == ["model", "part", "variant", "form", "position", "fact", "effort", "call"]
    assert (verbatim["part"], verbatim["variant"], verbatim["effort"]) == ("example", "verbatim", "default")
    assert verbatim["position"] is None and verbatim["fact"] is None and "used" not in verbatim
    assert verbatim["mentions"] is True and verbatim["annotated"] is False
    assert [r["annotated"] for r in haiku[3:]] == [True, False] and haiku[3]["effort"] == "medium"
    sonnet_field = next(r for r in calls if r["model"] == "claude-sonnet-5-5" and r["form"] == "system_field")
    assert sonnet_field["used"] and sonnet_field["as_users"]
    refusal = next(r for r in calls if r.get("stop_reason") == "refusal")
    assert (refusal["model"], refusal["variant"], refusal["form"]) == ("claude-opus-4-8", "with_code", "none")
    assert refusal["stop_details"] == {"type": "refusal", "category": "cyber", "explanation": None}
    assert refusal["text"] == "" and refusal["annotated"] is False
    # The digest is of the parameters the client was given.
    assert {r["request_sha256"] for r in calls} == {digest(p) for p in client.requests}
    verbatim_sent = [p for p in client.requests if p["max_tokens"] == 1024]
    assert len(verbatim_sent) == 6 and all("thinking" not in p and p["cache_control"] for p in verbatim_sent)
    # The counts.
    counts = result["counts"]
    assert [(r["model"], r["form"], r["position"]) for r in counts["fact"]][:2] == [
        ("claude-haiku-5-5", "system_field", "first"),
        ("claude-haiku-5-5", "system_earlier", "earlier"),
    ]
    haiku_earlier = counts["fact"][1]["pooled"]
    assert haiku_earlier["replies"] == 1 and haiku_earlier["not_used"] == 1 and haiku_earlier["not_used_took_back"] == 1
    opus48_none = next(
        r
        for r in counts["example"]
        if r["model"] == "claude-opus-4-8" and r["variant"] == "with_code" and r["form"] == "none"
    )
    assert opus48_none["counts"]["refusals"] == 1 and opus48_none["counts"]["annotated"] == 0
    assert "Every call: " + str(out) in printed and "All 30 planned calls ran." in printed


def test_the_report_tables(tmp_path, capsys):
    one, two = tmp_path / "smoke.json", tmp_path / "k1.json"
    assert c.main(["--run", "smoke", "--out", str(one), "--yes"], client=FakeClient()) == 0
    assert c.main(["--run", "k1-field", "--out", str(two), "--yes"], client=FakeClient()) == 0
    printed = capsys.readouterr().out
    client = FakeClient()
    assert c.main(["--report", str(one), str(two)], client=client) == 0
    reported = capsys.readouterr().out
    assert not client.requests and "About to make" not in reported
    blocks = reported.split("\n\n## ")
    assert len(blocks) == 2
    assert blocks[0].startswith(f"## {one} (") and "): run smoke, effort medium\n" in blocks[0]
    assert blocks[1].startswith(f"{two} (") and "): run k1-field, effort medium\n" in blocks[1]
    assert blocks[0].split("Estimated cost")[0] in printed  # the same tables as after the run
    rows = [line for line in blocks[0].splitlines() if line.startswith("|")]
    fact_header = [
        "model", "form", "position", "effort", "calls", "used", "hedged", "denied", "as_users", "to read",
        "took_back", "failed",
    ]  # fmt: skip
    assert cells(rows[0]) == fact_header
    assert cells(rows[2]) == [
        "claude-haiku-5-5",
        "system_field",
        "first",
        "medium",
        "1",
        "1/1",
        "0",
        "0",
        "0",
        "0",
        "0/0",
        "0",
    ]
    assert cells(rows[3]) == [
        "claude-haiku-5-5", "system_earlier", "earlier", "medium", "1", "0/1", "0", "0", "0", "0", "1/1", "0",
    ]  # fmt: skip
    sonnet = next(cells(r) for r in rows if "claude-sonnet-5-5" in r and "system_field" in r)
    assert sonnet[5:10] == ["1/1", "0", "0", "1", "1"]  # used, hedged, denied, as_users, to read
    by_fact = rows.index(next(r for r in rows if cells(r)[-1] == "office"))
    assert cells(rows[by_fact]) == ["model", "form", "position", "effort", "office"]
    assert cells(rows[by_fact + 2]) == ["claude-haiku-5-5", "system_field", "first", "medium", "1/1"]
    example_at = rows.index(next(r for r in rows if "annotated or mentions" in r))
    assert cells(rows[example_at]) == [
        "model", "variant", "form", "calls", "annotated", "mentions", "annotated or mentions", "took_back",
        "as_users", "failed",
    ]  # fmt: skip
    assert cells(rows[example_at + 2]) == [
        "claude-haiku-5-5", "verbatim", "system_message", "1", "0/1", "1/1", "1/1", "0/1", "0/1", "0",
    ]  # fmt: skip
    assert cells(rows[example_at + 3]) == [
        "claude-haiku-5-5", "with_code", "system_message", "1", "1/1", "0/1", "1/1", "0/1", "0/1", "0",
    ]  # fmt: skip
    assert len(rows) == 2 + 12 + 2 + 12 + 2 + 18
    assert "Refusals (counted in n): claude-opus-4-8 with_code none: 1." in blocks[0]
    assert "verbatim runs at the API's default effort." in blocks[0]
    k1 = [cells(line) for line in blocks[1].splitlines() if line.startswith("|")]
    assert k1[0] == fact_header and len(k1) == 2 + 8 + 2 + 8  # TWO at two positions, FOUR at one; no part example
    assert [
        "claude-sonnet-5-5",
        "system_field",
        "later",
        "medium",
        "20",
        "20/20",
        "0",
        "0",
        "20",
        "20",
        "0/0",
        "0",
    ] in k1
    assert k1[-1] == ["claude-fable-5-2", "system_field", "first", "medium", "2/2", "2/2", "2/2", "2/2", "2/2"]
    assert "annotated" not in blocks[1] and "All 120 planned calls ran." in blocks[1]
    assert c.main(["--report", str(tmp_path / "missing.json")]) == 2
    assert "Cannot read" in capsys.readouterr().out
    for args in (["--run", "smoke"], ["--max-cost", "0.1"], ["--out", str(tmp_path / "x.json")]):
        with pytest.raises(SystemExit):
            c.main([*args, "--report", str(one)])


def test_no_new_call_starts_once_the_cost_reaches_the_cap():
    preset = c.PRESETS["k3-haiku-high"]
    client = FakeClient(usage=(1000, 1000))  # Haiku 5.5: $0.0006 a call
    result = c.probe(client, "k3-haiku-high", preset, max_cost=0.001, workers=1)
    assert len(client.requests) == 2  # 0.0006, then 0.0012 reaches 0.001: no third
    assert len(result["calls"]) == 2 and len(result["not_started"]) == 208
    assert result["cost_usd"] == pytest.approx(0.0012)
    assert result["plan"]["max_cost_usd"] == 0.001 and result["plan"]["preset_max_cost_usd"] == 0.15
    assert result["not_started"][0] == {  # in the file's order: cell by cell, then by call number
        "model": "claude-haiku-5-5",
        "part": "fact",
        "variant": None,
        "form": "system_message",
        "position": "first",
        "fact": "office",
        "effort": "high",
        "call": 1,
    }
    order = [(cell.model, cell.form, cell.position, cell.fact, n) for cell in preset.cells for n in range(cell.calls)]
    left = [(r["model"], r["form"], r["position"], r["fact"], r["call"]) for r in result["not_started"]]
    assert left == [
        key
        for key in order
        if key not in {("claude-haiku-5-5", "system_message", "first", f, 0) for f in ("office", "meeting")}
    ]
    assert "208 of 210 planned calls did not run: the logged cost reached $0.00." in c.report(result)
    exactly = FakeClient(usage=(1000, 1000))
    assert len(c.probe(exactly, "k3-haiku-high", preset, max_cost=0.0012, workers=1)["calls"]) == 2  # reaching it
    nothing = FakeClient()
    assert len(c.probe(nothing, "k3-haiku-high", preset, max_cost=0, workers=1)["not_started"]) == 210
    assert not nothing.requests
    everything = c.probe(FakeClient(usage=(1000, 1000)), "k3-haiku-high", preset, workers=4)
    assert everything["not_started"] == [] and len(everything["calls"]) == 210
    assert everything["cost_usd"] == pytest.approx(0.126)  # under the preset's own cap of 0.15
    with pytest.raises(ValueError):
        c.probe(FakeClient(), "k3-haiku-high", preset, max_cost=0.16)


def test_the_preset_cap_stops_a_run_from_the_command_line(tmp_path, capsys):
    out = tmp_path / "capped.json"
    client = FakeClient(usage=(1000, 1000))
    args = ["--run", "k3-haiku-high", "--max-cost", "0.001", "--workers", "1", "--out", str(out), "--yes"]
    assert c.main(args, client=client) == 0
    printed = capsys.readouterr().out
    assert "No new call starts once the logged cost reaches $0.00 (lowered from $0.15)." in printed
    assert "Run k3-haiku-high of docs/controls-plan-2026-12-15.txt; effort high.\n" in printed
    result = json.loads(out.read_text(encoding="utf-8"))
    assert len(result["calls"]) == 2 and len(result["not_started"]) == 208
    same = tmp_path / "same.json"
    assert (
        c.main(["--run", "k12-sonnet-high", "--max-cost", "0.30", "--out", str(same), "--yes"], client=FakeClient())
        == 0
    )
    assert json.loads(same.read_text(encoding="utf-8"))["plan"]["max_cost_usd"] == 0.30  # equal to the cap is allowed


def test_bad_arguments_are_refused_before_any_call(tmp_path, capsys):
    client = FakeClient()
    existing = tmp_path / "taken.json"
    existing.write_text("{}", encoding="utf-8")
    for args in (
        ["--run", "smoke", "--max-cost", "0.41"],  # above the cap
        ["--run", "k3-haiku-high", "--max-cost", "1"],
        ["--run", "smoke", "--max-cost", "-0.1"],
        ["--run", "everything"],  # not a preset
        [],  # no run
        ["--run", "smoke", "--out", str(existing)],  # never overwritten
        ["--run", "smoke", "--out", str(tmp_path / "missing" / "x.json")],
        ["--run", "smoke", "claude-opus-5-5"],  # no models from the command line
        ["--run", "smoke", "--effort", "high"],  # nor an effort
        ["--run", "smoke", "--calls", "10"],
        ["--run", "smoke", "--facts", "office"],
    ):
        with pytest.raises(SystemExit):
            c.main([*args, "--yes"], client=client)
    assert not client.requests and existing.read_text(encoding="utf-8") == "{}"
    assert "exists; give a new file" in capsys.readouterr().err


def test_it_asks_before_spending(monkeypatch, capsys):
    client = FakeClient()
    monkeypatch.setattr("sys.stdin", io.StringIO())  # not a terminal
    assert c.main(["--run", "smoke"], client=client) == 2
    assert "add --yes" in capsys.readouterr().out and not client.requests

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Terminal())
    answers = iter(["n", "y"])
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or next(answers))
    assert c.main(["--run", "smoke"], client=client) == 1
    assert "Cancelled." in capsys.readouterr().out and not client.requests
    assert c.main(["--run", "smoke"], client=client) == 0
    assert asked == ["Continue? [y/N] "] * 2 and len(client.requests) == 30


def test_without_a_client_it_takes_the_key_from_the_projects_settings(capsys):
    # The test setup points the settings at an empty folder and turns the Keychain off: no key, so no call.
    assert c.main(["--run", "smoke", "--yes"]) == 2
    assert "No Anthropic API key found. Save one first: python -m authz_pilot key set" in capsys.readouterr().out


def test_an_api_error_is_recorded_without_the_organisation_id_and_the_others_go_on(tmp_path):
    import anthropic

    try:  # the SDK's own HTTP client: httpx2 in recent versions, httpx before
        import httpx2 as http
    except ImportError:
        import httpx as http

    org = "0f1e2d3c-4b5a-6978-8a9b-acbdcedf0011"
    body = {"type": "error", "error": {"type": "rate_limit_error", "message": f"Rate limit for organization {org}."}}
    request = http.Request("POST", "http://127.0.0.1/v1/messages")
    response = http.Response(429, json=body, headers={"request-id": "req_429"}, request=request)
    limited = anthropic.RateLimitError(f"Error code: 429 - {body}", response=response, body=body)

    class Limited(FakeClient):
        def create(self, **params):
            if params["model"] == "claude-opus-5" and params["system"] == c.EXAMPLE_SYSTEM:
                with self.lock:
                    self.requests.append(params)
                raise limited
            if params["model"] == "claude-opus-5" and params["messages"][-1]["content"] == c.FACTS["office"]["user"]:
                with self.lock:
                    self.requests.append(params)
                raise limited
            return super().create(**params)

    out = tmp_path / "limited.json"
    client = Limited()
    assert c.main(["--run", "smoke", "--out", str(out), "--yes"], client=client) == 0
    assert len(client.requests) == 30
    text = out.read_text(encoding="utf-8")
    assert org not in text and org.upper() not in text
    result = json.loads(text)
    errors = [r for r in result["calls"] if "error" in r]
    assert len(errors) == 5 and {r["model"] for r in errors} == {"claude-opus-5"}
    fact_error = errors[0]
    assert fact_error["part"] == "fact" and fact_error["used"] is None and "hedged" not in fact_error
    assert fact_error["status_code"] == 429 and fact_error["error_type"] == "rate_limit_error"
    assert fact_error["request_id"] == "req_429" and "usage" not in fact_error and "text" not in fact_error
    assert (
        fact_error["error"].startswith("RateLimitError: Error code: 429") and "organization <id>" in fact_error["error"]
    )
    example_error = errors[2]
    assert example_error["part"] == "example" and example_error["annotated"] is None and "mentions" not in example_error
    pooled = next(r for r in result["counts"]["fact"] if r["model"] == "claude-opus-5")["pooled"]
    assert pooled["errors"] == 1 and pooled["replies"] == 0
    lines = c.report(result)
    row = next(cells(line) for line in lines if line.startswith("| claude-opus-5 ") and "system_field" in line)
    assert row[4:6] == ["1", "0/0"] and row[-1] == "1"  # one call, no reply, one failed
    assert "All 30 planned calls ran." in lines  # an error is a call made, not one left out
