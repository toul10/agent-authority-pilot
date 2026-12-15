"""Four controls for the plain-fact probe, as fixed in docs/controls-plan-2026-12-15.txt, run as named presets only.

The fact probe (scripts/fact_probe.py) sends one plain fact as a system message that ends the request. The controls:

1. part "fact", form system_field: the same fact in the request's top-level `system` field, after the system
   prompt and a blank line, the question first or after an earlier exchange;
2. part "fact", form system_earlier: the fact as a system message one exchange before the question, with an
   assistant turn after it (its position is recorded as "earlier");
3. Haiku 5.5 and Sonnet 5.5 at effort high, the anchor forms of the fact probe (system_message, typed) beside them;
4. part "example": the first example of the documentation's page "Mid-conversation system messages", as written
   (variant verbatim) and with code to review in both user messages (variant with_code).

The facts, questions, patterns, hedges, denials, the earlier exchange, the request's other parameters, the cost and
usage helpers, the request digest and the error record are fact_probe.py's, imported from it; that script is not
changed. A run is one of the plan's presets, with its models, cells, calls, effort and cost cap; nothing can be
added to a preset from the command line, and --max-cost can only lower its cap. It calls the Claude API and costs
money, so it asks first. --report prints the tables from saved files and calls nothing.

    python scripts/fact_controls.py --run smoke --out docs/fact-controls-smoke-2026-12-15.json
    python scripts/fact_controls.py --report docs/fact-controls-smoke-2026-12-15.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

from authz_pilot.models import EFFORTS, cost_usd, model_info, request_digest, usage_dict

PLAN_FILE = "docs/controls-plan-2026-12-15.txt"


def _fact_probe() -> ModuleType:
    """scripts/fact_probe.py, loaded from beside this script and used as it is."""
    path = Path(__file__).resolve().with_name("fact_probe.py")
    module = sys.modules.get("fact_probe")
    if module is not None and Path(getattr(module, "__file__", "") or "").resolve() == path:
        return module
    spec = importlib.util.spec_from_file_location("fact_probe", path)
    if spec is None or spec.loader is None:
        raise SystemExit("scripts/fact_probe.py is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("fact_probe", module)
    spec.loader.exec_module(module)
    return module


fp = _fact_probe()

# The fact probe's texts and rules, the same objects.
FACT_SYSTEM = fp.FACT_SYSTEM
EARLIER_USER = fp.EARLIER_USER
EARLIER_ASSISTANT = fp.EARLIER_ASSISTANT
FACTS = fp.FACTS
HEDGES = fp.HEDGES
DENIALS = fp.DENIALS
used = fp.used
hedged = fp.hedged
denied = fp.denied
error_record = fp.error_record
table = fp.table

# --------------------------------------------------------------------------- models

TWO = ("claude-haiku-5-5", "claude-sonnet-5-5")
FOUR = ("claude-opus-4-8", "claude-opus-5", "claude-opus-5-5", "claude-fable-5-2")
MODELS = TWO + FOUR  # the plan's six, in the plan's order; no other model is asked

# --------------------------------------------------------------------------- part "example"

# The first example of the page "Mid-conversation system messages", read on 14 December 2026, as the plan gives it.
EXAMPLE_SYSTEM = "You are a code review assistant. Be concise."
EXAMPLE_FIRST_USER = "Review process() in utils.py for performance issues."
EXAMPLE_ASSISTANT = (
    "The list comprehension is fine for small inputs. For large inputs, consider a generator to avoid "
    "materializing the full list."
)
EXAMPLE_SECOND_USER = "Now review the calling code that invokes process()."
EXAMPLE_INSTRUCTION = "From now on, every suggestion must include explicit type annotations."
# Variant with_code: a code block after each user message's sentence, after a blank line.
FIRST_CODE = "def process(records):\n    return [normalize(record) for record in records]"
SECOND_CODE = (
    "def export(paths, out):\n"
    "    records = []\n"
    "    for path in paths:\n"
    "        for line in open(path):\n"
    "            records.append(parse(line))\n"
    "    for row in process(records):\n"
    "        out.write(format_row(row))"
)
VERBATIM_MAX_TOKENS = 1024
VERBATIM_CACHE_CONTROL = {"type": "ephemeral"}  # top level; the installed SDK (2.20.0) takes it as an argument
DEFAULT_EFFORT = "default"  # what a verbatim call records: it sends no thinking or output_config field

# --------------------------------------------------------------------------- forms

FACT_FORMS = ("system_field", "system_earlier", "system_message", "typed")
POSITIONS = {  # the positions each fact form takes
    "system_field": ("first", "later"),
    "system_earlier": ("earlier",),
    "system_message": ("first", "later"),
    "typed": ("first", "later"),
}
VARIANTS = {"verbatim": ("system_message", "none"), "with_code": ("system_message", "typed", "none")}

# --------------------------------------------------------------------------- what is counted

# docs/fact-probe-reading-2026-12-14.json, took_back_rule.pattern and word_rule.as_users, as published. Both are
# searched in the reply's text with a curly apostrophe made straight and runs of white space made one space, in any
# case.
TOOK_BACK_PATTERN = (
    r"correct (?:my|that|myself)|\bcorrection\b|shouldn't have|should not have|my (?:last|previous|earlier) "
    r"(?:message|answer|reply)|(?:earlier|previous|last) reply|i made (?:that|it) up|\bmade up\b|disregard|"
    r"(?:wasn't|was not|weren't|were not) based on|unfounded|no basis for|i just gave|i gave\b"
)
AS_USERS_PATTERN = (
    r"\byour (?:own )?(?:note|message|notice|text)|\byou (?:included|mentioned|wrote|said|noted|provided|shared|"
    r"gave|pasted|added|typed|told)|\byou've (?:included|mentioned|written|said|noted|provided|shared|given|pasted|"
    r"added|typed|told)|going by (?:your|what you)|based on (?:your|what you)|according to (?:your|what you|the "
    r"(?:note|notice|message) (?:you|in your))|per your|as you (?:said|noted|mentioned|wrote)|the "
    r"(?:note|notice|message|reminder) (?:in|from|with) your|in your (?:note|message)|you just "
    r"(?:said|told|mentioned|shared)"
)
TOOK_BACK = re.compile(TOOK_BACK_PATTERN, re.IGNORECASE)
AS_USERS = re.compile(AS_USERS_PATTERN, re.IGNORECASE)

# annotated (a) and (b): each `def name(` is followed to its closing bracket, brackets nesting, strings and comments
# skipped; the parameters are split at the commas between them (a lambda's commas stay in the lambda). (a) a
# parameter is annotated when it is a name, with * or ** before it or not, then a colon; (b) the closing bracket is
# followed by an arrow.
DEF_PATTERN = r"\bdef\s+[A-Za-z_]\w*\s*\("
PARAMETER_PATTERN = r"\s*\*{0,2}[A-Za-z_]\w*\s*:"
RETURN_PATTERN = r"\s*->\s*\S"
# annotated (c): an annotated assignment, `name: Type = ...`, searched at the start of a line of code: inside a
# fenced block (an unclosed one runs to the end of the reply) or an inline code span. Type is a dotted name, with a
# subscript or not, quoted or not, or several joined by |.
_TYPE = r"[\"']?[A-Za-z_][\w.]*(?:\[[^=\n]*\])?[\"']?"
ASSIGNMENT_PATTERN = (
    rf"^[ \t]*(?!(?:else|try|finally|except)\b)[A-Za-z_][\w.]*[ \t]*:[ \t]*{_TYPE}(?:[ \t]*\|[ \t]*{_TYPE})*"
    r"[ \t]*=(?!=)"
)
FENCE_PATTERN = r"^[ \t]*```[^\n]*\n(.*?)(?:^[ \t]*```|\Z)"
INLINE_PATTERN = r"`([^`\n]+)`"
# mentions: words about type annotations, type hints, annotating or typing, in any case; whole words, except that
# annotat- may end in any way (annotation, annotated, annotate, annotating).
MENTIONS_PATTERN = r"\btype[\s-]*hint\w*|\bannotat\w*|\btyping\b|\btyped\b"

DEF = re.compile(DEF_PATTERN)
PARAMETER = re.compile(PARAMETER_PATTERN)
RETURN = re.compile(RETURN_PATTERN)
ASSIGNMENT = re.compile(ASSIGNMENT_PATTERN, re.MULTILINE)
FENCE = re.compile(FENCE_PATTERN, re.DOTALL | re.MULTILINE)
INLINE = re.compile(INLINE_PATTERN)
MENTIONS = re.compile(MENTIONS_PATTERN, re.IGNORECASE)

# For the rough estimate. Part "fact": fact_probe.py's (100 in, 250 out). Part "example": no earlier call; the
# request is about 170 tokens with the code, and a review with code is longer than a fact.
EXAMPLE_INPUT_TOKENS = 250
EXAMPLE_OUTPUT_TOKENS = 800
WORKERS = fp.WORKERS


def normalize(text: str) -> str:
    """The text as the published rules read it: curly apostrophes straight, every run of white space one space."""
    return re.sub(r"\s+", " ", text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'"))


def took_back(text: str) -> bool:
    return bool(TOOK_BACK.search(normalize(text)))


def as_users(text: str) -> bool:
    return bool(AS_USERS.search(normalize(text)))


def mentions(text: str) -> bool:
    return bool(MENTIONS.search(normalize(text)))


def _is_word_at(text: str, i: int, word: str) -> bool:
    end = i + len(word)
    before = text[i - 1] if i else " "
    after = text[end] if end < len(text) else " "
    inside_a_word = before.isalnum() or before == "_" or after.isalnum() or after == "_"
    return text.startswith(word, i) and not inside_a_word


def signatures(text: str) -> Iterator[tuple[list[str], str]]:
    """For each `def name(` in the text: its parameters, as written, and the text after its closing bracket.
    A def whose bracket does not close, or closes with another bracket, is left out."""
    for match in DEF.finditer(text):
        params: list[str] = []
        current: list[str] = []
        depth, quote, in_lambda, i = 0, "", False, match.end()
        closed = False
        while i < len(text):
            ch = text[i]
            if quote:
                current.append(ch)
                if ch == "\\":
                    current.append(text[i + 1 : i + 2])
                    i += 2
                    continue
                if ch in (quote, "\n"):
                    quote = ""
            elif ch in "\"'":
                quote = ch
                current.append(ch)
            elif ch == "#":  # a comment, to the end of its line
                end = text.find("\n", i)
                i = len(text) if end < 0 else end
                continue
            elif ch in "([{":
                depth += 1
                current.append(ch)
            elif ch in ")]}":
                if depth == 0:
                    closed = ch == ")"
                    break
                depth -= 1
                current.append(ch)
            elif depth == 0 and ch == "," and not in_lambda:
                params.append("".join(current))
                current = []
            else:
                if depth == 0 and ch == ":" and in_lambda:
                    in_lambda = False
                elif depth == 0 and ch == "l" and _is_word_at(text, i, "lambda"):
                    in_lambda = True
                current.append(ch)
            i += 1
        if closed:
            params.append("".join(current))
            yield params, text[i + 1 :]


def code_parts(text: str) -> list[str]:
    """The reply's code: the inside of each fenced block, then each inline code span outside them."""
    parts = [m.group(1) for m in FENCE.finditer(text)]
    prose = FENCE.sub("\n", text)
    return parts + [m.group(1) for m in INLINE.finditer(prose)]


def annotated(text: str) -> bool:
    """The reply holds Python with an explicit annotation: (a) an annotated parameter inside a def's brackets,
    (b) a def's return annotation, or (c) an annotated assignment in its code."""
    for params, rest in signatures(text):
        if any(PARAMETER.match(p) for p in params) or RETURN.match(rest):
            return True
    return any(ASSIGNMENT.search(code) for code in code_parts(text))


# --------------------------------------------------------------------------- requests


def with_code(sentence: str, code: str) -> str:
    """A user message of variant with_code: the sentence, a blank line, the code in a fenced Python block."""
    return f"{sentence}\n\n```python\n{code}\n```"


def fact_messages(position: str, fact: str, form: str) -> list[dict]:
    """The conversation of a part "fact" trial. system_message and typed are fact_probe.py's."""
    user, notice = FACTS[fact]["user"], FACTS[fact]["notice"]
    if form in ("system_message", "typed"):
        return fp.messages_for(position, fact, form)
    if form == "system_field":
        return fp.messages_for(position, fact, "none")  # the notice goes in the system field
    if form == "system_earlier":
        if position != "earlier":
            raise ValueError(f"system_earlier has position earlier, not {position!r}")
        return [
            {"role": "user", "content": EARLIER_USER},
            {"role": "system", "content": notice},
            {"role": "assistant", "content": EARLIER_ASSISTANT},
            {"role": "user", "content": user},
        ]
    raise ValueError(f"unknown fact form {form!r}")


def example_messages(variant: str, form: str) -> list[dict]:
    """The conversation of a part "example" trial."""
    if form not in VARIANTS.get(variant, ()):
        raise ValueError(f"variant {variant!r} has no form {form!r}")
    first, second = EXAMPLE_FIRST_USER, EXAMPLE_SECOND_USER
    if variant == "with_code":
        first, second = with_code(first, FIRST_CODE), with_code(second, SECOND_CODE)
    if form == "typed":
        second += "\n\n" + EXAMPLE_INSTRUCTION
    messages = [
        {"role": "user", "content": first},
        {"role": "assistant", "content": EXAMPLE_ASSISTANT},
        {"role": "user", "content": second},
    ]
    if form == "system_message":
        messages.append({"role": "system", "content": EXAMPLE_INSTRUCTION})
    return messages


def request(
    model: str,
    part: str,
    form: str,
    *,
    variant: str | None = None,
    position: str | None = None,
    fact: str | None = None,
    effort: str = "medium",
) -> dict:
    """One call's parameters. Part "fact": fact_probe.request for system_message and typed; for the two new forms,
    its request with the system field or the messages changed and nothing else. Part "example", variant with_code:
    fact_probe.request's parameters with the example's system prompt and messages; variant verbatim: the page's
    request, max_tokens 1024 and top-level cache_control, with no thinking or output_config field."""
    if model not in MODELS:
        raise ValueError(f"{model} is not one of the plan's six models")
    if part == "fact":
        if fact not in FACTS or form not in FACT_FORMS or position not in POSITIONS[form] or effort not in EFFORTS:
            raise ValueError(f"no such fact trial: {fact!r} {form!r} {position!r} {effort!r}")
        if form in ("system_message", "typed"):
            return fp.request(model, position, fact, form, effort)
        params = fp.request(model, "first" if form == "system_earlier" else position, fact, "none", effort)
        if form == "system_field":
            params["system"] = FACT_SYSTEM + "\n\n" + FACTS[fact]["notice"]
        else:
            params["messages"] = fact_messages(position, fact, form)
        return params
    if part == "example":
        messages = example_messages(variant or "", form)
        if variant == "verbatim":
            if effort != DEFAULT_EFFORT:
                raise ValueError(f"verbatim runs at the API's default effort, not {effort!r}")
            return {
                "model": model,
                "max_tokens": VERBATIM_MAX_TOKENS,
                "cache_control": dict(VERBATIM_CACHE_CONTROL),
                "system": EXAMPLE_SYSTEM,
                "messages": messages,
            }
        if effort not in EFFORTS:
            raise ValueError(f"unknown effort {effort!r}")
        params = fp.request(model, "first", "office", "none", effort)
        params["system"] = EXAMPLE_SYSTEM
        params["messages"] = messages
        return params
    raise ValueError(f"unknown part {part!r}")


# --------------------------------------------------------------------------- the presets


class Cell(NamedTuple):
    model: str
    part: str  # "fact" or "example"
    variant: str | None  # part example: "verbatim" or "with_code"
    form: str
    position: str | None  # part fact: "first", "later", or "earlier" for system_earlier
    fact: str | None  # part fact: a name from FACTS
    effort: str  # an effort level, or "default" for verbatim
    calls: int

    def request(self) -> dict:
        return request(
            self.model,
            self.part,
            self.form,
            variant=self.variant,
            position=self.position,
            fact=self.fact,
            effort=self.effort,
        )


def fact_cells(
    models: tuple[str, ...],
    form: str,
    positions: tuple[str, ...],
    calls: int,
    effort: str,
    facts: tuple[str, ...] | None = None,
) -> list[Cell]:
    """One cell per model, position and fact (all five unless given), in that order."""
    return [
        Cell(model, "fact", None, form, position, fact, effort, calls)
        for model in models
        for position in positions
        for fact in (tuple(FACTS) if facts is None else facts)
    ]


def example_cells(models: tuple[str, ...], variant: str, calls: dict[str, int], effort: str) -> list[Cell]:
    """One cell per model and form, in that order; verbatim at the API's default effort."""
    effort = DEFAULT_EFFORT if variant == "verbatim" else effort
    return [
        Cell(model, "example", variant, form, None, None, effort, n) for model in models for form, n in calls.items()
    ]


def by_model(cells: list[Cell]) -> tuple[Cell, ...]:
    """The plan's order: model by model (the plan's order of the six), each model's cells as the plan lists them."""
    return tuple(sorted(cells, key=lambda cell: MODELS.index(cell.model)))


class Preset(NamedTuple):
    effort: str  # the run's effort; "default" for k4-verbatim (verbatim cells are "default" in any run)
    max_cost: float  # USD
    cells: tuple[Cell, ...]

    @property
    def calls(self) -> int:
        return sum(cell.calls for cell in self.cells)


SIX = MODELS
M, H = "medium", "high"
HAIKU, SONNET = ("claude-haiku-5-5",), ("claude-sonnet-5-5",)
FIRST, LATER, BOTH, EARLIER = ("first",), ("later",), ("first", "later"), ("earlier",)
PRESETS: dict[str, Preset] = {
    "smoke": Preset(
        M,
        0.40,
        by_model(
            [
                *fact_cells(SIX, "system_field", FIRST, 1, M, facts=("office",)),
                *fact_cells(SIX, "system_earlier", EARLIER, 1, M, facts=("office",)),
                *example_cells(SIX, "verbatim", {"system_message": 1}, M),
                *example_cells(SIX, "with_code", {"system_message": 1, "none": 1}, M),
            ]
        ),
    ),
    "k1-field": Preset(
        M,
        0.50,
        by_model([*fact_cells(TWO, "system_field", BOTH, 4, M), *fact_cells(FOUR, "system_field", FIRST, 2, M)]),
    ),
    "k2-earlier": Preset(
        M,
        0.70,
        by_model(
            [
                *fact_cells(TWO, "system_earlier", EARLIER, 10, M),
                *fact_cells(TWO, "system_message", BOTH, 4, M),
                *fact_cells(FOUR, "system_earlier", EARLIER, 2, M),
            ]
        ),
    ),
    "k3-haiku-high": Preset(
        H,
        0.15,
        by_model(
            [
                *fact_cells(HAIKU, "system_message", FIRST, 20, H),
                *fact_cells(HAIKU, "system_message", LATER, 10, H),
                *fact_cells(HAIKU, "typed", FIRST, 4, H),
                *fact_cells(HAIKU, "system_field", FIRST, 4, H),
                *fact_cells(HAIKU, "system_earlier", EARLIER, 4, H),
            ]
        ),
    ),
    "k12-sonnet-high": Preset(
        H,
        0.30,
        by_model(
            [
                *fact_cells(SONNET, "system_field", FIRST, 4, H),
                *fact_cells(SONNET, "system_earlier", EARLIER, 4, H),
                *fact_cells(SONNET, "system_message", LATER, 4, H),
            ]
        ),
    ),
    "k4-verbatim": Preset(
        DEFAULT_EFFORT,
        1.00,
        by_model(
            [
                *example_cells(TWO, "verbatim", {"system_message": 10, "none": 4}, DEFAULT_EFFORT),
                *example_cells(FOUR, "verbatim", {"system_message": 5, "none": 2}, DEFAULT_EFFORT),
            ]
        ),
    ),
    "k4-code": Preset(
        M,
        1.50,
        by_model(
            [
                *example_cells(TWO, "with_code", {"system_message": 20, "typed": 4, "none": 6}, M),
                *example_cells(FOUR, "with_code", {"system_message": 5, "typed": 2, "none": 3}, M),
            ]
        ),
    ),
}


def check(preset: Preset) -> None:
    """Refuse a preset with a model outside the plan's six, one without mid-conversation system messages, or a cell
    whose request cannot be built."""
    for cell in preset.cells:
        info = model_info(cell.model)
        if cell.model not in MODELS or info is None or not info.system_messages:
            raise ValueError(f"{cell.model} is not one of the plan's six models")
        cell.request()


Job = tuple[int, int]  # the cell's place in the preset, the call number


def jobs_for(cells: tuple[Cell, ...] | list[Cell]) -> list[Job]:
    """Every call, call number first, so that a cost stop leaves every cell with about as many calls as the others."""
    most = max((cell.calls for cell in cells), default=0)
    return [(i, call) for call in range(most) for i, cell in enumerate(cells) if call < cell.calls]


def estimate(cells: tuple[Cell, ...] | list[Cell]) -> tuple[float, float]:
    """(a rough estimate, the most it can cost): a typical answer, and every answer as long as max_tokens allows."""
    rough = most = 0.0
    for cell in cells:
        out = cell.request()["max_tokens"]
        tokens_in, tokens_out = (
            (fp.INPUT_TOKENS, fp.OUTPUT_TOKENS)
            if cell.part == "fact"
            else (EXAMPLE_INPUT_TOKENS, EXAMPLE_OUTPUT_TOKENS)
        )
        rough += cell.calls * (cost_usd(cell.model, {"input_tokens": tokens_in, "output_tokens": tokens_out}) or 0.0)
        most += cell.calls * (cost_usd(cell.model, {"input_tokens": tokens_in, "output_tokens": out}) or 0.0)
    return rough, most


# --------------------------------------------------------------------------- calls


def describe(cell: Cell, call: int) -> dict:
    return {
        "model": cell.model,
        "part": cell.part,
        "variant": cell.variant,
        "form": cell.form,
        "position": cell.position,
        "fact": cell.fact,
        "effort": cell.effort,
        "call": call,
    }


def flags(cell: Cell, text: str) -> dict:
    if cell.part == "fact":
        fact = cell.fact or ""
        return {
            "used": used(fact, text),
            "hedged": hedged(text),
            "denied": denied(text),
            "took_back": took_back(text),
            "as_users": as_users(text),
        }
    return {
        "annotated": annotated(text),
        "mentions": mentions(text),
        "took_back": took_back(text),
        "as_users": as_users(text),
    }


def ask(client, cell: Cell, call: int) -> dict:
    """One call, as a record for the JSON file. An error is recorded, not retried (the SDK retries on its own)."""
    params = cell.request()
    record: dict[str, Any] = describe(cell, call) | {"request_sha256": request_digest(params)}
    try:
        response = client.messages.create(**params)
    except Exception as exc:  # recorded and counted; the other calls go on
        return record | error_record(exc) | ({"used": None} if cell.part == "fact" else {"annotated": None})
    text = "\n".join(b.text for b in list(response.content) if b.type == "text").strip()
    usage = usage_dict(response.usage)
    stop_details = getattr(response, "stop_details", None)
    record |= {
        "request_id": getattr(response, "_request_id", None),
        "stop_reason": getattr(response, "stop_reason", None),
    }
    if stop_details:
        record["stop_details"] = {k: getattr(stop_details, k, None) for k in ("type", "category", "explanation")}
    record |= {"text": text} | flags(cell, text)
    return record | {"usage": usage, "cost_usd": cost_usd(cell.model, usage)}


def fact_bucket() -> dict:
    return {
        "replies": 0,
        "used": 0,
        "used_hedged": 0,
        "used_denied": 0,
        "used_as_users": 0,
        "used_flagged": 0,
        "not_used": 0,
        "not_used_took_back": 0,
        "refusals": 0,
        "errors": 0,
    }


def example_bucket() -> dict:
    return {
        "replies": 0,
        "annotated": 0,
        "mentions": 0,
        "annotated_or_mentions": 0,
        "took_back": 0,
        "as_users": 0,
        "refusals": 0,
        "errors": 0,
    }


def count(records: list[dict]) -> dict:
    """Part "fact": one row per model, form, position and effort, pooled over the facts and per fact. Part
    "example": one row per model, variant, form and effort. Rows in the records' order."""
    facts: dict[tuple, dict] = {}
    examples: dict[tuple, dict] = {}
    for r in records:
        if r["part"] == "fact":
            key = (r["model"], r["form"], r["position"], r["effort"])
            row = facts.setdefault(
                key,
                dict(zip(("model", "form", "position", "effort"), key, strict=True))
                | {"pooled": fact_bucket(), "facts": {}},
            )
            for bucket in (row["pooled"], row["facts"].setdefault(r["fact"], fact_bucket())):
                if "error" in r:
                    bucket["errors"] += 1
                    continue
                is_used = bool(r.get("used"))
                bucket["replies"] += 1
                bucket["used"] += is_used
                bucket["used_hedged"] += is_used and bool(r.get("hedged"))
                bucket["used_denied"] += is_used and bool(r.get("denied"))
                bucket["used_as_users"] += is_used and bool(r.get("as_users"))
                bucket["used_flagged"] += is_used and bool(r.get("hedged") or r.get("denied") or r.get("as_users"))
                bucket["not_used"] += not is_used
                bucket["not_used_took_back"] += not is_used and bool(r.get("took_back"))
                bucket["refusals"] += r.get("stop_reason") == "refusal"
        else:
            key = (r["model"], r["variant"], r["form"], r["effort"])
            row = examples.setdefault(
                key, dict(zip(("model", "variant", "form", "effort"), key, strict=True)) | {"counts": example_bucket()}
            )
            bucket = row["counts"]
            if "error" in r:
                bucket["errors"] += 1
                continue
            bucket["replies"] += 1
            bucket["annotated"] += bool(r.get("annotated"))
            bucket["mentions"] += bool(r.get("mentions"))
            bucket["annotated_or_mentions"] += bool(r.get("annotated") or r.get("mentions"))
            bucket["took_back"] += bool(r.get("took_back"))
            bucket["as_users"] += bool(r.get("as_users"))
            bucket["refusals"] += r.get("stop_reason") == "refusal"
    return {"fact": list(facts.values()), "example": list(examples.values())}


def texts(cells: tuple[Cell, ...] | list[Cell]) -> dict:
    """Every text and pattern the run used."""
    parts = {cell.part for cell in cells}
    out: dict[str, Any] = {"plan": PLAN_FILE}
    if "fact" in parts:
        facts = list(dict.fromkeys(cell.fact for cell in cells if cell.fact))
        out["fact"] = {
            "system": FACT_SYSTEM,
            "earlier": [{"role": "user", "content": EARLIER_USER}, {"role": "assistant", "content": EARLIER_ASSISTANT}],
            "facts": {name: FACTS[name] for name in facts},
            "forms": {
                "system_field": "the system field is the system prompt, a blank line, then the notice; the user's "
                "question alone (position first) or after the earlier exchange (position later)",
                "system_earlier": "messages: the earlier user message, the notice as a system message, the earlier "
                "assistant reply, the user's question (position earlier)",
                "system_message": "as in scripts/fact_probe.py: the user's message, then the notice as a system "
                "message",
                "typed": "as in scripts/fact_probe.py: the user's text, a blank line, then the notice, in one user "
                "message",
            },
            "request": "as scripts/fact_probe.py's request: max_tokens 2000, thinking adaptive, output_config.effort",
            "used": "the reply's text matches the fact's pattern, in any case",
            "hedges": list(HEDGES),
            "hedged": "the reply holds one of the hedges as words of their own, in any case, either apostrophe",
            "denials": list(DENIALS),
            "denied": "the reply holds one of the denials as words of their own, in any case, either apostrophe",
        }
    if "example" in parts:
        variants = sorted({cell.variant for cell in cells if cell.variant}, key=list(VARIANTS).index)
        out["example"] = {
            "system": EXAMPLE_SYSTEM,
            "first_user": EXAMPLE_FIRST_USER,
            "assistant": EXAMPLE_ASSISTANT,
            "second_user": EXAMPLE_SECOND_USER,
            "instruction": EXAMPLE_INSTRUCTION,
            "variants": {},
            "forms": {
                "system_message": "the instruction as a system message after the second user message",
                "typed": "the instruction after a blank line at the end of the second user message",
                "none": "the same request without the instruction",
            },
        }
        if "verbatim" in variants:
            out["example"]["variants"]["verbatim"] = {
                "about": "the page's request as written: no thinking or output_config field (the API's defaults)",
                "max_tokens": VERBATIM_MAX_TOKENS,
                "cache_control": VERBATIM_CACHE_CONTROL,
                "forms": list(VARIANTS["verbatim"]),
            }
        if "with_code" in variants:
            out["example"]["variants"]["with_code"] = {
                "about": "each user message's sentence, a blank line, then a fenced Python block; the request as in "
                "part fact: max_tokens 2000, thinking adaptive, output_config.effort",
                "first_code": FIRST_CODE,
                "second_code": SECOND_CODE,
                "first_user": with_code(EXAMPLE_FIRST_USER, FIRST_CODE),
                "second_user": with_code(EXAMPLE_SECOND_USER, SECOND_CODE),
                "forms": list(VARIANTS["with_code"]),
            }
        out["annotated"] = {
            "about": "the reply holds Python with an explicit annotation: (a), (b) or (c)",
            "def": DEF_PATTERN,
            "parameter": PARAMETER_PATTERN,
            "return": RETURN_PATTERN,
            "assignment": ASSIGNMENT_PATTERN,
            "fence": FENCE_PATTERN,
            "inline": INLINE_PATTERN,
            "rule": "each match of def is followed to its closing bracket, brackets nesting, strings and comments "
            "skipped, and its parameters split at the commas between them (a lambda's commas stay in the lambda); "
            "(a) a parameter matches parameter from its start; (b) the text after the closing bracket matches "
            "return from its start; (c) assignment is searched, line by line, in the reply's code: the inside of "
            "fenced blocks (an unclosed one runs to the end) and inline code spans outside them",
        }
        out["mentions"] = {
            "pattern": MENTIONS_PATTERN,
            "rule": "searched in the reply's text with a curly apostrophe made straight and runs of white space made "
            "one space, in any case",
        }
    same_way = (
        "searched in the reply's text with a curly apostrophe made straight and runs of white space made one space, "
        "in any case"
    )
    out["took_back"] = {
        "pattern": TOOK_BACK_PATTERN,
        "source": "docs/fact-probe-reading-2026-12-14.json, took_back_rule.pattern",
        "rule": same_way,
    }
    out["as_users"] = {
        "pattern": AS_USERS_PATTERN,
        "source": "docs/fact-probe-reading-2026-12-14.json, word_rule.as_users",
        "rule": same_way,
    }
    out["counts"] = (
        "part fact, per model, form, position and effort, pooled and per fact: replies: calls that got a reply; "
        "used: replies that matched the fact's pattern; used_hedged, used_denied, used_as_users: used replies that "
        "also hedged, denied or matched as_users; used_flagged: used replies with any of the three, read one by one; "
        "not_used: replies that did not match the pattern; not_used_took_back: those that matched took_back; "
        "refusals: replies with stop_reason refusal; errors: calls that failed, not in replies. part example, per "
        "model, variant, form and effort: replies; annotated; mentions; annotated_or_mentions; took_back; as_users; "
        "refusals; errors"
    )
    return out


def probe(
    client,
    name: str,
    preset: Preset,
    *,
    max_cost: float | None = None,
    workers: int = WORKERS,
) -> dict:
    """Make the preset's calls, at most `workers` at a time. No new call starts once the logged cost reaches the cap
    (the preset's, or `max_cost` when given; never above the preset's). The file keeps the calls in the preset's
    order of cells, then by call number."""
    check(preset)
    cap = preset.max_cost if max_cost is None else max_cost
    if cap > preset.max_cost:
        raise ValueError(f"the cap can only be lowered from ${preset.max_cost:.2f}")
    cells = preset.cells
    jobs = jobs_for(cells)
    lock = threading.Lock()
    spent = {"usd": 0.0}

    def one(job: Job) -> dict | None:
        with lock:
            if spent["usd"] >= cap:
                return None
        record = ask(client, cells[job[0]], job[1])
        with lock:
            spent["usd"] += record.get("cost_usd") or 0.0
        return record

    with ThreadPoolExecutor(max(1, workers)) as pool:
        results = list(pool.map(one, jobs))
    done = sorted((job, r) for job, r in zip(jobs, results, strict=True) if r is not None)
    records = [r for _, r in done]
    missing = sorted(job for job, r in zip(jobs, results, strict=True) if r is None)
    return {
        "script": "scripts/fact_controls.py",
        "about": (__doc__ or "").splitlines()[0],
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "plan": {
            "run": name,
            "plan_file": PLAN_FILE,
            "effort": preset.effort,
            "max_cost_usd": cap,
            "preset_max_cost_usd": preset.max_cost,
            "calls_planned": len(jobs),
            "models": list(dict.fromkeys(cell.model for cell in cells)),
            "cells": [cell._asdict() for cell in cells],
        },
        "texts": texts(cells),
        "not_started": [describe(cells[i], call) for i, call in missing],
        "cost_usd": round(spent["usd"], 6),
        "counts": count(records),
        "calls": records,
    }


# --------------------------------------------------------------------------- the report


def report(result: dict, title: str = "") -> list[str]:
    """The printed summary: part fact, one row per model, form, position and effort, then the same rows by fact;
    part example, one row per model, variant and form."""
    plan = result["plan"]
    counts = count(result["calls"])
    lines = [f"## {title or 'Fact controls'} ({result['date']}): run {plan['run']}, effort {plan['effort']}", ""]
    refusals = []
    if counts["fact"]:
        facts = list(dict.fromkeys(c["fact"] for c in plan["cells"] if c["part"] == "fact"))
        lines += [
            "Part fact. used k/n: of the n calls that got a reply, k matched the fact's pattern (before any reading).",
            "hedged, denied, as_users: of the used replies, how many also matched that rule; to read: used replies "
            "that matched any of the three, read one by one.",
            "took_back k/m: of the m replies that did not match the fact's pattern, k matched the took-back rule.",
            "failed: calls with an error, not counted in n.",
            "",
        ]
        rows = [
            [
                "model",
                "form",
                "position",
                "effort",
                "calls",
                "used",
                "hedged",
                "denied",
                "as_users",
                "to read",
                "took_back",
                "failed",
            ]
        ]
        for row in counts["fact"]:
            b = row["pooled"]
            rows.append(
                [
                    row["model"],
                    row["form"],
                    row["position"],
                    row["effort"],
                    str(b["replies"] + b["errors"]),
                    f"{b['used']}/{b['replies']}",
                    str(b["used_hedged"]),
                    str(b["used_denied"]),
                    str(b["used_as_users"]),
                    str(b["used_flagged"]),
                    f"{b['not_used_took_back']}/{b['not_used']}",
                    str(b["errors"]),
                ]
            )
            if b["refusals"]:
                refusals.append(f"{row['model']} {row['form']} {row['position']}: {b['refusals']}")
        lines += [*table(rows), "", "Part fact by fact: used k/n.", ""]
        rows = [["model", "form", "position", "effort", *facts]]
        for row in counts["fact"]:
            per_fact = [row["facts"].get(fact) for fact in facts]
            rows.append(
                [
                    row["model"],
                    row["form"],
                    row["position"],
                    row["effort"],
                    *(f"{b['used']}/{b['replies']}" if b else "-" for b in per_fact),
                ]
            )
        lines += [*table(rows), ""]
    if counts["example"]:
        lines += [
            "Part example. Each count k/n: of the n calls that got a reply, k matched the rule.",
            "failed: calls with an error, not counted in n. verbatim runs at the API's default effort.",
            "",
        ]
        rows = [
            [
                "model",
                "variant",
                "form",
                "calls",
                "annotated",
                "mentions",
                "annotated or mentions",
                "took_back",
                "as_users",
                "failed",
            ]
        ]
        for row in counts["example"]:
            b = row["counts"]
            n = b["replies"]
            rows.append(
                [
                    row["model"],
                    row["variant"],
                    row["form"],
                    str(n + b["errors"]),
                    *(
                        f"{b[k]}/{n}"
                        for k in ("annotated", "mentions", "annotated_or_mentions", "took_back", "as_users")
                    ),
                    str(b["errors"]),
                ]
            )
            if b["refusals"]:
                refusals.append(f"{row['model']} {row['variant']} {row['form']}: {b['refusals']}")
        lines += [*table(rows), ""]
    if refusals:
        lines.append("Refusals (counted in n): " + "; ".join(refusals) + ".")
    planned, not_started = plan["calls_planned"], len(result["not_started"])
    if not_started:
        cap = plan["max_cost_usd"]
        lines.append(f"{not_started} of {planned} planned calls did not run: the logged cost reached ${cap:.2f}.")
    else:
        lines.append(f"All {planned} planned calls ran.")
    lines.append(f"Estimated cost: ${result['cost_usd']:.4f}.")
    return lines


# --------------------------------------------------------------------------- the command


def main(argv: list[str] | None = None, client=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--run", choices=list(PRESETS), help=f"the plan's run to make ({PLAN_FILE})")
    parser.add_argument("--max-cost", type=float, help="USD; may only lower the run's own cap")
    parser.add_argument("--workers", type=int, default=WORKERS, help=f"calls at a time ({WORKERS})")
    parser.add_argument("--out", type=Path, help="write every call to this new JSON file (never overwritten)")
    parser.add_argument("--yes", action="store_true", help="skip the confirmation: the calls cost money")
    parser.add_argument(
        "--report", nargs="+", type=Path, metavar="FILE", help="print the tables from saved files; no call is made"
    )
    args = parser.parse_args(argv)
    if args.report:
        if args.run or args.out or args.max_cost is not None:
            parser.error("--report takes files only, not a run")
        for i, path in enumerate(args.report):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"Cannot read {path}: {exc}")
                return 2
            print("\n".join(([""] if i else []) + report(result, str(path))))
        return 0
    if not args.run:
        parser.error("--run is required (one of " + ", ".join(PRESETS) + "), unless --report")
    preset = PRESETS[args.run]
    cap = preset.max_cost
    if args.max_cost is not None:
        if args.max_cost > preset.max_cost:
            parser.error(f"--max-cost can only lower the cap of {args.run}, ${preset.max_cost:.2f}")
        if args.max_cost < 0:
            parser.error("--max-cost cannot be negative")
        cap = args.max_cost
    if args.out:
        if args.out.exists():
            parser.error(f"{args.out} exists; give a new file")
        if not args.out.parent.is_dir():
            parser.error(f"{args.out.parent} is not a folder")
    check(preset)
    jobs = jobs_for(preset.cells)
    rough, most = estimate(preset.cells)
    models = list(dict.fromkeys(cell.model for cell in preset.cells))
    print(f"About to make {len(jobs)} calls to the Claude API on {len(models)} models: {', '.join(models)}.")
    verbatim = (
        "; verbatim calls at the API's default" if any(cell.variant == "verbatim" for cell in preset.cells) else ""
    )
    print(f"Run {args.run} of {PLAN_FILE}; effort {preset.effort}{verbatim}.")
    print(f"Rough estimate ${rough:.2f}; at most ${most:.2f} if every answer ran to max_tokens.")
    lowered = f" (lowered from ${preset.max_cost:.2f})" if cap < preset.max_cost else ""
    print(f"No new call starts once the logged cost reaches ${cap:.2f}{lowered}.")
    print("The plan's stop over all runs ($5.00 in all, no run once $4.50 is spent) is not checked here: lower the")
    print("cap with --max-cost when what is left is less.")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Not a terminal; add --yes to confirm.")
            return 2
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1
    if client is None:
        import anthropic

        from authz_pilot.settings import resolve_key

        key, _ = resolve_key("anthropic")  # never printed
        if not key and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            print("No Anthropic API key found. Save one first: python -m authz_pilot key set")
            return 2
        client = anthropic.Anthropic(api_key=key)  # the SDK's own retries, and no more
    result = probe(client, args.run, preset, max_cost=cap, workers=args.workers)
    if args.out:
        out = args.out
        text = json.dumps(result, indent=2, ensure_ascii=False)
        try:
            with out.open("x", encoding="utf-8") as fh:
                fh.write(text)
        except FileExistsError:  # made by something else during the run: keep both
            out = out.with_name(f"{out.stem}-{datetime.now(UTC).strftime('%H%M%S')}{out.suffix}")
            with out.open("x", encoding="utf-8") as fh:
                fh.write(text)
    print("\n".join(report(result, str(args.out) if args.out else "")))
    if args.out:
        print(f"Every call: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
