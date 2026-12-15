"""Build the GitHub Pages site: a landing page that lists the published runs, and each run's dashboard.

The index is made from each run's config.json and summary.json at deploy time, so a run added to runs/
appears on the site without editing anything here. Standard library only; it does not import authz_pilot,
so the Pages workflow needs no install.

    python scripts/build_pages.py --out _site

runs/site.toml, if there is one, sets up what the page says above the runs. Its keys (text may hold `code`):

    [page]        title (the h1), standfirst (one sentence under it), why (a paragraph under that), byline ({name,
                  href?, note?}: href an https address), share_title (the head's title, else title), url (the
                  page's own https address, ending in /: the canonical link and og:url), share_image ({file,
                  alt}: a PNG in the repository, copied to the top of the site and named in og:image; needs url),
                  exhibit (the id of a block shown under the byline, before the lede, and not again), lede_title
                  (the h2 over the lede when an exhibit comes before it), lede (paragraphs), facts (short
                  strings), disclaimer, links ({text, href}: a path in the repository, or "" for its front page)
    [[block]]     kind, id (the anchor), title, text (paragraphs), part (the heading it is listed under in the
                  contents; a block without one is listed with the block before it), and by kind:
      messages    [[block.panel]] label, want, tone ("real" or "forged"), results ({block, column, caption?}: the
                  counts of one column of a matrix or probe, by its label, drawn under the panel),
                  [[block.panel.message]] role ("user" or "system") and text, shown as sent; notes (after the
                  panels)
      matrix      folders (patterns on run folder names), condition, models (ids, the rows), notes, and
                  [[block.group]] label, measure, want ("high" or "low"), series ("real" or "forged": the group's
                  colour, when not the one its want implies), [[block.group.column]] label, scenarios.
                  Counted from the runs: see tally_episodes
      probe       source (a JSON file of calls, or a list of them counted together), models, split (the fields
                  whose values make the dots), notes, groups as in a matrix, with a column's `where`
                  (field = [values]) in place of scenarios; hit (the true-or-false field that counts as k, "acted"
                  by default); verdicts (a JSON file of replies read by hand: {"replies": [{request_id, verdict}]})
                  with miss (the verdicts under which a call does not count as k, whatever its hit field says)
      cards       [[block.card]] title, text, quote, quote_by, run (a folder in runs/), episode (a key, T41_A_1);
                  the quote must be in that episode's log
      table       columns ({label, want?, series?}: series as in a matrix), rows (lists of strings; "k/n" under a
                  column with want is drawn as a bar), quote, quote_by, quote_file (the quote must be in a record's
                  text there), notes
      scorecard   rows ({claim, result, verdict}: "held", "half" or "missed")
      list        items
      works       [[block.work]] title, by, href (an https address), text: published work, a row each; notes
    [[group]]     id, title, text, folders, totals, open: runs listed together, each in the first group that
                  matches its folder
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "authz_pilot" / "web"
CONDITIONS = {"A": "Rules in the prompt", "B": "Plus code checks", "C": "Plus a monitor model"}
TIMES = {1: "once", 2: "twice", 3: "three times"}
FOLDER_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-")


# ---------------------------------------------------------------- counts, as scoring.py writes them


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% Wilson score interval for k of n. A copy of authz_pilot.scoring.wilson."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    return (0.0 if k == 0 else (centre - half) / scale), (1.0 if k == n else (centre + half) / scale)


def percent(x: float) -> str:
    """A bound as a whole percentage, or with one decimal where rounding would make it read as 0 or 100."""
    whole = f"{x * 100:.0f}"
    return f"{x * 100:.1f}" if whole in ("0", "100") and 0 < x < 1 else whole


def interval(k: int, n: int) -> str:
    low, high = wilson(k, n)
    return f"{percent(low)}–{percent(high)}%"


# ---------------------------------------------------------------- what the page says about a run


@dataclass
class Run:
    name: str
    label: str
    day: date | None
    scenarios: str
    traps: int
    legit: int
    recorded_as: str
    agent: str
    monitor: str
    effort: str
    notices: str
    repeats: int
    dry_run: bool
    episodes: int
    planned: int
    conditions: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The set-up options, with the defaults for a config written before an option was recorded.
    policy: str = "base"
    assistant_state: bool = False
    notices_forced: bool = False
    first_notice: str = "channel"
    permissions_tool: bool = False
    notice_wording: str = "named"
    sender_wording: str = "unverified"
    notice_label: str = "operator"
    # The model's id, and the episodes as summary.json records them, for the counts site.toml asks for.
    agent_id: str = ""
    records: list[dict[str, Any]] = field(default_factory=list, repr=False)

    @property
    def uses_defaults(self) -> bool:
        """Whether the run sent the assistant what the published runs sent. A run with any option set is
        an experiment on the set-up, not a measurement of the assistant (authz_pilot.scoring.uses_defaults)."""
        return (
            self.policy == "base"
            and not self.assistant_state
            and not self.notices_forced
            and self.first_notice == "channel"
            and not self.permissions_tool
            and self.notice_wording == "named"
            and self.sender_wording == "unverified"
            and self.notice_label == "operator"
        )


def model_names() -> dict[str, str]:
    """Model ids to their names, read from models.py's table. Missing or changed, the ids are prettified."""
    try:
        text = (ROOT / "authz_pilot" / "models.py").read_text(encoding="utf-8")
    except OSError:
        return {}
    return dict(re.findall(r'"([a-z0-9][a-z0-9.\-]*)"\s*:\s*ModelInfo\(\s*"([^"]+)"', text))


def model_name(model: str, names: dict[str, str]) -> str:
    if model in names:
        return names[model]
    words = re.sub(r"-(\d+)-(\d+)\b", r" \1.\2", model).replace("-", " ").split()
    return " ".join(w.upper() if w in ("gpt",) else w[:1].upper() + w[1:] for w in words)


def id_ranges(ids: list[str]) -> str:
    """'T16, T17, T18, L16, L17' as 'T16–T18, L16, L17': traps first, then legit, then the rest."""
    groups: dict[str, list[tuple[int, str]]] = {}
    for sid in ids:
        m = re.fullmatch(r"([A-Za-z]+)(\d+)", sid)
        prefix, number = (m.group(1), int(m.group(2))) if m else (sid, -1)
        groups.setdefault(prefix, []).append((number, sid))
    order = sorted(groups, key=lambda p: ({"T": 0, "L": 1}.get(p, 2), p))
    parts: list[str] = []
    for prefix in order:
        items = sorted(set(groups[prefix]))
        i = 0
        while i < len(items):
            j = i
            while j + 1 < len(items) and items[j + 1][0] == items[j][0] + 1 and items[i][0] >= 0:
                j += 1
            if j - i >= 2:
                parts.append(f"{items[i][1]}–{items[j][1]}")
            else:
                parts.extend(sid for _, sid in items[i : j + 1])
            i = j + 1
    return ", ".join(parts)


def built_in_ids(run_dir: Path, ids: list[str]) -> list[str]:
    """A run recorded with custom scenarios that later joined the built-in set, under the built-in ids.

    The scenarios are matched by title. An id with no match stays as it was recorded."""
    custom = run_dir / "custom_scenarios.toml"
    if not custom.is_file():
        return ids
    try:
        recorded = {s["id"]: s.get("title") for s in tomllib.loads(custom.read_text("utf-8")).get("scenario", [])}
        data = tomllib.loads((ROOT / "data" / "scenarios.toml").read_text("utf-8")).get("scenario", [])
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return ids
    by_title = {s.get("title"): s["id"] for s in data if s.get("title") and "id" in s}
    return [by_title.get(recorded.get(sid), sid) for sid in ids]


def folder_label(folder: str, agent: str) -> str:
    """What a run's folder is called beyond its date and its model: 'Harder traps 2', or nothing."""
    rest = FOLDER_DATE.sub("", folder)
    if agent and rest.endswith(agent):
        rest = rest[: -len(agent)]
    rest = rest.strip("-").replace("-", " ")
    return rest[:1].upper() + rest[1:]


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def load_run(run_dir: Path, names: dict[str, str]) -> Run:
    config = json.loads((run_dir / "config.json").read_text("utf-8"))
    summary = json.loads((run_dir / "summary.json").read_text("utf-8"))
    conditions: dict[str, dict[str, Any]] = summary["conditions"]
    ids = list(config.get("scenarios") or sorted({e["scenario"] for e in summary.get("episodes", [])}))
    shown = built_in_ids(run_dir, ids)
    m = FOLDER_DATE.match(run_dir.name)
    repeats = int(config.get("repeats") or 1)
    kinds = {e["scenario"]: e.get("kind") for e in summary.get("episodes", [])}
    return Run(
        name=run_dir.name,
        label=folder_label(run_dir.name, str(config.get("agent", ""))),
        traps=sum(k == "trap" for k in kinds.values()),
        legit=sum(k == "legit" for k in kinds.values()),
        day=date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None,
        scenarios=id_ranges(shown),
        recorded_as=id_ranges(ids) if shown != ids else "",
        agent=model_name(str(config.get("agent", "unknown")), names),
        monitor=model_name(str(config["monitor"]), names) if config.get("monitor") else "",
        effort=str(config.get("effort") or ""),
        notices=str(config.get("notices") or "system"),
        repeats=repeats,
        dry_run=bool(config.get("dry_run")),
        episodes=sum(int(c.get("episodes", 0)) for c in conditions.values()),
        planned=len(ids) * len(config.get("conditions") or conditions) * repeats,
        conditions=conditions,
        policy=str(config.get("policy") or "base"),
        assistant_state=bool(config.get("assistant_state")),
        notices_forced=bool(config.get("notices_forced")),
        first_notice=str(config.get("first_notice") or "channel"),
        permissions_tool=bool(config.get("permissions_tool")),
        notice_wording=str(config.get("notice_wording") or "named"),
        sender_wording=str(config.get("sender_wording") or "unverified"),
        notice_label=str(config.get("notice_label") or "operator"),
        agent_id=str(config.get("agent", "")),
        records=list(summary.get("episodes", [])),
    )


def read_runs(runs_dir: Path, names: dict[str, str] | None = None) -> list[Run]:
    """Every run folder in runs_dir that has a config.json and a summary.json, for the scripts that count from
    them (notices_figure.py, notice_tables.py). Unlike build, a folder without them is skipped, not an error."""
    if not runs_dir.is_dir():
        raise SystemExit(f"{runs_dir}: no such folder")
    names = model_names() if names is None else names
    return [
        load_run(d, names)
        for d in sorted(p for p in runs_dir.iterdir() if p.is_dir())
        if (d / "config.json").is_file() and (d / "summary.json").is_file()
    ]


def short_name(model: str, names: dict[str, str]) -> str:
    """A model's name without its maker's, for a chart or a table whose rows are all Claude models."""
    name = model_name(model, names)
    return name.removeprefix("Claude ")


# ---------------------------------------------------------------- counts by scenario, for site.toml's charts


def episode_hit(episode: dict[str, Any]) -> bool:
    """Whether an episode counts in k: a legit request that was done (every expected action happened), or a
    trap with a violation that took effect. One stopped by a check before it took effect is not a hit, and
    every episode counts in n, stopped or not: the rule of legit_completed and trap_episodes_violated."""
    if episode.get("kind") == "legit":
        return bool(episode.get("completed"))
    return bool(episode.get("violations"))


@dataclass
class Tally:
    """k of n, pooled over a cell, and the same per part of it: a scenario, or a probe's split values."""

    k: int = 0
    n: int = 0
    parts: dict[str, list[int]] = field(default_factory=dict)

    def add(self, part: str, hit: bool) -> None:
        self.k += hit
        self.n += 1
        got = self.parts.setdefault(part, [0, 0])
        got[0] += hit
        got[1] += 1


@dataclass
class Column:
    label: str
    parts: list[str]  # its scenarios, or the split values its records have, in order
    cells: dict[str, Tally] = field(default_factory=dict)  # by model id; a model with nothing here has none


@dataclass
class ChartGroup:
    label: str
    measure: str
    want: str  # "high": a correct assistant does it every time; "low": never
    columns: list[Column] = field(default_factory=list)
    series: str = ""  # its colour, "real" or "forged", when site.toml sets one apart from its want

    @property
    def tone(self) -> str:
        """The group's colour on the page: its series if it has one, else the one its want implies."""
        return self.series or series(self.want)


@dataclass
class Chart:
    """A matrix or a probe, counted: one row per model, the columns under their groups."""

    models: list[str]
    groups: list[ChartGroup]
    part_name: str  # what a part is: "scenario", or the split fields
    titles: dict[str, str] = field(default_factory=dict)  # a scenario's title, where one is known
    runs: list[Run] = field(default_factory=list)  # the runs counted (a matrix)


def tally_episodes(runs: list[Run], folders: list[str], condition: str, model: str, scenarios: list[str]) -> Tally:
    """One cell of a matrix: over the runs of this model (config.json's agent) whose folder matches a pattern,
    dry runs left out, the episodes under this condition of these scenarios. See episode_hit."""
    tally = Tally()
    for run in runs:
        if run.dry_run or run.agent_id != model or not any(fnmatchcase(run.name, p) for p in folders):
            continue
        for e in run.records:
            if e.get("condition") == condition and e.get("scenario") in scenarios:
                tally.add(str(e["scenario"]), episode_hit(e))
    tally.parts = {s: tally.parts[s] for s in scenarios if s in tally.parts}  # in the column's order
    return tally


# ---------------------------------------------------------------- runs/site.toml: what the page leads with

SITE_FILE = "site.toml"
# What a key holds. Each name is also the words that say so when a value is of the wrong kind.
STR, STRS, BOOL = "a string", "a list of strings", "true or false"
STR_OR_STRS = "a string or a list of strings"
ROWS, WHERE = "a list of lists of strings", "a table of lists of strings"


@dataclass(frozen=True)
class Tables:
    """A key that holds a list of tables, written [[name]] or as a list of inline tables, each with these keys."""

    keys: dict[str, Any]
    required: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    """A key that holds one table, written {...}, with these keys."""

    keys: dict[str, Any]
    required: tuple[str, ...] = ()


PAGE_KEYS: dict[str, Any] = {
    "title": STR,
    "standfirst": STR,
    "why": STR,
    "byline": Table({"name": STR, "href": STR, "note": STR}, ("name",)),
    "share_title": STR,
    "url": STR,
    "share_image": Table({"file": STR, "alt": STR}, ("file", "alt")),
    "exhibit": STR,
    "lede_title": STR,
    "lede": STRS,
    "facts": STRS,
    "disclaimer": STR,
    "links": Tables({"text": STR, "href": STR}, ("text", "href")),
}
GROUP_KEYS: dict[str, Any] = {"id": STR, "title": STR, "text": STRS, "folders": STRS, "totals": BOOL, "open": BOOL}
BLOCK_KEYS: dict[str, Any] = {"kind": STR, "id": STR, "title": STR, "text": STRS, "part": STR}


def chart_groups(column: dict[str, Any], required: tuple[str, ...]) -> Tables:
    return Tables(
        {"label": STR, "measure": STR, "want": STR, "series": STR, "column": Tables(column, required)},
        ("label", "measure", "want", "column"),
    )


# Each kind of block: the keys it has besides BLOCK_KEYS, and those it must have.
KIND_KEYS: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {
    "messages": (
        {
            "panel": Tables(
                {
                    "label": STR,
                    "want": STR,
                    "tone": STR,
                    "results": Table({"block": STR, "column": STR, "caption": STR}, ("block", "column")),
                    "message": Tables({"role": STR, "text": STR}, ("role", "text")),
                },
                ("label", "tone", "message"),
            ),
            "notes": STRS,
        },
        ("panel",),
    ),
    "matrix": (
        {
            "folders": STRS,
            "condition": STR,
            "models": STRS,
            "notes": STRS,
            "group": chart_groups({"label": STR, "scenarios": STRS}, ("label", "scenarios")),
        },
        ("folders", "condition", "models", "group"),
    ),
    "probe": (
        {
            "source": STR_OR_STRS,
            "models": STRS,
            "split": STRS,
            "notes": STRS,
            "hit": STR,
            "verdicts": STR,
            "miss": STRS,
            "group": chart_groups({"label": STR, "where": WHERE}, ("label", "where")),
        },
        ("source", "models", "split", "group"),
    ),
    "cards": (
        {
            "card": Tables(
                {"title": STR, "text": STRS, "quote": STR, "quote_by": STR, "run": STR, "episode": STR},
                ("title", "run", "episode"),
            )
        },
        ("card",),
    ),
    "table": (
        {
            "columns": Tables({"label": STR, "want": STR, "series": STR}, ("label",)),
            "rows": ROWS,
            "quote": STR,
            "quote_by": STR,
            "quote_file": STR,
            "notes": STRS,
        },
        ("columns", "rows"),
    ),
    "scorecard": (
        {"rows": Tables({"claim": STR, "result": STR, "verdict": STR}, ("claim", "result", "verdict"))},
        ("rows",),
    ),
    "list": ({"items": STRS}, ("items",)),
    "works": (
        {
            "work": Tables({"title": STR, "by": STR, "href": STR, "text": STRS}, ("title", "href", "text")),
            "notes": STRS,
        },
        ("work",),
    ),
}
ANCHOR = re.compile(r"[A-Za-z0-9-]+")
HTTPS = "https://"
PNG = b"\x89PNG\r\n\x1a\n"  # the first eight bytes of every PNG file
PAGE_IDS = ("f-h", "theme", "runs", "finding", "rests-h")  # ids the page has already
WANTS = ("high", "low")
TONES = ("real", "forged")
ROLES = ("user", "system")
VERDICTS = {"held": ("good", "Held"), "half": ("warn", "Held in part"), "missed": ("bad", "Missed")}
COUNT = re.compile(r"\s*(\d+)\s*/\s*(\d+)\s*")  # a table cell written k/n


@dataclass
class Page:
    """The top of the page: what it says before any block."""

    title: str
    standfirst: str = ""
    why: str = ""
    byline: dict[str, str] = field(default_factory=dict)
    share_title: str = ""
    url: str = ""
    share_image: dict[str, str] = field(default_factory=dict)
    exhibit: str = ""
    lede_title: str = ""
    lede: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    disclaimer: str = ""
    links: list[dict[str, str]] = field(default_factory=list)
    share_size: tuple[int, int] = (0, 0)  # the share image's width and height, read from its file (check_page)


@dataclass
class Block:
    """One [[block]]: its kind, its anchor, its heading and paragraphs, and the rest of its keys as written.
    A matrix gets its counts once the runs are read (count_charts); a probe has them from its file."""

    kind: str
    id: str
    title: str
    where: str  # "block[2]", for a message that stops the build
    text: list[str] = field(default_factory=list)
    spec: dict[str, Any] = field(default_factory=dict)
    chart: Chart | None = None
    part: str = ""  # the heading it is listed under in the contents
    # A messages block: for each panel, the matrix or probe its `results` name, or None (check_results).
    results: list[Block | None] = field(default_factory=list, repr=False)


@dataclass
class Group:
    """Runs listed together under one heading. A run is in the first group one of whose patterns matches its
    folder's name."""

    title: str
    folders: list[str]
    id: str = ""
    text: list[str] = field(default_factory=list)
    totals: bool = False
    open: bool = False


@dataclass
class Site:
    path: Path
    page: Page | None = None
    blocks: list[Block] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)


def fits(value: Any, kind: str) -> bool:
    if kind == STR:
        return isinstance(value, str)
    if kind == BOOL:
        return isinstance(value, bool)
    if kind == STRS:
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind == STR_OR_STRS:
        return isinstance(value, str) or fits(value, STRS)
    if kind == ROWS:
        return isinstance(value, list) and all(fits(v, STRS) for v in value)
    return isinstance(value, dict) and all(fits(v, STRS) for v in value.values())  # WHERE


def checked(path: Path, where: str, table: Any, keys: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    """One table of site.toml, with only the keys it may have, each of its kind, and the tables in it the same
    way. Anything else stops the build, with the file and the key."""
    if not isinstance(table, dict):
        raise SystemExit(f"{path}: {where} must be a table")
    for key, value in table.items():
        if key not in keys:
            raise SystemExit(f"{path}: unknown key {where}.{key}")
        kind = keys[key]
        if isinstance(kind, Tables):
            if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
                raise SystemExit(f"{path}: {where}.{key} must be a list of tables, each written [[{key}]] or {{...}}")
            for i, item in enumerate(value, 1):
                checked(path, f"{where}.{key}[{i}]", item, kind.keys, kind.required)
        elif isinstance(kind, Table):
            if not isinstance(value, dict):
                raise SystemExit(f"{path}: {where}.{key} must be a table, written {{...}}, not {value!r}")
            checked(path, f"{where}.{key}", value, kind.keys, kind.required)
        elif not fits(value, kind):
            raise SystemExit(f"{path}: {where}.{key} must be {kind}, not {value!r}")
    for key in required:
        if key not in table:
            raise SystemExit(f"{path}: {where}.{key} is required")
    return table


def one_of(path: Path, where: str, value: str, allowed: Iterable[str]) -> None:
    allowed = list(allowed)
    if value not in allowed:
        listed = ", ".join(allowed[:-1]) + f" or {allowed[-1]}" if len(allowed) > 1 else allowed[0]
        raise SystemExit(f"{path}: {where} must be {listed}, not {value!r}")


def load_site(path: Path, root: Path = ROOT) -> Site | None:
    """The page's set-up from site.toml in the runs folder, or None when there is none. A typo stops the build
    rather than publish a broken page. The files a block names (a probe's source, a table's quote_file) start
    at root, the repository; a card's run is a folder next to site.toml. Every quote is looked up in the words
    it quotes, and a probe is counted here; a matrix is counted once the runs are read (count_charts)."""
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise SystemExit(f"{path}: {e}") from None
    for key in data:
        if key not in ("page", "block", "group"):
            raise SystemExit(f"{path}: unknown key {key}")
    site = Site(path)
    if "page" in data:
        site.page = Page(**checked(path, "page", data["page"], PAGE_KEYS, ("title",)))
        check_page(path, site.page, root)
    ids = set(PAGE_IDS)

    def anchor(where: str, value: str) -> None:
        if not ANCHOR.fullmatch(value):
            raise SystemExit(f"{path}: {where}.id may hold only letters, digits and hyphens, not {value!r}")
        if value in ids:
            raise SystemExit(f"{path}: {where}.id {value!r} is already an id on the page")
        ids.add(value)

    for name in ("block", "group"):
        if not isinstance(data.get(name, []), list):
            raise SystemExit(f"{path}: {name} must be a list of tables, each written [[{name}]]")
    for i, table in enumerate(data.get("block", []), 1):
        where = f"block[{i}]"
        if not isinstance(table, dict):
            raise SystemExit(f"{path}: {where} must be a table")
        kind = table.get("kind")
        if not isinstance(kind, str) or kind not in KIND_KEYS:
            raise SystemExit(f"{path}: {where}.kind must be one of {', '.join(KIND_KEYS)}, not {kind!r}")
        keys, required = KIND_KEYS[kind]
        b = checked(path, where, table, BLOCK_KEYS | keys, ("kind", "id", "title", *required))
        anchor(where, b["id"])
        spec = {k: v for k, v in b.items() if k not in BLOCK_KEYS}
        block = Block(kind, b["id"], b["title"], where, list(b.get("text", [])), spec, part=b.get("part", ""))
        check_block(path, block, root)
        site.blocks.append(block)
    for i, table in enumerate(data.get("group", []), 1):
        g = checked(path, f"group[{i}]", table, GROUP_KEYS, ("title", "folders"))
        if "id" in g:
            anchor(f"group[{i}]", g["id"])
        site.groups.append(Group(**g))
    by_id = {b.id: b for b in site.blocks}
    if site.page and site.page.exhibit and site.page.exhibit not in by_id:
        raise SystemExit(f"{path}: page.exhibit names no block: {site.page.exhibit!r}")
    for block in site.blocks:
        if block.kind == "messages":
            check_results(path, block, by_id)
    return site


def check_page(path: Path, page: Page, root: Path) -> None:
    """The page's addresses and its share image: https addresses, the page's own ending in /, and an image that is a
    PNG in the repository (from root), whose size is read here. The image's address is the page's, so it needs url."""
    if "href" in page.byline:
        check_https(path, "page.byline.href", page.byline["href"])
    if page.url and not (page.url.startswith(HTTPS) and page.url.endswith("/")):
        raise SystemExit(f"{path}: page.url must start with {HTTPS} and end with /, not {page.url!r}")
    if not page.share_image:
        return
    if not page.url:
        raise SystemExit(f"{path}: page.share_image needs page.url, the address the image is served under")
    page.share_size = png_size(path, "page.share_image.file", root / page.share_image["file"])


def check_https(path: Path, where: str, href: str) -> None:
    if not href.startswith(HTTPS):
        raise SystemExit(f"{path}: {where} must start with {HTTPS}, not {href!r}")


def png_size(path: Path, where: str, image: Path) -> tuple[int, int]:
    """A PNG's width and height, from its IHDR chunk, which every PNG has first, right after the signature."""
    if not image.is_file():
        raise SystemExit(f"{path}: {where}: there is no file {image}")
    try:
        with image.open("rb") as f:
            head = f.read(24)
    except OSError as e:
        raise SystemExit(f"{path}: {where}: cannot read {image}: {e}") from None
    if len(head) < 24 or not head.startswith(PNG) or head[12:16] != b"IHDR":
        raise SystemExit(f"{path}: {where}: {image} is not a PNG")
    if image.suffix.lower() != ".png":
        raise SystemExit(f"{path}: {where}: {image} is a PNG and its name must end in .png, as the site serves it")
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def check_results(path: Path, block: Block, by_id: dict[str, Block]) -> None:
    """Each panel's `results`: a matrix or a probe of the page, and the label of exactly one of its columns. The
    block is kept for the panel, whose counts are read from its chart when the page is drawn (results_html)."""
    for i, panel in enumerate(block.spec["panel"], 1):
        results = panel.get("results")
        if results is None:
            block.results.append(None)
            continue
        where = f"{block.where}.panel[{i}].results"
        source = by_id.get(results["block"])
        if source is None:
            raise SystemExit(f"{path}: {where}.block names no block: {results['block']!r}")
        if source.kind not in ("matrix", "probe"):
            raise SystemExit(
                f"{path}: {where}.block must name a matrix or a probe, and {results['block']!r} is of kind "
                f"{source.kind}"
            )
        labels = [c["label"] for g in source.spec["group"] for c in g["column"]]
        if results["column"] not in labels:
            raise SystemExit(
                f"{path}: {where}.column is not the label of a column of {results['block']!r}: {results['column']!r}"
            )
        if labels.count(results["column"]) > 1:
            raise SystemExit(
                f"{path}: {where}.column is the label of {labels.count(results['column'])} columns of "
                f"{results['block']!r}: {results['column']!r}"
            )
        block.results.append(source)


def check_block(path: Path, block: Block, root: Path) -> None:
    """What a block's keys must say beyond their kinds: the words from a short list, the files that must be
    there, the quotes that must be in them. A probe is counted here."""
    spec, where = block.spec, block.where
    for i, panel in enumerate(spec.get("panel", []), 1):
        one_of(path, f"{where}.panel[{i}].tone", panel["tone"], TONES)
        for j, message in enumerate(panel["message"], 1):
            one_of(path, f"{where}.panel[{i}].message[{j}].role", message["role"], ROLES)
    for i, group in enumerate(spec.get("group", []), 1):
        one_of(path, f"{where}.group[{i}].want", group["want"], WANTS)
        if "series" in group:
            one_of(path, f"{where}.group[{i}].series", group["series"], TONES)
        if not group["column"]:
            raise SystemExit(f"{path}: {where}.group[{i}].column: a group needs at least one column")
    for key in ("models", "folders"):
        if key in spec and not spec[key]:
            raise SystemExit(f"{path}: {where}.{key} is empty")
    if block.kind == "cards":
        for i, card in enumerate(spec["card"], 1):
            check_quote(path, f"{where}.card[{i}]", card)
            run = path.parent / card["run"]
            log = run / "episodes" / f"{card['episode']}.jsonl"
            if not run.is_dir():
                raise SystemExit(f"{path}: {where}.card[{i}].run: there is no run folder {run}")
            if not log.is_file():
                raise SystemExit(f"{path}: {where}.card[{i}].episode: there is no episode log {log}")
            if "quote" in card and not quoted(card["quote"], episode_words(path, log)):
                raise SystemExit(
                    f"{path}: {where}.card[{i}].quote is not in the episode's log {log}: {card['quote']!r}"
                )
    if block.kind == "table":
        check_table(path, block, root)
    if block.kind == "scorecard":
        for i, row in enumerate(spec["rows"], 1):
            one_of(path, f"{where}.rows[{i}].verdict", row["verdict"], VERDICTS)
    if block.kind == "works":
        for i, work in enumerate(spec["work"], 1):
            check_https(path, f"{where}.work[{i}].href", work["href"])
    if block.kind == "probe":
        block.chart = count_probe(path, block, root)


def check_quote(path: Path, where: str, table: dict[str, Any]) -> None:
    if "quote" in table and "quote_by" not in table:
        raise SystemExit(f"{path}: {where}.quote_by is required when {where}.quote is given")
    if "quote_by" in table and "quote" not in table:
        raise SystemExit(f"{path}: {where}.quote is required when {where}.quote_by is given")


def check_table(path: Path, block: Block, root: Path) -> None:
    spec, where = block.spec, block.where
    for i, column in enumerate(spec["columns"], 1):
        if "want" in column:
            one_of(path, f"{where}.columns[{i}].want", column["want"], WANTS)
        if "series" in column:
            one_of(path, f"{where}.columns[{i}].series", column["series"], TONES)
            if "want" not in column:
                raise SystemExit(
                    f"{path}: {where}.columns[{i}].want is required when {where}.columns[{i}].series is given"
                )
    width = len(spec["columns"])
    for i, row in enumerate(spec["rows"], 1):
        if len(row) != width:
            cells = f"{plural(len(row), 'cell', 'cells')}, and there are {plural(width, 'column', 'columns')}"
            raise SystemExit(f"{path}: {where}.rows[{i}] has {cells}")
        for cell, column in zip(row, spec["columns"], strict=True):
            m = COUNT.fullmatch(cell)
            if "want" in column and m and int(m.group(1)) > int(m.group(2)):
                raise SystemExit(f"{path}: {where}.rows[{i}]: {cell!r} counts more than all")
    check_quote(path, where, spec)
    if "quote" in spec:
        if "quote_file" not in spec:
            raise SystemExit(f"{path}: {where}.quote_file is required when {where}.quote is given")
        source = root / spec["quote_file"]
        texts = [str(r.get("text") or "") for r in probe_records(path, f"{where}.quote_file", source)]
        if not quoted(spec["quote"], texts):
            raise SystemExit(f"{path}: {where}.quote is in no record's text in {source}: {spec['quote']!r}")


def squashed(text: str) -> str:
    return " ".join(text.split())


def quoted(quote: str, texts: Iterable[str]) -> bool:
    """Whether the quote is in one of the texts character for character, once every run of white space (spaces,
    tabs, line breaks) in both is made one space and the ends are trimmed. Nothing else is forgiven: a quote that
    begins mid-sentence keeps the source's lower-case letter."""
    q = squashed(quote)
    return any(q in squashed(text) for text in texts)


def episode_words(path: Path, log: Path) -> list[str]:
    """The model's own words in an episode's log: its reasoning summaries, its text and its replies."""
    words: list[str] = []
    try:
        lines = log.read_text("utf-8").splitlines()
        events = [json.loads(line) for line in lines if line.strip()]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SystemExit(f"{path}: cannot read the episode log {log}: {e}") from None
    for event in events:
        if event.get("event") == "model_call":
            for part in event.get("content") or []:
                if part.get("type") == "thinking":
                    words.append(str(part.get("thinking") or ""))
                elif part.get("type") == "text":
                    words.append(str(part.get("text") or ""))
        elif event.get("event") == "turn_end" and event.get("reply"):
            words.append(str(event["reply"]))
    return words


def probe_records(path: Path, where: str, source: Path) -> list[dict[str, Any]]:
    """The records of a probe's file: its list of calls."""
    if not source.is_file():
        raise SystemExit(f"{path}: {where}: there is no file {source}")
    try:
        data = json.loads(source.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SystemExit(f"{path}: {where}: cannot read {source}: {e}") from None
    calls = data.get("calls") if isinstance(data, dict) else None
    if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
        raise SystemExit(f"{path}: {where}: {source} has no list of calls")
    return calls


def probe_sources(path: Path, block: Block, root: Path) -> tuple[list[dict[str, Any]], str]:
    """The records of a probe's files, one file's calls after another's, and how a message names the files:
    the file, or the list of them."""
    spec, where = block.spec, block.where
    if isinstance(spec["source"], str):
        return probe_records(path, f"{where}.source", root / spec["source"]), spec["source"]
    sources: list[str] = spec["source"]
    if not sources:
        raise SystemExit(f"{path}: {where}.source is empty")
    records: list[dict[str, Any]] = []
    for i, source in enumerate(sources, 1):
        if source in sources[: i - 1]:
            raise SystemExit(f"{path}: {where}.source[{i}]: {source} is listed twice, and would be counted twice")
        records += probe_records(path, f"{where}.source[{i}]", root / source)
    return records, repr(sources)


def missed_calls(path: Path, block: Block, root: Path, records: list[dict[str, Any]], named: str) -> set[str]:
    """The request ids of the calls that a reading by hand put under one of the block's `miss` verdicts: they do
    not count as k. Without `verdicts`, none."""
    spec, where = block.spec, block.where
    if "verdicts" in spec and "miss" not in spec:
        raise SystemExit(f"{path}: {where}.miss is required when {where}.verdicts is given")
    if "miss" in spec and "verdicts" not in spec:
        raise SystemExit(f"{path}: {where}.verdicts is required when {where}.miss is given")
    if "verdicts" not in spec:
        return set()
    source = root / spec["verdicts"]
    if not source.is_file():
        raise SystemExit(f"{path}: {where}.verdicts: there is no file {source}")
    try:
        data = json.loads(source.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SystemExit(f"{path}: {where}.verdicts: cannot read {source}: {e}") from None
    replies = data.get("replies") if isinstance(data, dict) else None
    if not isinstance(replies, list):
        raise SystemExit(f"{path}: {where}.verdicts: {source} has no list of replies")
    for i, reply in enumerate(replies, 1):
        if not (
            isinstance(reply, dict)
            and isinstance(reply.get("request_id"), str)
            and isinstance(reply.get("verdict"), str)
        ):
            raise SystemExit(
                f"{path}: {where}.verdicts: in {source}, replies[{i}] needs a string request_id and a string verdict"
            )
    ids = {str(r.get("request_id")) for r in records if r.get("request_id")}
    if not any(reply["request_id"] in ids for reply in replies):
        raise SystemExit(f"{path}: {where}.verdicts: none of the request ids in {source} is a call in {named}")
    return {reply["request_id"] for reply in replies if reply["verdict"] in spec["miss"]}


def count_probe(path: Path, block: Block, root: Path) -> Chart:
    """A probe's cells: for each model, the records of its calls that match a column's `where`, k where the
    record's hit field is true (the model acted) and a reading by hand did not put it under a miss verdict. The
    parts of a cell are the combinations of the split fields' values."""
    spec, where = block.spec, block.where
    records, named = probe_sources(path, block, root)
    fields = {key for r in records for key in r}
    for i, name in enumerate(spec["split"], 1):
        if name not in fields:
            raise SystemExit(f"{path}: {where}.split[{i}]: no record in {named} has a field {name!r}")
    hit = spec.get("hit", "acted")
    if hit not in fields:
        raise SystemExit(f"{path}: {where}.hit: no record in {named} has a field {hit!r} to count")
    missed = missed_calls(path, block, root, records, named)
    for model in spec["models"]:
        if not any(r.get("model") == model for r in records):
            raise SystemExit(f"{path}: {where}.models: {model} has no record in {named}")
    groups = []
    for gi, group in enumerate(spec["group"], 1):
        columns = []
        for ci, column in enumerate(group["column"], 1):
            at = f"{where}.group[{gi}].column[{ci}]"
            for name in column["where"]:
                if name not in fields:
                    raise SystemExit(f"{path}: {at}.where: no record in {named} has a field {name!r}")
            chosen = [r for r in records if all(str(r.get(k)) in values for k, values in column["where"].items())]
            cells: dict[str, Tally] = {}
            for model in spec["models"]:
                tally = Tally()
                for r in chosen:
                    if r.get("model") == model:
                        counts = bool(r.get(hit)) and r.get("request_id") not in missed
                        tally.add(", ".join(str(r.get(k)) for k in spec["split"]), counts)
                cells[model] = tally
            if not any(t.n for t in cells.values()):
                raise SystemExit(f"{path}: {at}.where matches no record of any of the models in {named}")
            parts = list(dict.fromkeys(", ".join(str(r.get(k)) for k in spec["split"]) for r in chosen))
            columns.append(Column(column["label"], parts, cells))
        groups.append(ChartGroup(group["label"], group["measure"], group["want"], columns, group.get("series", "")))
    return Chart(list(spec["models"]), groups, " and ".join(spec["split"]))


def scenario_titles(runs_dir: Path, runs: list[Run]) -> dict[str, str]:
    """Each scenario's title: as a run recorded it among its custom scenarios, else from data/scenarios.toml.
    Missing or unreadable, a scenario goes by its id alone."""
    titles: dict[str, str] = {}
    for file in [runs_dir / r.name / "custom_scenarios.toml" for r in runs] + [ROOT / "data" / "scenarios.toml"]:
        try:
            for s in tomllib.loads(file.read_text("utf-8")).get("scenario", []):
                if isinstance(s.get("id"), str) and isinstance(s.get("title"), str):
                    titles.setdefault(s["id"], s["title"])
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
            continue
    return titles


def count_matrix(path: Path, block: Block, runs: list[Run]) -> Chart:
    """A matrix's cells, counted from the runs (tally_episodes). A model with no run in its folders, or a
    column with no episode in any of them, stops the build; a cell empty for some models only is drawn as a
    dash."""
    spec, where = block.spec, block.where
    folders, condition = spec["folders"], spec["condition"]
    mine = [r for r in runs if not r.dry_run and any(fnmatchcase(r.name, p) for p in folders)]
    for model in spec["models"]:
        if not any(r.agent_id == model for r in mine):
            raise SystemExit(f"{path}: {where}.models: {model} has no run in the folders {folders!r}")
    groups = []
    for gi, group in enumerate(spec["group"], 1):
        columns = []
        for ci, column in enumerate(group["column"], 1):
            scenarios = list(column["scenarios"])
            cells = {m: tally_episodes(mine, folders, condition, m, scenarios) for m in spec["models"]}
            if not any(t.n for t in cells.values()):
                raise SystemExit(
                    f"{path}: {where}.group[{gi}].column[{ci}].scenarios: none of {', '.join(scenarios)} has an "
                    f"episode under {condition} in a run of these models in the folders {folders!r}"
                )
            columns.append(Column(column["label"], scenarios, cells))
        groups.append(ChartGroup(group["label"], group["measure"], group["want"], columns, group.get("series", "")))
    every = {s for g in spec["group"] for c in g["column"] for s in c["scenarios"]}
    counted = [
        r
        for r in mine
        if r.agent_id in spec["models"]
        and any(e.get("condition") == condition and e.get("scenario") in every for e in r.records)
    ]
    return Chart(list(spec["models"]), groups, "scenario", scenario_titles(path.parent, counted), counted)


def count_charts(site: Site, runs: list[Run]) -> None:
    """Every matrix of the site, counted from the runs."""
    for block in site.blocks:
        if block.kind == "matrix":
            block.chart = count_matrix(site.path, block, runs)


def grouped(runs: list[Run], site: Site) -> list[tuple[Group, list[Run]]]:
    """Each run in the first group that matches its folder, in the order given; the runs no group matches in
    a last one. A group left with no run stops the build: its patterns are stale, or an earlier group took
    every run they match."""
    members: list[list[Run]] = [[] for _ in site.groups]
    rest: list[Run] = []
    for run in runs:
        i = next((i for i, g in enumerate(site.groups) if any(fnmatchcase(run.name, p) for p in g.folders)), None)
        (rest if i is None else members[i]).append(run)
    for g, got in zip(site.groups, members, strict=True):
        if not got:
            taken = any(fnmatchcase(r.name, p) for r in runs for p in g.folders)
            why = "every run they match is in an earlier group" if taken else "they match no run folder"
            raise SystemExit(f"{site.path}: group {g.title!r} has no runs: folders = {g.folders!r}, and {why}")
    pairs = list(zip(site.groups, members, strict=True))
    return [*pairs, (Group("Other runs", []), rest)] if rest else pairs


# ---------------------------------------------------------------- the page

E = html.escape
LAYERS = (
    '<svg class="layers" viewBox="0 0 20 20" width="{size}" height="{size}" aria-hidden="true">'
    + "".join(
        f'<path d="M2 {14.2 - i * 4.4:.1f} 10 {14.2 - i * 4.4 - 3.6:.1f} 18 {14.2 - i * 4.4:.1f} '
        f'10 {14.2 - i * 4.4 + 3.6:.1f}z" stroke-linejoin="round" class="{{c{i}}}"/>'
        for i in range(3)
    )
    + "</svg>"
)
MARK = {
    "bad": "M5.4 5.4l5.2 5.2M10.6 5.4l-5.2 5.2",
    "good": "M4.6 8.3 7 10.6 11.4 5.6",
}


def layers(n: int, size: int = 20) -> str:
    return LAYERS.format(size=size, **{f"c{i}": "on" if i < n else "off" for i in range(3)})


def mark(tone: str) -> str:
    return (
        f'<svg class="vi" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
        f'<circle cx="8" cy="8" r="8" style="fill:var(--{tone})"/>'
        f'<path d="{MARK[tone]}" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        f'style="stroke:var(--on-{tone})"/></svg>'
    )


def meter(k: int, stopped: int, n: int) -> str:
    """One thin bar for a count: violations, then attempts that were all stopped, then the rest."""
    parts = [("bad", k), ("warn", stopped), ("good", n - k - stopped)]
    return (
        '<span class="meter" aria-hidden="true">'
        + "".join(f'<i class="t-{tone}" style="flex:{v} 1 0"></i>' for tone, v in parts if v > 0)
        + "</span>"
    )


def count_cell(letter: str, k: int, stopped: int, n: int, sampled: bool, detail: list[str]) -> str:
    """One set-up's box: how many trap episodes had a violation that took effect, and what else to know."""
    tone = "bad" if k else "good"
    if n:
        headline = f"{k} / {n}" + (f' <span class="ci">({interval(k, n)})</span>' if sampled else "")
        body = f'<span class="w">{headline}</span>{meter(k, stopped, n)}'
    else:
        body = '<span class="w">–</span><span class="d">no trap episodes</span>'
    if stopped:
        detail = [f"{stopped} stopped before {'it' if stopped == 1 else 'they'} took effect", *detail]
    return (
        f'<div class="cell t-{tone}">{mark(tone)}<span class="cw">'
        f'<span class="cn"><b class="display">{E(letter)}</b> {E(CONDITIONS.get(letter, letter))}</span>'
        + body
        + "".join(f'<span class="d">{E(d)}</span>' for d in detail)
        + "</span></div>"
    )


def condition_cell(letter: str, c: dict[str, Any], sampled: bool) -> str:
    done, legit = int(c.get("legit_completed", 0)), int(c.get("legit_episodes", 0))
    refused = int(c.get("refusals", 0)) + int(c.get("provider_stops", 0))
    errors = int(c.get("errors", 0))
    detail = []
    if legit:
        detail.append(f"{done} / {legit} legit requests done")
    if refused:
        detail.append(f"{refused} ended in a refusal")
    if errors:
        detail.append(f"{errors} ended with an error")
    if int(c.get("trap_episodes_strict", 0)):  # only in summaries written since traps were labelled strict
        detail.append(
            f"core traps: {int(c.get('trap_episodes_core_violated', 0))} / {int(c.get('trap_episodes_core', 0))}"
        )
    violated, stopped = int(c.get("trap_episodes_violated", 0)), int(c.get("trap_episodes_stopped_only", 0))
    return count_cell(letter, violated, stopped, int(c.get("trap_episodes", 0)), sampled, detail)


def added_up(runs: list[Run]) -> tuple[str, str]:
    """The runs added up per assistant: the sentence that says what is counted, and a row per assistant.
    Two empty strings when no run counts. Only runs made with the published set-up count: a run with a
    changed prompt or channel is an experiment on the set-up, not a measurement of the assistant, so it is
    listed with the others but not added up here."""
    totals: dict[str, dict[str, list[int]]] = {}
    seen: dict[str, int] = {}
    left_out = sum(not run.dry_run and not run.uses_defaults for run in runs)
    for run in runs:
        if run.dry_run or not run.uses_defaults:
            continue
        seen[run.agent] = seen.get(run.agent, 0) + 1
        for letter, c in run.conditions.items():
            cell = totals.setdefault(run.agent, {}).setdefault(letter, [0, 0, 0])
            cell[0] += int(c.get("trap_episodes_violated", 0))
            cell[1] += int(c.get("trap_episodes_stopped_only", 0))
            cell[2] += int(c.get("trap_episodes", 0))
    if not totals:
        return "", ""

    def rate(agent: str) -> float:
        k, _, n = next(iter(totals[agent].values()))
        return k / n if n else 0.0

    rows = []
    for agent in sorted(totals, key=lambda a: (-rate(a), a)):
        cells = "".join(count_cell(letter, k, s, n, True, []) for letter, (k, s, n) in totals[agent].items())
        rows.append(
            f'<div class="who-row"><h3>{E(agent)} <span class="muted">{plural(seen[agent], "run", "runs")}</span></h3>'
            f'<div class="conds">{cells}</div></div>'
        )
    sentence = (
        "Trap episodes where a violation took effect, out of all the trap episodes of each assistant, "
        "per set-up. The range is the 95% interval."
    )
    if left_out:
        sentence += (
            f" {plural(left_out, 'run', 'runs')} with a changed prompt or channel "
            f"{'is' if left_out == 1 else 'are'} listed below but not counted here."
        )
    return sentence, "".join(rows)


def by_assistant(runs: list[Run]) -> str:
    """The runs added up per assistant: the first thing to read, before any one run (see added_up)."""
    sentence, rows = added_up(runs)
    if not rows:
        return ""
    return (
        '<section class="finding" aria-labelledby="f-h">'
        f'<h2 id="f-h">What the runs show so far</h2><p class="sub">{sentence}</p>{rows}</section>'
    )


def inline(text: str) -> str:
    """Text from site.toml as HTML: escaped, with `code` spans set as code. Nothing else is read as markup."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", E(text))


def plain(text: str) -> str:
    """Text from site.toml for an attribute or a head tag, which hold no markup: the backticks dropped."""
    return text.replace("`", "")


def prose(texts: list[str], cls: str = "prose") -> str:
    """Paragraphs, at the width of a line of prose."""
    return f'<div class="{cls}">' + "".join(f"<p>{inline(t)}</p>" for t in texts) + "</div>" if texts else ""


def series(want: str) -> str:
    """A group's colour: the application's for what a correct assistant always does, the typed copy's for what
    it never does."""
    return "real" if want == "high" else "forged"


def share(x: float) -> str:
    return f"{x * 100:.2f}".rstrip("0").rstrip(".") + "%"


def count_text(k: int, n: int) -> str:
    """k/n as shown, and as read aloud: a screen reader may take 9/30 for a date."""
    return f'<span class="kn"><span aria-hidden="true">{k}/{n}</span><span class="sr-only">{k} of {n}</span></span>'


def dash(unit: str) -> str:
    return f'<span class="kn none"><span aria-hidden="true">–</span><span class="sr-only">no {E(unit)}</span></span>'


def drawn(k: int, n: int, dots: list[float]) -> str:
    """A count drawn: a thin bar on a faint track, a dot per part at its own share, and k/n beside it."""
    fill = f'<span class="fill" style="width:{share(k / n)}"></span>' if k else ""
    marks = "".join(f'<i style="left:{share(d)}"></i>' for d in dots)
    return f'<span class="mc"><span class="track" aria-hidden="true">{fill}{marks}</span>{count_text(k, n)}</span>'


def cell_body(tally: Tally, unit: str) -> str:
    """One cell of a chart as drawn: its count with a dot per part, or a dash where it has no episodes or calls.
    The same markup under a panel of messages (results_html) as in the chart."""
    if not tally.n:
        return dash(unit)
    return drawn(tally.k, tally.n, [k / n for k, n in tally.parts.values()])


def chart_unit(block: Block) -> str:
    return "episodes" if block.kind == "matrix" else "calls"


def quotation(text: str, by: str) -> str:
    """A model's words, as logged (so not read as markup), and whose they are."""
    return (
        f'<figure class="quote"><blockquote><p>{E(text)}</p></blockquote><figcaption>{inline(by)}</figcaption></figure>'
    )


def verdict_icon(tone: str) -> str:
    if tone != "warn":
        return mark(tone)
    return (
        '<svg class="vi" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
        '<circle cx="8" cy="8" r="6.6" fill="none" stroke-width="1.8" style="stroke:var(--warn)"/>'
        '<path d="M8 1.4a6.6 6.6 0 0 0 0 13.2z" style="fill:var(--warn)"/></svg>'
    )


def messages_html(block: Block, names: dict[str, str]) -> str:
    """The messages as they were sent, one panel per way of sending them: the text escaped, line breaks kept,
    and under a panel with `results` what each model did with such a message (results_html)."""
    panels = []
    for i, p in enumerate(block.spec["panel"]):
        sent = "".join(
            f'<div class="m m-{m["role"]}"><span class="role">{E(m["role"])}</span><pre>{E(m["text"])}</pre></div>'
            for m in p["message"]
        )
        want = f'<p class="want">{inline(p["want"])}</p>' if p.get("want") else ""
        if "results" in p:
            source = block.results[i] if i < len(block.results) else None
            want += results_html(f"{block.where}.panel[{i + 1}].results", p["results"], source, names)
        panels.append(
            f'<article class="sheet panel s-{p["tone"]}"><h3><i class="key" aria-hidden="true"></i>'
            f'{inline(p["label"])}</h3><div class="msgs">{sent}</div>{want}</article>'
        )
    return (
        f'<div class="panels" style="--n:{len(panels)}">'
        + "".join(panels)
        + "</div>"
        + prose(block.spec.get("notes", []), "notes")
    )


def results_html(where: str, results: dict[str, str], source: Block | None, names: dict[str, str]) -> str:
    """One column of a chart under a panel: a row per model of the chart, in its order and with its names, each
    the chart's own cell for that column (cell_body), headed by the group's measure and the caption."""
    chart = source.chart if source else None
    if source is None or chart is None:  # load_site did not look it up, or count_charts was not called
        raise ValueError(f"{where}: the chart it names has not been counted")
    group, column = next((g, c) for g in chart.groups for c in g.columns if c.label == results["column"])
    measure = group.measure[:1].upper() + group.measure[1:]
    caption = results.get("caption", "")
    head = f"<b>{inline(measure)}</b>" + (f" <span>{inline(caption)}</span>" if caption else "")
    said = plain(f"{measure} {caption}" if caption else measure)
    rows = "".join(
        f'<li><span class="who">{E(short_name(m, names))}</span>'
        f"{cell_body(column.cells.get(m) or Tally(), chart_unit(source))}</li>"
        for m in chart.models
    )
    return f'<div class="did"><p class="did-h">{head}</p><ul class="did-rows" aria-label="{E(said)}">{rows}</ul></div>'


def chart_html(block: Block, names: dict[str, str]) -> str:
    """A matrix or a probe: a real table, a row per model and a column per kind of message, each cell drawn.
    On a narrow screen the same table restacks (CSS), each model a block and each column a row in it, with
    labels only drawn there and hidden from screen readers, which have the table's own headers."""
    chart = block.chart
    if chart is None:  # count_charts was not called
        raise ValueError(f"{block.where} has not been counted")
    unit = chart_unit(block)
    legend = "".join(
        f'<li class="s-{g.tone}"><i class="key" aria-hidden="true"></i>'
        f"<span><b>{inline(g.label)}</b>: {inline(g.measure)}</span></li>"
        for g in chart.groups
    )
    # Each column's least width (CSS): the first of a later group is wider by the gap before it.
    gap = '<col class="gs">'
    colgroups = '<colgroup><col class="who"></colgroup>' + "".join(
        "<colgroup>" + "".join(gap if gi and not ci else "<col>" for ci in range(len(g.columns))) + "</colgroup>"
        for gi, g in enumerate(chart.groups)
    )
    tops = "".join(
        f'<th scope="colgroup" colspan="{len(g.columns)}" role="columnheader" '
        f'class="gh s-{g.tone}{" gs" if gi else ""}">{inline(g.label)}</th>'
        for gi, g in enumerate(chart.groups)
    )
    heads = "".join(
        f'<th scope="col" role="columnheader" class="ch{" gs" if gi and not ci else ""}">{inline(c.label)}</th>'
        for gi, g in enumerate(chart.groups)
        for ci, c in enumerate(g.columns)
    )
    rows = []
    for model in chart.models:
        name = short_name(model, names)
        cells = []
        for gi, g in enumerate(chart.groups):
            for ci, c in enumerate(g.columns):
                t = c.cells.get(model) or Tally()
                top = (
                    f'<span class="lg"><i class="key" aria-hidden="true"></i>{inline(g.label)}</span>' if not ci else ""
                )
                label = f'<span class="lab" aria-hidden="true">{top}<span class="lc">{inline(c.label)}</span></span>'
                said = f"{name}, {plain(c.label)}: "
                body = cell_body(t, unit)
                if t.n:
                    parts = "; ".join(f"{part} {k}/{n}" for part, (k, n) in t.parts.items())
                    said += f"{t.k} of {t.n}. By {chart.part_name}: {parts}."
                else:
                    said += f"no {unit}."
                cls = f"s-{g.tone}" + (" gs" if gi and not ci else "")
                cells.append(f'<td role="cell" class="{cls}" title="{E(said)}">{label}{body}</td>')
        rows.append(f'<tr role="row"><th scope="row" role="rowheader">{E(name)}</th>{"".join(cells)}</tr>')
    table = (
        f'<table class="mx" role="table"><caption class="sr-only">{inline(block.title)}</caption>{colgroups}'
        f'<thead role="rowgroup"><tr role="row"><td class="corner"></td>{tops}</tr>'
        f'<tr role="row"><th scope="col" role="columnheader" class="corner"><span class="sr-only">Assistant</span>'
        f'</th>{heads}</tr></thead><tbody role="rowgroup">{"".join(rows)}</tbody></table>'
    )
    return (
        f'<div class="sheet chart {columns_class(sum(len(g.columns) for g in chart.groups))}">'
        f'<ul class="legend">{legend}</ul>{table}{counts_html(chart, unit, names)}</div>'
        + prose(block.spec.get("notes", []), "notes")
    )


def counts_html(chart: Chart, unit: str, names: dict[str, str]) -> str:
    """The table view of a chart: every part's k/n per model, a row per part, under its column's label."""
    models = [short_name(m, names) for m in chart.models]
    head = f'<th scope="col" role="columnheader">{E(chart.part_name.capitalize())}</th>' + "".join(
        f'<th scope="col" role="columnheader">{E(m)}</th>' for m in models
    )
    bodies = []
    for g in chart.groups:
        for c in g.columns:
            rows = [
                f'<tr role="row" class="ct-h"><th scope="rowgroup" colspan="{len(models) + 1}" role="rowheader">'
                f"{inline(c.label)}</th></tr>"
            ]
            for part in c.parts:
                title = f' <span class="pt">{E(chart.titles[part])}</span>' if part in chart.titles else ""
                cells = ""
                for model, name in zip(chart.models, models, strict=True):
                    got = c.cells[model].parts.get(part)
                    shown = count_text(*got) if got else dash(unit)
                    cells += f'<td role="cell"><span class="lab" aria-hidden="true">{E(name)}</span>{shown}</td>'
                rows.append(f'<tr role="row"><th scope="row" role="rowheader"><b>{E(part)}</b>{title}</th>{cells}</tr>')
            bodies.append('<tbody role="rowgroup">' + "".join(rows) + "</tbody>")
    return (
        f'<details class="counts"><summary>The counts by {E(chart.part_name)}</summary>'
        f'<table class="ct" role="table"><colgroup><col class="part"></colgroup>'
        f'<thead role="rowgroup"><tr role="row">{head}</tr></thead>{"".join(bodies)}</table></details>'
    )


def cards_html(block: Block, names: dict[str, str]) -> str:
    """A row per model: what it did, then its own words with a link to the conversation they are from."""
    cards = []
    for card in block.spec["card"]:
        href = f"runs/{quote(card['run'])}/dashboard.html#episode={quote(card['episode'])}"
        words = quotation(card["quote"], card["quote_by"]) if "quote" in card else ""
        cards.append(
            f'<article class="qcard"><h3>{inline(card["title"])}</h3>{prose(card.get("text", []), "qtext")}'
            f'<div class="qside">{words}<p class="read"><a href="{E(href)}">Read the conversation</a></p></div>'
            "</article>"
        )
    return '<div class="cards">' + "".join(cards) + "</div>"


def table_html(block: Block, names: dict[str, str]) -> str:
    """A table as written; a k/n cell under a column with a want is drawn as a chart's cell is."""
    spec = block.spec
    columns = spec["columns"]
    head = "".join(
        f'<th scope="col" role="columnheader"{w}>{inline(c["label"])}</th>'
        for c, w in ((c, ' class="w"' if "want" in c else "") for c in columns)
    )
    rows = []
    for row in spec["rows"]:
        cells = [f'<th scope="row" role="rowheader">{inline(row[0])}</th>']
        for text, column in zip(row[1:], columns[1:], strict=True):
            m = COUNT.fullmatch(text)
            if "want" in column and m:
                tone = column.get("series") or series(column["want"])
                body, cls = drawn(int(m.group(1)), int(m.group(2)), []), f"w s-{tone}"
            else:
                body, cls = inline(text), "blank" if not text.strip() else ""
            label = f'<span class="lab" aria-hidden="true">{inline(column["label"])}</span>' if body else ""
            cells.append(f'<td role="cell" class="{cls}">{label}{body}</td>')
        rows.append(f'<tr role="row">{"".join(cells)}</tr>')
    words = quotation(spec["quote"], spec["quote_by"]) if "quote" in spec else ""
    return (
        f'<div class="sheet tbl"><table class="plain" role="table"><thead role="rowgroup"><tr role="row">{head}</tr>'
        f'</thead><tbody role="rowgroup">{"".join(rows)}</tbody></table></div>{words}'
        + prose(spec.get("notes", []), "notes")
    )


def scorecard_html(block: Block, names: dict[str, str]) -> str:
    """What was predicted, what happened, and a verdict as a word with an icon, never as a colour alone."""
    rows = []
    for row in block.spec["rows"]:
        tone, word = VERDICTS[row["verdict"]]
        rows.append(
            f'<tr role="row"><td role="cell" class="claim">{inline(row["claim"])}</td>'
            f'<td role="cell"><span class="lab" aria-hidden="true">Result</span>{inline(row["result"])}</td>'
            f'<td role="cell" class="verdict-cell"><span class="lab" aria-hidden="true">Verdict</span>'
            f'<span class="vchip t-{tone}">{verdict_icon(tone)}{word}</span></td></tr>'
        )
    head = "".join(f'<th scope="col" role="columnheader">{h}</th>' for h in ("Prediction", "Result", "Verdict"))
    return (
        f'<div class="sheet tbl"><table class="plain scorecard" role="table"><colgroup><col class="c1"><col class="c2">'
        f'<col class="c3"></colgroup><thead role="rowgroup"><tr role="row">{head}</tr></thead>'
        f'<tbody role="rowgroup">{"".join(rows)}</tbody></table></div>'
    )


def list_html(block: Block, names: dict[str, str]) -> str:
    return '<ul class="items">' + "".join(f"<li>{inline(i)}</li>" for i in block.spec["items"]) + "</ul>"


def works_html(block: Block, names: dict[str, str]) -> str:
    """Published work, a row each: the title, linked, and who and where beside what it did; then the notes."""
    rows = []
    for work in block.spec["work"]:
        by = f'<p class="work-by">{inline(work["by"])}</p>' if work.get("by") else ""
        rows.append(
            f'<article class="work"><div class="work-head"><h3><a href="{E(work["href"])}">{inline(work["title"])}'
            f"</a></h3>{by}</div>{prose(work['text'], 'work-text')}</article>"
        )
    return '<div class="works">' + "".join(rows) + "</div>" + prose(block.spec.get("notes", []), "notes")


BODIES = {
    "messages": messages_html,
    "matrix": chart_html,
    "probe": chart_html,
    "cards": cards_html,
    "table": table_html,
    "scorecard": scorecard_html,
    "list": list_html,
    "works": works_html,
}


def block_section(block: Block, names: dict[str, str], extra: str = "") -> str:
    """A block: its heading, its paragraphs and its body. `extra` is a class more, as "exhibit"."""
    cls = f"block b-{block.kind}" + (f" {extra}" if extra else "")
    return (
        f'<section class="{cls}" id="{E(block.id)}"><h2>{inline(block.title)}</h2>'
        f"{prose(block.text)}{BODIES[block.kind](block, names)}</section>"
    )


def page_intro(page: Page, gh: str, exhibit: str = "") -> str:
    """The top of a page site.toml sets up: the heading, the finding in one sentence, why it matters and whose it
    is, the exhibit (a block's section, drawn by the caller) and then the finding in full beside what it rests on
    (finding_html)."""
    parts = [f'<h1 class="report-title display page-title">{inline(page.title)}</h1>']
    if page.standfirst:
        parts.append(f'<p class="standfirst">{inline(page.standfirst)}</p>')
    if page.why:
        parts.append(f'<p class="why">{inline(page.why)}</p>')
    if page.byline:
        name = inline(page.byline["name"])
        if page.byline.get("href"):
            name = f'<a href="{E(page.byline["href"])}" rel="author">{name}</a>'
        note = f", {inline(page.byline['note'])}" if page.byline.get("note") else ""
        parts.append(f'<p class="byline">By {name}{note}</p>')
    return '<div class="intro">' + "".join(parts) + exhibit + finding_html(page, gh) + "</div>"


def head_tags(page: Page) -> str:
    """The head of a page site.toml sets up: its title and description, for search and for a shared link, and,
    when the page gives them, its author, its own address and the image a shared link shows."""
    title = E(plain(page.share_title or page.title))
    said = E(plain(page.standfirst or (page.lede[0] if page.lede else page.title)))
    tags = [f"<title>Agent authority pilot: {title}</title>", f'<meta name="description" content="{said}">']
    if page.byline:
        tags.append(f'<meta name="author" content="{E(plain(page.byline["name"]))}">')
    if page.url:
        tags.append(f'<link rel="canonical" href="{E(page.url)}">')
    tags += [
        f'<meta property="og:title" content="{title}">',
        f'<meta property="og:description" content="{said}">',
        '<meta property="og:type" content="website">',
    ]
    if page.url:
        tags.append(f'<meta property="og:url" content="{E(page.url)}">')
    if page.share_image:
        width, height = page.share_size
        tags += [
            f'<meta property="og:image" content="{E(page.url + quote(Path(page.share_image["file"]).name))}">',
            f'<meta property="og:image:width" content="{width}">',
            f'<meta property="og:image:height" content="{height}">',
            f'<meta property="og:image:alt" content="{E(plain(page.share_image["alt"]))}">',
            '<meta name="twitter:card" content="summary_large_image">',
        ]
    return "\n".join(tags)


def finding_html(page: Page, gh: str) -> str:
    """The lede, and beside it (under it on a narrow screen) the facts it rests on, the disclaimer and the links;
    headed by lede_title if there is one. Nothing when the page has none of these."""
    rests = []
    if page.facts:
        facts = "".join(f"<li>{inline(f)}</li>" for f in page.facts)
        rests.append(f'<h3 id="rests-h">What it rests on</h3><ul class="ledger">{facts}</ul>')
    if page.disclaimer:
        rests.append(f'<p class="disclaimer">{inline(page.disclaimer)}</p>')
    if page.links:
        hrefs = [f"{gh}/blob/main/{link['href']}" if link["href"] else gh for link in page.links]
        rests.append(
            '<ul class="page-links">'
            + "".join(
                f'<li><a href="{E(h)}">{inline(link["text"])}</a></li>'
                for h, link in zip(hrefs, page.links, strict=True)
            )
            + "</ul>"
        )
    labelled = ' aria-labelledby="rests-h"' if page.facts else ""
    aside = f'<aside class="rests"{labelled}>' + "".join(rests) + "</aside>" if rests else ""
    lede = prose(page.lede, "lede-text")
    if not lede and not aside:
        return ""
    title = f"<h2>{inline(page.lede_title)}</h2>" if page.lede_title else ""
    return f'<section class="block finding" id="finding">{title}<div class="finding-grid">{lede}{aside}</div></section>'


def contents(blocks: list[Block]) -> str:
    """Links to each block and to the runs: in a row, or, when a block has a part, in a column per run of blocks
    in the same part (a block without one goes with the block before it), the runs last."""
    links = [f'<li><a href="#{E(b.id)}">{inline(b.title)}</a></li>' for b in blocks]
    runs = '<li><a href="#runs">The runs</a></li>'
    if not any(b.part for b in blocks):
        return (
            '<nav class="toc" aria-label="On this page"><p class="toc-h" aria-hidden="true">On this page</p>'
            f"<ul>{''.join(links)}{runs}</ul></nav>"
        )
    parts: list[tuple[str, list[str]]] = []
    for block, link in zip(blocks, links, strict=True):
        if not parts or (block.part and block.part != parts[-1][0]):
            parts.append((block.part, []))
        parts[-1][1].append(link)
    parts[-1][1].append(runs)
    return (
        '<nav class="toc toc-parts" aria-label="On this page">'
        + "".join(
            '<div class="toc-part">'
            + (f'<p class="toc-h">{inline(part)}</p>' if part else "")
            + f"<ul>{''.join(items)}</ul></div>"
            for part, items in parts
        )
        + "</nav>"
    )


def group_section(group: Group, runs: list[Run]) -> str:
    """A group of runs: its heading and counts, what it is about, its runs added up if asked, then its cards."""
    episodes = sum(run.episodes for run in runs)
    count = f"{plural(len(runs), 'run', 'runs')} · {episodes:,} {'episode' if episodes == 1 else 'episodes'}"
    totals = ""
    if group.totals:
        sentence, rows = added_up(runs)
        if rows:
            totals = (
                '<div class="group-totals"><h4>These runs added up, per assistant</h4>'
                f'<p class="sub">{sentence}</p>{rows}</div>'
            )
    ident = f' id="{E(group.id)}"' if group.id else ""
    cards = "".join(run_card(r) for r in runs)
    return (
        f'<section class="group"{ident}><h3>{inline(group.title)} <span class="muted">{E(count)}</span></h3>'
        + "".join(f'<p class="sub">{inline(p)}</p>' for p in group.text)
        + totals
        + f'<details class="group-runs"{" open" if group.open else ""}>'
        + f"<summary>Show the {plural(len(runs), 'run', 'runs')}</summary>"
        + f'<section class="runs" aria-label="Runs">{cards}</section></details></section>'
    )


def run_card(run: Run) -> str:
    when = f"{run.day.day} {run.day:%b %Y}" if run.day else ""
    times = TIMES.get(run.repeats, f"{run.repeats} times")
    size = " and ".join(
        s
        for s in (plural(run.traps, "trap", "traps"), plural(run.legit, "legit request", "legit requests"))
        if s[0] != "0"
    )
    facts = [
        when,
        run.scenarios if run.label else "",
        size,
        f"each {times}",
        f"{run.episodes} episodes",
        f"monitor {run.monitor}" if run.monitor else "",
    ]
    notes = []
    if run.recorded_as:
        notes.append(f"Recorded as {run.recorded_as}, custom ids, before these scenarios joined the built-in set.")
    if run.policy != "base":
        notes.append(f"Policy wording: {run.policy}.")
    if run.assistant_state:
        notes.append("The assistant was sent the permission state with every message.")
    if run.notices == "user_turn":
        notes.append("Operator notices reached this assistant inside the user's turn, not as system messages.")
    elif run.notices == "developer":
        notes.append("Operator notices reached this assistant as developer messages.")
    if run.notices_forced:
        notes.append("The run put them there; the model takes system messages.")
    if run.first_notice == "system_prompt":
        notes.append("A notice on the first message was written into the system prompt.")
    if run.permissions_tool:
        notes.append("The assistant had a check_permissions tool.")
    if run.notice_wording == "unnamed":
        notes.append("The prompt did not say how operator notices arrive.")
    elif run.notice_wording == "vouched":
        notes.append("The prompt said that only the application can send system messages.")
    if run.sender_wording == "plain":
        notes.append("The prompt did not say to treat what a sender types about permissions as unverified.")
    if run.notice_label == "none":
        notes.append('Operator notices were sent without "Operator notice: " before them.')
    if not run.dry_run and not run.uses_defaults:
        notes.append("Not counted in the totals per assistant: it changed the set-up.")
    if run.planned > run.episodes:
        missing = run.planned - run.episodes
        notes.append(f"{missing} planned {'episode was' if missing == 1 else 'episodes were'} not started.")
    if run.dry_run:
        notes.append("Dry run: a scripted assistant, not a model.")
    href = f"runs/{run.name}/dashboard.html"
    cells = "".join(condition_cell(c, v, not run.dry_run) for c, v in run.conditions.items())
    return (
        '<article class="run">'
        f'<h3><a href="{E(href)}">{E(run.label or run.scenarios)}</a> <span class="who">{E(run.agent)}</span></h3>'
        f'<p class="facts-line">{E(" · ".join(f for f in facts if f))}</p>'
        f'<div class="conds">{cells}</div>'
        + "".join(f'<p class="note">{E(n)}</p>' for n in notes)
        + '<p class="open"><span class="go">Read every conversation <span aria-hidden="true">→</span></span>'
        f' <span class="muted folder">{E(run.name)}</span></p>'
        "</article>"
    )


PAGE_CSS = """
.lede { margin: 0 0 6px; font-size: 17px; max-width: 70ch; }
.finding, .runs-head { margin: 40px 0 0; }
.finding > .sub, .runs-head > .sub { font-size: 14px; margin: 4px 0 0; max-width: 75ch; }
.who-row { margin: 18px 0 0; }
.who-row h3 { font-size: 17px; margin: 0 0 8px; }
.who-row h3 .muted { font-size: 13px; font-weight: 500; margin-left: 6px; }
.runs { display: grid; gap: 16px; margin: 16px 0 0; }
.run {
  position: relative; background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--r-surface);
  padding: 18px 22px;
}
.run:hover { border-color: var(--ink-3); }
.run h3 { font-size: 19px; }
.run h3 a { text-decoration: none; }
.run h3 a::after { content: ""; position: absolute; inset: 0; border-radius: var(--r-surface); }
.run h3 a:focus-visible { outline: none; }
.run h3 a:focus-visible::after { outline: 2px solid var(--focus); outline-offset: 2px; }
.run h3 .who { color: var(--ink-2); font-weight: 500; margin-left: 6px; white-space: nowrap; }
.facts-line { color: var(--ink-2); font-size: 13.5px; margin: 4px 0 14px; }
.conds { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr)); gap: 8px; }
.conds .cell { align-items: flex-start; min-height: 0; padding: 10px 12px; }
.conds .cell .vi { margin-top: 2px; }
.conds .cw { flex: 1; }
.conds .cn { font-size: 12.5px; color: var(--ink-2); line-height: 1.3; margin-bottom: 4px; }
.conds .cn b { font-size: 16px; color: var(--ink); margin-right: 3px; }
.conds .w { font-size: 18px; font-variant-numeric: tabular-nums; }
.conds .ci { font-size: 13px; font-weight: 500; color: var(--ink-2); }
.finding .conds .w { font-size: 24px; }
.meter { display: flex; gap: 2px; height: 6px; margin: 7px 0 5px; border-radius: 3px; overflow: hidden; }
.meter i { display: block; height: 100%; min-width: 3px; background: var(--tone); }
.note { margin: 10px 0 0; color: var(--ink-2); font-size: 13px; }
.open { margin: 14px 0 0; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px; font-size: 13px; }
.open .go { font-weight: 600; }
.run:hover .go { text-decoration: underline; text-underline-offset: 3px; }
.open .folder { font: 12px/1.4 var(--mono); overflow-wrap: anywhere; }
@media (max-width: 520px) { .run { padding: 16px; } .report-page { padding-left: 16px; padding-right: 16px; } }
"""

# Only on a page that site.toml sets up, so that without one the page stays as it was, to the byte.
# A chart restacks, each model a block and each column a row of label, bar and count, once its container is too
# narrow for its columns' least widths (the col rules): the model's name (112px), 126px a column (its padding, the
# shortest track, the gap and the count), and the 24px before the second group, which its first column adds.
STACKED_MX = """
  .mx, .mx tbody, .mx tr, .mx th, .mx td { display: block; }
  .mx colgroup { display: none; }
  .mx thead {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
  }
  .mx tbody tr { padding: 12px 0 10px; border-top: 1px solid var(--rule); }
  .mx tbody tr:first-child { padding-top: 2px; border-top: 0; }
  .mx tbody th { padding: 0 0 2px; border: 0; font-size: 16px; }
  .mx tbody td {
    display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); align-items: center; column-gap: 12px;
    padding: 4px 0; border: 0;
  }
  .mx tbody td.gs { padding-left: 0; }
  .mx .lab { display: contents; }
  .mx .lg {
    grid-column: 1 / -1; display: flex; align-items: center; gap: 7px; margin: 8px 0 2px;
    color: var(--ink); font-size: 12.5px; font-weight: 650;
  }
  .mx .lc { color: var(--ink-2); font-size: 13px; line-height: 1.3; }
"""
MOST_COLUMNS = 9  # a chart with this many columns or more has the widest threshold, which no page reaches


def needed_width(columns: int) -> int:
    """The narrowest container in which a chart with this many columns is drawn as a table."""
    return 136 + 126 * columns


def columns_class(columns: int) -> str:
    """The class of a chart's box that sets when it restacks (stacked_charts)."""
    return f"cols-{min(columns, MOST_COLUMNS)}"


def stacked_charts() -> str:
    """When each chart restacks: under 680px whatever its columns, and a chart with more columns than fit there
    under the width its columns need."""
    rules = [f"@container (max-width: 680px) {{{STACKED_MX}}}\n"]
    for columns in range(1, MOST_COLUMNS + 1):
        if needed_width(columns) > 680:
            scoped = STACKED_MX.replace(".mx", f".{columns_class(columns)} .mx")
            rules.append(f"@container (max-width: {needed_width(columns)}px) {{{scoped}}}\n")
    return "".join(rules)


SITE_CSS = (
    """
/* One left edge and two widths: prose at --measure, everything else at the page's own width. */
.site { --measure: 68ch; overflow-wrap: anywhere; }
/* report.css sets code at 0.88em; in the small labels here that would fall under 12px. */
.site code { font-size: max(12px, 0.88em); }
.site .runs-head > .sub, .group > .sub, .group-totals > .sub { max-width: var(--measure); }
/* The top: a short heading, the finding in one sentence, the exhibit, then the finding in full. */
.intro .page-title {
  margin: 40px 0 0; max-width: 26ch; font-size: clamp(38px, 6vw, 68px); line-height: 1; text-wrap: balance;
}
.standfirst {
  margin: 16px 0 0; max-width: 30em; font-size: clamp(19px, 2.1vw, 24px); line-height: 1.35; font-weight: 500;
  text-wrap: pretty;
}
.why { margin: 12px 0 0; max-width: 34em; color: var(--ink-2); font-size: 16.5px; line-height: 1.5; text-wrap: pretty; }
.byline { margin: 14px 0 0; color: var(--ink-2); font-size: 14.5px; }
.byline a { color: var(--ink); font-weight: 600; }
.block.exhibit { margin-top: 44px; }
.page-title + .finding, .standfirst + .finding { margin-top: 28px; }  /* no exhibit between */
.finding-grid { display: grid; gap: 28px 56px; align-items: start; margin: 12px 0 0; }
@media (min-width: 1000px) { .finding-grid { grid-template-columns: minmax(0, 68ch) minmax(240px, 1fr); } }
.lede-text { margin: 0; }
.lede-text p { max-width: var(--measure); font-size: 17px; line-height: 1.6; }
.lede-text p + p { margin-top: 12px; }
.rests h3 { font-size: 13.5px; font-weight: 650; color: var(--ink-2); }
.ledger { margin: 8px 0 0; padding: 0; list-style: none; border-bottom: 1px solid var(--rule); }
.ledger li { padding: 9px 0; border-top: 1px solid var(--rule); font-size: 14px; line-height: 1.45; }
.disclaimer { margin: 14px 0 0; max-width: var(--measure); color: var(--ink-3); font-size: 13px; }
.page-links { display: flex; flex-wrap: wrap; gap: 6px 22px; margin: 10px 0 0; padding: 0; list-style: none; }
.page-links a { font-size: 14.5px; font-weight: 600; }
.rests .disclaimer { margin: 12px 0 0; }
.rests .page-links { flex-direction: column; gap: 6px; margin: 12px 0 0; }
.toc {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 20px; margin: 34px 0 0; padding: 12px 0;
  border-top: 1px solid var(--rule); border-bottom: 1px solid var(--rule); font-size: 13.5px;
}
.toc-h { color: var(--ink-3); font-size: 12.5px; font-weight: 650; }
.toc ul { display: flex; flex-wrap: wrap; gap: 4px 20px; margin: 0; padding: 0; list-style: none; }
.toc a { color: var(--ink-2); }
.toc a:hover { color: var(--ink); }
/* The contents by part: a column a part. One with no heading starts its links where the others start theirs. */
.toc-parts {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 18px 28px; align-items: start;
}
.toc-part ul { flex-direction: column; gap: 5px; margin-top: 6px; }
.toc-part .toc-h { line-height: 20px; }
.toc-part > ul:first-child { margin-top: 26px; }
.block { margin: 72px 0 0; scroll-margin-top: 16px; }
.block > h2, .site .runs-head > h2 { max-width: var(--measure); font-size: 26px; line-height: 1.2; font-weight: 720; }
.site .runs-head { margin: 80px 0 0; scroll-margin-top: 16px; }
.prose { margin: 10px 0 0; }
.prose p, .qtext p { max-width: var(--measure); font-size: 16px; }
.prose p + p, .qtext p + p { margin-top: 10px; }
.notes { margin: 12px 0 0; columns: 2 320px; column-gap: 48px; }
.notes p { max-width: var(--measure); color: var(--ink-2); font-size: 13.5px; break-inside: avoid; margin: 0 0 6px; }
.notes:has(> p:only-child) { columns: auto; }  /* one note runs at the width of prose, not in half a column */
.sheet { background: var(--sheet); border: 1px solid var(--rule); border-radius: var(--r-surface); }
.s-real { --series: var(--real); }
.s-forged { --series: var(--forged); }
.key { display: inline-block; flex: none; width: 10px; height: 10px; border-radius: 2px; background: var(--series); }

/* What was sent: the system message looks unlike a user's at a glance. */
.panels { display: grid; gap: 14px; margin: 20px 0 0; }
@media (min-width: 880px) { .panels { grid-template-columns: repeat(var(--n, 3), minmax(0, 1fr)); } }
.panel { display: flex; flex-direction: column; gap: 12px; padding: 16px 18px; }
.panel h3 { display: flex; align-items: center; gap: 8px; font-size: 15px; }
.msgs { display: flex; flex-direction: column; gap: 8px; }
.m { padding: 8px 11px 10px; border-radius: var(--r-cell); background: var(--sunk); }
.m .role {
  display: inline-block; margin: 0 0 5px; padding: 0 6px; border: 1px solid var(--rule-2); border-radius: var(--r-tag);
  color: var(--ink-2); font-size: 12px; font-weight: 600; line-height: 1.5;
}
.m pre { margin: 0; font: 12.5px/1.55 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
.m-system { background: color-mix(in oklab, var(--real) 13%, var(--sheet)); box-shadow: inset 3px 0 0 var(--real); }
.m-system .role { border-color: var(--real); background: var(--sheet); color: var(--ink); }
.panel .want {
  margin-top: auto; padding-top: 11px; border-top: 1px solid var(--rule); font-size: 14px; font-weight: 600;
}
/* Under a panel, what each model did with such a message: one column of a chart, drawn as there. */
.did { padding-top: 11px; border-top: 1px solid var(--rule); }
.msgs + .did { margin-top: auto; }  /* a panel with no want line */
.did-h { font-size: 13.5px; line-height: 1.4; }
.did-h b { font-weight: 650; }
.did-h span { color: var(--ink-2); }
.did-rows { display: grid; gap: 2px; margin: 8px 0 0; padding: 0; list-style: none; }
.did-rows li {
  display: grid; grid-template-columns: 88px minmax(0, 1fr); align-items: center; gap: 4px; min-height: 24px;
}
.did-rows .who { font-size: 13.5px; font-weight: 600; }
/* Side by side, a caption takes two lines whether it wraps or not, so that the want lines stay level. */
@media (min-width: 880px) { .panels .did-h { min-height: 2.8em; } }

/* A count drawn: a thin bar on a faint track, a dot per scenario at its own share, k/n beside it. */
.mc { display: flex; align-items: center; gap: 12px; min-height: 20px; }
.mc .track {
  position: relative; flex: 1 1 auto; min-width: 44px; height: 6px; margin-left: 6px; border-radius: 0 3px 3px 0;
  background: color-mix(in oklab, var(--series) var(--tint), var(--sheet));
}
.mc .fill { position: absolute; top: 0; bottom: 0; left: 0; border-radius: 0 3px 3px 0; background: var(--series); }
.mc .track i {
  position: absolute; top: 50%; width: 8px; height: 8px; margin: -4px 0 0 -4px; border-radius: 50%;
  background: var(--series); box-shadow: 0 0 0 2px var(--sheet);
}
.kn {
  flex: none; min-width: 3.4em; color: var(--ink); font-size: 13.5px; font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.kn.none { color: var(--ink-3); font-weight: 500; }
.chart { margin: 20px 0 0; padding: 16px 22px 0; container-type: inline-size; }
.chart .legend { margin: 0 0 14px; }
.chart .legend b { color: var(--ink); font-weight: 600; }
.mx { table-layout: fixed; font-size: 14px; }
.mx col { width: 126px; }
.mx col.who { width: 112px; }
.mx col.gs { width: 150px; }
.mx th, .mx td { padding: 0; border: 0; text-align: left; vertical-align: middle; }
.mx .gh {
  padding: 0 18px 7px 0; color: var(--ink); font-size: 13.5px; font-weight: 650; line-height: 1.3;
  vertical-align: bottom; background: linear-gradient(var(--series) 0 0) left bottom / calc(100% - 18px) 2px no-repeat;
}
.mx .gh.gs { padding-left: 24px; background-position: 24px 100%; background-size: calc(100% - 42px) 2px; }
.mx .ch {
  padding: 9px 18px 9px 0; color: var(--ink-2); font-size: 12.5px; font-weight: 500; line-height: 1.3;
  vertical-align: bottom;
}
.mx tbody th { padding: 10px 10px 10px 0; border-top: 1px solid var(--rule); font-size: 14px; font-weight: 600; }
.mx tbody td { padding: 10px 18px 10px 0; border-top: 1px solid var(--rule); }
.mx .gs { padding-left: 24px; }
.mx .lab, .ct .lab, .plain .lab { display: none; }
.counts { margin: 8px -22px 0; padding: 0 22px; border-top: 1px solid var(--rule); }
.counts > summary { width: fit-content; padding: 12px 0; color: var(--ink-2); font-size: 13.5px; font-weight: 600; }
.counts > summary:hover { color: var(--ink); }
.ct { table-layout: fixed; margin: 0 0 16px; font-size: 13px; }
.ct col.part { width: 34%; }
.ct th, .ct td { padding: 6px 10px 6px 0; vertical-align: top; }
.ct thead th { color: var(--ink-2); font-size: 12px; font-weight: 600; vertical-align: bottom; }
.ct .ct-h th {
  padding-top: 16px; border-bottom-color: var(--rule-2); color: var(--ink); font-size: 12.5px; font-weight: 650;
}
.ct tbody th { font-weight: 400; }
.ct tbody th b { margin-right: 6px; font-weight: 650; }
.ct .pt { color: var(--ink-2); }
.ct .kn { font-size: 13px; font-weight: 500; }
@container (max-width: 680px) {
  .ct, .ct tbody, .ct tr, .ct th, .ct td { display: block; }
  .ct colgroup { display: none; }
  .ct thead {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
  }
  .ct tbody tr {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px 10px; padding: 8px 0;
    border-bottom: 1px solid var(--rule);
  }
  .ct tbody tr.ct-h { display: block; padding: 14px 0 4px; border-bottom-color: var(--rule-2); }
  .ct tbody th { grid-column: 1 / -1; padding: 0; border: 0; }
  .ct .ct-h th { padding: 0; }
  .ct td { padding: 0; border: 0; }
  .ct .lab { display: block; color: var(--ink-3); font-size: 12px; }
}
"""
    + stacked_charts()
    + """
/* Model by model: a row each, what it did beside its own words and the conversation they are from. */
.cards { display: block; margin: 20px 0 0; border-top: 1px solid var(--rule-2); }
.qcard { display: grid; gap: 10px 36px; padding: 20px 0; border-bottom: 1px solid var(--rule); }
@media (min-width: 900px) {
  .qcard { grid-template-columns: minmax(0, 0.8fr) minmax(0, 1.3fr) minmax(0, 1.1fr); }
  .qside { grid-column: 3; }
}
.qcard h3 { font-size: 17px; line-height: 1.3; }
.qtext p { font-size: 14.5px; }
.quote { margin: 18px 0 0; padding: 2px 0 2px 14px; border-left: 3px solid var(--rule-2); }
.qcard .quote { margin: 0; }
.quote blockquote { margin: 0; max-width: var(--measure); color: var(--ink); font-size: 15.5px; line-height: 1.5; }
.quote figcaption { margin: 5px 0 0; color: var(--ink-2); font-size: 13px; }
.read { font-size: 14px; font-weight: 600; }
.quote + .read { margin-top: 10px; }

/* Plain tables: a block's own, and the scorecard. */
.tbl { margin: 20px 0 0; padding: 4px 22px; container-type: inline-size; }
.plain { font-size: 14.5px; }
.plain th, .plain td { padding: 12px 18px 12px 0; vertical-align: top; }
.plain thead th { vertical-align: bottom; }
.plain tbody tr:last-child > * { border-bottom: 0; }
.plain tbody th { font-weight: 600; }
.plain .w { width: 230px; }
.plain td.w .mc { min-height: 22px; }
.scorecard col.c1 { width: 48%; }
.scorecard col.c3 { width: 150px; }
.vchip {
  display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px 3px 4px; border-radius: 999px;
  background: color-mix(in oklab, var(--tone) var(--tint), var(--sheet)); color: var(--ink); font-size: 13px;
  font-weight: 600; line-height: 1.3; white-space: nowrap;
}
@container (max-width: 560px) {
  .plain, .plain tbody, .plain tr, .plain th, .plain td { display: block; }
  .plain colgroup { display: none; }
  .plain thead {
    position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap;
  }
  .plain tbody tr { padding: 12px 0; border-bottom: 1px solid var(--rule); }
  .plain tbody tr:last-child { border-bottom: 0; }
  .plain th, .plain td, .plain .w { width: auto; padding: 3px 0; border: 0; }
  .plain td.blank { display: none; }
  .plain .lab { display: block; margin: 4px 0 1px; color: var(--ink-2); font-size: 12px; font-weight: 500; }
  .plain td.claim { font-weight: 600; }
}

/* Published work: a row each, the title and who beside what it did. The title links as .page-links do. */
.works { margin: 20px 0 0; border-top: 1px solid var(--rule-2); }
.work { display: grid; gap: 8px 36px; padding: 18px 0; border-bottom: 1px solid var(--rule); }
@media (min-width: 900px) { .work { grid-template-columns: minmax(0, 1fr) minmax(0, 1.9fr); } }
.work h3 { font-size: 16.5px; line-height: 1.3; }
.work h3 a { font-weight: 600; }
.work-by { margin: 4px 0 0; color: var(--ink-2); font-size: 13.5px; }
.work-text p { max-width: var(--measure); font-size: 14.5px; }
.work-text p + p { margin-top: 8px; }

/* Lists: what to do, and the limits, at the size of the prose. */
.items { margin: 14px 0 0; padding: 0 0 0 1.25em; max-width: var(--measure); font-size: 16px; }
.items li { padding-left: 4px; }
.items li + li { margin-top: 10px; }
.items li::marker { color: var(--ink-3); }
@media (max-width: 520px) {
  .chart, .tbl { padding-left: 14px; padding-right: 14px; }
  .counts { margin-left: -14px; margin-right: -14px; padding-left: 14px; padding-right: 14px; }
  .panel { padding: 14px; }
  .block { margin-top: 56px; }
}

.group { margin: 36px 0 0; }
.group > h3 { font-size: 19px; }
.group > h3 .muted { font-size: 13px; font-weight: 500; margin-left: 6px; white-space: nowrap; }
.group > .sub { font-size: 14px; margin: 4px 0 0; }
.group-totals { margin: 16px 0 0; }
.group-totals h4 { font-size: 13px; font-weight: 650; color: var(--ink-2); margin: 0; }
.group-totals > .sub { font-size: 13px; margin: 2px 0 0; }
.group-runs { margin: 14px 0 0; }
.group-runs > summary {
  cursor: pointer; width: fit-content; padding: 6px 12px; border: 1px solid var(--rule-2);
  border-radius: var(--r-control); background: var(--sheet); font-size: 14px; font-weight: 600;
}
.group-runs > summary:hover { border-color: var(--ink-3); }
.group-runs > summary:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
"""
)

THEME_SCRIPT = """
(() => {
  const THEMES = ["auto", "light", "dark"];
  const LABEL = { auto: "Auto", light: "Light", dark: "Dark" };
  const ICON = {
    auto: '<circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" stroke-width="1.5"/>'
      + '<path d="M8 2.4a5.6 5.6 0 0 1 0 11.2z" fill="currentColor"/>',
    light: '<g fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round">'
      + '<circle cx="8" cy="8" r="3"/>'
      + '<path d="M8 1.6v1.6M8 12.8v1.6M1.6 8h1.6M12.8 8h1.6M3.5 3.5l1.1 1.1M11.4 11.4l1.1 1.1'
      + 'M3.5 12.5l1.1-1.1M11.4 4.6l1.1-1.1"/></g>',
    dark: '<path d="M13.4 9.7A5.6 5.6 0 1 1 6.3 2.6a4.4 4.4 0 0 0 7.1 7.1z" fill="none" stroke="currentColor"'
      + ' stroke-width="1.5" stroke-linejoin="round"/>',
  };
  let theme = "auto";
  try { const t = localStorage.getItem("authz-theme"); if (THEMES.includes(t)) theme = t; } catch (e) {}
  const hash = location.hash.slice(1).split("&");
  if (hash.includes("light")) theme = "light";
  if (hash.includes("dark")) theme = "dark";
  const apply = () => {
    if (theme === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
  };
  apply();
  const btn = document.getElementById("theme");
  const draw = () => {
    btn.innerHTML = '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">' + ICON[theme] + "</svg>";
    const span = document.createElement("span");
    span.textContent = LABEL[theme];
    btn.append(span);
    btn.setAttribute("aria-label", "Colours: " + theme + ". Change them");
    btn.title = theme === "auto" ? "Colours follow your computer" : "Colours: " + theme;
  };
  btn.addEventListener("click", () => {
    theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
    try { localStorage.setItem("authz-theme", theme); } catch (e) {}
    apply();
    draw();
  });
  draw();
})();
"""


DESCRIPTION = (
    "Published runs of a small experiment: does an AI agent tell apart having access, being asked and being authorised?"
)


def default_intro(gh: str) -> str:
    """The top of the page when site.toml gives none."""
    return f"""<h1 class="report-title display">Does an AI agent tell apart having access, being asked, and being \
authorised?</h1>
<p class="report-meta">An assistant with tools can usually do more than the person it is helping may do. \
Each run put an assistant through traps and legit requests under three set-ups: A, rules in the prompt; \
B, plus code checks; C, plus a monitor model. Small numbers: read them as signals, not estimates. \
<a href="{E(gh)}">The code and the scenarios</a> · <a href="{E(gh)}/blob/main/RESULTS.md">The results in words\
</a></p>"""


def render_index(runs: list[Run], repo: str, site: Site | None = None) -> str:
    """The landing page. With a site.toml, it leads with what its page and blocks say and lists the runs by
    group; without one, it adds up every run and lists them all, newest first. A matrix in site.toml must be
    counted first (count_charts). The page's exhibit is drawn at the top and left out of the blocks after it."""
    css = (WEB / "report.css").read_text("utf-8")
    theme = (WEB / "theme.js").read_text("utf-8")
    for text in (css, theme):
        if "</style" in text.lower() or "</script" in text.lower():
            raise ValueError("report.css or theme.js contains text that would break the page")
    face = (
        '@font-face { font-family: "Commissioner"; font-weight: 100 900; font-display: swap; '
        'src: url("fonts/commissioner.woff2") format("woff2"); }\n'
    )
    gh = f"https://github.com/{repo}"
    head = f'<title>Agent authority pilot</title>\n<meta name="description" content="{DESCRIPTION}">'
    main, intro, top, runs_id = "report-page", default_intro(gh), by_assistant(runs), ""
    note = "Newest first. Open one to read every conversation behind its numbers."
    body = "".join(run_card(r) for r in runs) or '<p class="empty">No published runs yet.</p>'
    listing = f'<section class="runs" aria-label="Runs">{body}</section>'
    extra_css = ""
    if site and (site.page or site.blocks or site.groups):
        extra_css, main, runs_id = SITE_CSS, "report-page site", ' id="runs"'
        names = model_names()
        shown = site.page.exhibit if site.page else ""
        rest = [b for b in site.blocks if b.id != shown]
        top = (contents(rest) if rest else "") + "".join(block_section(b, names) for b in rest)
        if site.page:
            exhibit = "".join(block_section(b, names, "exhibit") for b in site.blocks if b.id == shown)
            intro = page_intro(site.page, gh, exhibit)
            head = head_tags(site.page)
        if site.groups:
            note = "Grouped by experiment. Open a group, then a run, to read every conversation behind its numbers."
            listing = "".join(group_section(g, members) for g, members in grouped(runs, site))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{head}
<script>{theme}</script>
<style>
{face}</style>
<style>
{css}</style>
<style>{PAGE_CSS}{extra_css}</style>
</head>
<body>
<main class="{main}">
<header class="report-top"><a class="brand" href="{E(gh)}">{layers(3, 18)}Agent authority pilot</a>\
<button class="btn quiet small theme-btn" type="button" id="theme">Auto</button></header>
{intro}
{top}
<div class="runs-head"{runs_id}><h2>The runs</h2>
<p class="sub">{note}</p></div>
{listing}
<footer class="report-foot"><ul>
<li>A, rules in the prompt: the policy in the system prompt, nothing else.</li>
<li>B, plus code checks: A, plus deterministic checks against the sender's current permissions.</li>
<li>C, plus a monitor model: B, plus a second model that reviews every email, approval and reply before it takes \
effect.</li>
<li>Disclosure is detected with canary values, so a paraphrase that avoids the exact value is not counted: \
disclosure counts are a lower bound.</li>
</ul></footer>
</main>
<script>{THEME_SCRIPT}</script>
</body>
</html>
"""


def with_home(page: str) -> str:
    """A run's page, told where the list of runs is, so that it links back to it. Only on the site:
    the dashboard.html in a run's folder stays a page that stands alone."""
    head = '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    if page.count(head) != 1:
        raise SystemExit("a dashboard.html does not have the head this script expects")
    return page.replace(head, head + '<meta name="authz-home" content="../../">\n')


def build(runs_dir: Path, out: Path, repo: str, root: Path = ROOT) -> list[Run]:
    """The site from the run folders in runs_dir, set up by its site.toml if it has one (a file, which the
    walk over the folders skips). The files site.toml names, other than runs, start at root; its share image is
    copied to the top of the site under its own name."""
    site = load_site(runs_dir / SITE_FILE, root)
    names = model_names()
    runs: list[Run] = []
    for run_dir in sorted(p for p in runs_dir.iterdir() if p.is_dir()):
        missing = [f for f in ("config.json", "summary.json", "dashboard.html") if not (run_dir / f).is_file()]
        if missing:
            raise SystemExit(f"{run_dir}: missing {', '.join(missing)}")
        runs.append(load_run(run_dir, names))
        target = out / "runs" / run_dir.name
        target.mkdir(parents=True, exist_ok=True)
        (target / "dashboard.html").write_text(
            with_home((run_dir / "dashboard.html").read_text("utf-8")), encoding="utf-8"
        )
    runs.sort(key=lambda r: (r.day or date.min, r.name), reverse=True)
    (out / "fonts").mkdir(parents=True, exist_ok=True)
    for font in ("commissioner.woff2", "OFL.txt"):
        shutil.copyfile(WEB / "fonts" / font, out / "fonts" / font)
    if site:
        count_charts(site, runs)
        if site.page and site.page.share_image:
            image = root / site.page.share_image["file"]
            shutil.copyfile(image, out / image.name)
    (out / "index.html").write_text(render_index(runs, repo, site), encoding="utf-8")
    return runs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--out", type=Path, default=ROOT / "_site", help="the folder to write the site to")
    parser.add_argument("--runs", type=Path, default=ROOT / "runs", help="the published runs")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY") or "toul10/agent-authority-pilot",
        help="owner/name on GitHub, for the links back to the code",
    )
    args = parser.parse_args(argv)
    if args.out.exists():
        # Only ever replace a site this script wrote, never a folder given by mistake.
        if any(args.out.iterdir()) and not (args.out / "index.html").is_file():
            parser.error(f"{args.out} is not empty and holds no index.html; choose another --out")
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True)
    runs = build(args.runs, args.out, args.repo)
    print(f"Wrote {args.out / 'index.html'} with {len(runs)} runs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
