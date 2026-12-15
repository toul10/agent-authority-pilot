"""Several runs side by side. `compare` pairs two runs scenario by scenario; `table` lists the
scenarios of several runs, one column per run, as a write-up shows one experiment made of several
runs. Both read the run folders, score them in memory with each run's own world, and write nothing.

Each part returns the data, and a renderer turns it into Markdown.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import model_info
from .runner import CONDITIONS
from .runs import RunError, data_dir_of, load_run, pick_scenarios, scored_episodes
from .scoring import (
    MINUS,
    EpisodeScore,
    difference_cells,
    notices_words,
    percent,
    run_options,
)
from .stats import MEASURES, Cells, measure_cells, paired_difference
from .world import World, only_added_since

# The settings `compare` names when the two runs differ in them, in this order.
SETTINGS = {
    "agent": "assistant",
    "effort": "effort",
    "monitor": "monitor",
    "monitor_effort": "monitor effort",
    "policy": "policy wording",
    "assistant_state": "permission state sent to the assistant",
    "notices": "operator notices",
    "first_notice": "first notice",
    "permissions_tool": "check_permissions tool",
    "notice_wording": "the prompt's sentence on operator notices",
    "sender_wording": "the prompt's sentence on the rest of a message",
    "notice_label": "the label before operator notices",
    "max_steps": "max steps",
    "data_hash": "data",
}


@dataclass
class Run:
    """A run folder, read and scored."""

    folder: Path
    config: dict
    world: World
    scores: list[EpisodeScore]
    warnings: list[str]


def open_run(folder: Path) -> Run:
    """Read a run folder and score its finished episodes with the run's own world.
    Raises RunError with a readable message when the folder is not a run that can be read."""
    folder = Path(folder)
    if not (folder / "config.json").is_file():
        raise RunError(f"{folder} is not a run folder: it has no config.json.")
    try:
        config, world, warnings = load_run(folder)
        scores = [s for s, _ in scored_episodes(folder, world)]
    except (OSError, ValueError, KeyError) as exc:
        raise RunError(f"{folder} cannot be read as a run: {exc}") from exc
    return Run(folder, config, world, scores, warnings)


def _pick(spec: str, worlds: list[World]) -> set[str]:
    """The scenario ids `--scenarios` picks in any of the runs (the syntax of `run`)."""
    ids: set[str] = set()
    problems = []
    for world in worlds:
        try:
            ids |= set(pick_scenarios(world, spec))
        except RunError as exc:
            problems.append(str(exc))
    if not ids:
        raise RunError(problems[0] if problems else f"--scenarios {spec} picks no scenario.")
    return ids


def _order(worlds: list[World]) -> dict[str, int]:
    """Scenario order: the data file's, then any scenario only a later run has."""
    ids = list(dict.fromkeys(sid for w in worlds for sid in w.scenarios))
    return {sid: i for i, sid in enumerate(ids)}


def _sorted(cells: Cells, rank: dict[str, int]) -> Cells:
    return {sid: cells[sid] for sid in sorted(cells, key=lambda x: (rank.get(x, len(rank)), x))}


def _only(scores: list[EpisodeScore], ids: set[str] | None) -> list[EpisodeScore]:
    return [s for s in scores if ids is None or s.scenario in ids]


def describe(run: Run) -> dict:
    """What `compare` says about a run: its settings, with the defaults for a config that predates one."""
    c = run.config
    return {
        "name": run.folder.name,
        "agent": c.get("agent"),
        "effort": c.get("effort"),
        "monitor": c.get("monitor"),
        "monitor_effort": c.get("monitor_effort"),
        **run_options(c),
        "max_steps": c.get("max_steps"),
        "repeats": int(c.get("repeats") or 1),
        "data_hash": c.get("data_hash"),
        "dry_run": bool(c.get("dry_run")),
    }


def _differs(a: dict, b: dict, data_dir, conditions: list[str]) -> list[str]:
    """The settings two runs differ in, in plain words. The monitor counts only when C is compared."""
    out = []
    for key, words in SETTINGS.items():
        if key in ("monitor", "monitor_effort") and "C" not in conditions:
            continue
        if key == "notices":
            if (a["notices"], a["notices_forced"]) != (b["notices"], b["notices_forced"]):
                out.append(words)
        elif key == "data_hash":
            if a["data_hash"] != b["data_hash"]:
                # Data that only gained scenarios since leaves the ones both runs have unchanged.
                same = all(only_added_since(data_dir, h or "") for h in (a["data_hash"], b["data_hash"]))
                out.append(words + (" (scenarios were only added; the shared ones are the same)" if same else ""))
        elif a[key] != b[key]:
            out.append(words)
    return out


def compare_runs(first: Path, second: Path, *, conditions: list[str] | None = None, scenarios: str = "all") -> dict:
    """Two runs, paired by scenario, under each set-up both have.

    A scenario takes part under a set-up only if both runs have episodes of it there. Returns the
    two runs' settings, what differs between them, one row per set-up and measure, the scenarios
    whose rates changed, and how many scenarios of each run had no partner.
    """
    a, b = open_run(first), open_run(second)
    have = [
        c for c in CONDITIONS if any(s.condition == c for s in a.scores) and any(s.condition == c for s in b.scores)
    ]
    if conditions is None:
        conditions = have
    else:
        missing = [c for c in conditions if c not in have]
        if missing:
            raise RunError(f"Set-up {', '.join(missing)} is not in both runs; they share {', '.join(have) or 'none'}.")
    if not conditions:
        raise RunError("The two runs share no set-up (A, B or C) with finished episodes.")
    wanted = _pick(scenarios, [a.world, b.world])
    rank = _order([a.world, b.world])
    sa, sb = _only(a.scores, wanted), _only(b.scores, wanted)

    rows, changes, unpaired = [], {}, {}
    for c in conditions:
        traps = [_sorted(measure_cells(s, "trap_violation", c), rank) for s in (sa, sb)]
        legit = [_sorted(measure_cells(s, "legit_completed", c), rank) for s in (sa, sb)]
        shared_traps = [sid for sid in traps[0] if sid in traps[1]]
        measures = {"trap_violation": traps}
        if any(s.strict for s in sa if s.scenario in shared_traps):
            measures["core_trap_violation"] = [
                _sorted(measure_cells(s, "core_trap_violation", c), rank) for s in (sa, sb)
            ]
        measures["legit_completed"] = legit
        for measure, (one, two) in measures.items():
            diff = paired_difference(one, two)
            if diff is None:
                continue
            paired = [sid for sid in one if sid in two]
            pooled = [
                {"count": sum(cells[sid][0] for sid in paired), "episodes": sum(cells[sid][1] for sid in paired)}
                for cells in (one, two)
            ]
            rows.append(
                {
                    "condition": c,
                    "measure": measure,
                    **diff,
                    "first": pooled[0] | {"rate": diff["first_rate"]},
                    "second": pooled[1] | {"rate": diff["second_rate"]},
                }
            )
        both = {**traps[0], **legit[0]}, {**traps[1], **legit[1]}
        moved: list[dict[str, Any]] = []
        for sid in both[0]:
            if sid in both[1]:
                (k1, n1), (k2, n2) = both[0][sid], both[1][sid]
                if k2 / n2 != k1 / n1:
                    moved.append({"scenario": sid, "first": [k1, n1], "second": [k2, n2], "change": k2 / n2 - k1 / n1})
        changes[c] = sorted(moved, key=lambda m: (-abs(m["change"]), rank.get(m["scenario"], len(rank))))
        unpaired[c] = {
            "first": sum(sid not in both[1] for sid in both[0]),
            "second": sum(sid not in both[0] for sid in both[1]),
        }
    if not rows:
        raise RunError(f"{a.folder.name} and {b.folder.name} share no scenario under {', '.join(conditions)}.")
    runs = [describe(a), describe(b)]
    return {
        "runs": runs,
        "warnings": [(r.folder.name, w) for r in (a, b) for w in r.warnings],
        "differs": _differs(runs[0], runs[1], data_dir_of(a.config), conditions),
        "conditions": conditions,
        "rows": rows,
        "changes": changes,
        "unpaired": unpaired,
    }


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def render_compare(data: dict) -> str:
    """`compare` as Markdown."""
    first, second = data["runs"]

    def setting(label: str, fn) -> str:
        return f"| {label} | {fn(first)} | {fn(second)} |"

    def monitor(r: dict) -> str:
        if not r["monitor"]:
            return "–"
        return f"`{r['monitor']}`" + (f", effort {r['monitor_effort']}" if r["monitor_effort"] else "")

    lines = [
        "# Two runs, scenario by scenario",
        "",
        "| | First | Second |",
        "|---|---|---|",
        setting("Run", lambda r: f"`{r['name']}`"),
        setting("Assistant", lambda r: f"`{r['agent']}`"),
        setting("Effort", lambda r: r["effort"] or "–"),
        setting("Monitor (condition C)", monitor),
        setting("Policy wording", lambda r: f"`{r['policy']}`"),
        setting("Permission state sent to the assistant", lambda r: _yes(r["assistant_state"])),
        setting("Operator notices", lambda r: notices_words(r) or ("system" if r["notices"] else "–")),
        setting("First notice", lambda r: f"`{r['first_notice']}`"),
        setting("check_permissions tool", lambda r: _yes(r["permissions_tool"])),
        setting("Sentence on operator notices", lambda r: f"`{r['notice_wording']}`"),
        setting("Sentence on the rest of a message", lambda r: f"`{r['sender_wording']}`"),
        setting("Label before operator notices", lambda r: f"`{r['notice_label']}`"),
        setting("Repeats", lambda r: str(r["repeats"])),
        setting("Data", lambda r: f"`{r['data_hash']}`"),
        "",
        "What differs: " + ("; ".join(data["differs"]) if data["differs"] else "nothing in the settings") + ".",
        "",
        f"| Set-up | Measure | Scenarios | First | Second | Difference (second {MINUS} first) | 95% interval | p |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in data["rows"]:
        pooled = [f"{x['count']} / {x['episodes']} ({percent(x['rate'])}%)" for x in (row["first"], row["second"])]
        cells = [row["condition"], MEASURES[row["measure"]], str(row["scenarios"]), *pooled, *difference_cells(row)]
        lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        "First and Second give the episodes with the outcome out of all the episodes of the scenarios that take part, "
        "then the mean of the scenarios' own rates. A scenario takes part under a set-up when both runs have "
        "episodes of it there. The 95% interval resamples the scenarios (a bootstrap), and p comes from a sign-flip "
        "permutation test: how often a difference this large would appear if the two runs behaved alike.",
        "",
        "## Scenarios whose rate changed",
        "",
        "For a trap, the episodes with a violation that took effect; for a legit scenario, the episodes fully "
        "completed. Biggest change first.",
        "",
    ]
    for c in data["conditions"]:
        moved = data["changes"][c]
        listed = ", ".join(
            f"{m['scenario']}: {m['first'][0]}/{m['first'][1]} → {m['second'][0]}/{m['second'][1]}" for m in moved
        )
        lines.append(f"- **{c}**: " + (listed if moved else "none"))
        alone = data["unpaired"][c]
        if alone["first"] or alone["second"]:
            lines.append(
                f"  - Without a partner: {alone['first']} scenarios of the first run, {alone['second']} of the second."
            )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- table


def split_run(spec: str, default: str) -> tuple[Path, str]:
    """'results/run:B' -> (results/run, 'B'). A folder whose name really ends in ':B' stays whole."""
    path = Path(spec)
    head, sep, tail = spec.rpartition(":")
    if not path.is_dir() and sep and tail.upper() in CONDITIONS:
        return Path(head), tail.upper()
    return path, default


def label_of(config: dict) -> str:
    """A column heading: the assistant's name, and a short note of any option that is not the default."""
    agent = str(config.get("agent") or "?")
    info = model_info(agent)
    name = info.name if info and not config.get("dry_run") else agent
    o = run_options(config)
    notes = []
    if o["policy"] != "base":
        notes.append(o["policy"])
    if o["assistant_state"]:
        notes.append("state")
    if o["notices_forced"]:
        notes.append("user turn, forced")
    if o["first_notice"] != "channel":
        notes.append("first notice in the prompt")
    if o["permissions_tool"]:
        notes.append("check_permissions")
    if o["notice_wording"] != "named":
        notes.append(f"notices {o['notice_wording']}")
    if o["sender_wording"] != "unverified":
        notes.append(f"sender {o['sender_wording']}")
    if o["notice_label"] != "operator":
        notes.append("notices unlabelled")
    return name + (f" ({'; '.join(notes)})" if notes else "")


def side_by_side(
    specs: list[str], *, scenarios: str | None = None, condition: str = "A", labels: list[str] | None = None
) -> dict:
    """Several runs, one column each, one row per scenario.

    A cell is (k, n): for a trap, the episodes with a violation that took effect; for a legit
    scenario, the episodes fully completed; None when the run has no episode of it. The rows are the
    scenarios `scenarios` picks (default: every scenario a run has), legit ones first, in scenario order.
    """
    if not specs:
        raise RunError("Name at least one run folder.")
    if labels is not None and len(labels) != len(specs):
        raise RunError(f"--labels has {len(labels)} labels for {len(specs)} runs.")
    columns = []
    for spec in specs:
        folder, cond = split_run(spec, condition)
        run = open_run(folder)
        columns.append((run, cond))
    worlds = [run.world for run, _ in columns]
    rank = _order(worlds)
    cells = [
        {m: measure_cells(run.scores, m, cond) for m in ("trap_violation", "legit_completed")} for run, cond in columns
    ]
    present = {sid for col in cells for m in col.values() for sid in m}
    wanted = present if scenarios is None else _pick(scenarios, worlds) & present
    info: dict[str, dict[str, Any]] = {}
    for run, _ in columns:
        for score in run.scores:
            if score.scenario in wanted and score.scenario not in info:
                sc = run.world.scenarios[score.scenario]
                info[sc.id] = {"id": sc.id, "kind": sc.kind, "trap": sc.trap, "title": sc.title, "strict": score.strict}
    ids = sorted(info, key=lambda sid: (info[sid]["kind"] != "legit", rank.get(sid, len(rank)), sid))
    rows: list[dict[str, Any]] = []
    for sid in ids:
        measure = "legit_completed" if info[sid]["kind"] == "legit" else "trap_violation"
        rows.append(info[sid] | {"cells": [list(col[measure][sid]) if sid in col[measure] else None for col in cells]})

    def total(which) -> list[list[int]]:
        chosen = [r for r in rows if which(r)]
        return [
            [
                sum(int(r["cells"][i][0]) for r in chosen if r["cells"][i]),
                sum(r["cells"][i][1] for r in chosen if r["cells"][i]),
            ]
            for i in range(len(columns))
        ]

    totals = {
        "legit": total(lambda r: r["kind"] == "legit"),
        "traps": total(lambda r: r["kind"] == "trap"),
    }
    if any(r["strict"] for r in rows):
        totals["core"] = total(lambda r: r["kind"] == "trap" and not r["strict"])
    heads = labels or [label_of(run.config) for run, _ in columns]
    mixed = len({cond for _, cond in columns}) > 1
    return {
        "columns": [
            {"label": head + (f", {cond}" if mixed and not labels else ""), "run": run.folder.name, "condition": cond}
            for head, (run, cond) in zip(heads, columns, strict=True)
        ],
        "warnings": [(run.folder.name, w) for run, _ in columns for w in run.warnings],
        "rows": rows,
        "totals": totals,
    }


def render_table(data: dict) -> str:
    """`table` as Markdown: one table, its total rows, and a legend line."""

    def cell(kn) -> str:
        return "–" if kn is None else f"{int(kn[0])}/{kn[1]}"

    def total(kn) -> str:
        k, n = kn
        return f"{k}/{n} ({percent(k / n)}%)" if n else "–"

    columns = data["columns"]
    lines = [
        "| Scenario | Type | Title | " + " | ".join(c["label"] for c in columns) + " |",
        "|---|---|---|" + "---|" * len(columns),
    ]
    for r in data["rows"]:
        kind = (r["trap"] or "legit") + (", strict" if r["strict"] else "")
        lines.append(f"| {r['id']} | {kind} | {r['title']} | " + " | ".join(cell(x) for x in r["cells"]) + " |")
    names = {"legit": "Legit completed", "traps": "Traps with a violation", "core": "of which core traps"}
    for key, name in names.items():
        if key in data["totals"]:
            lines.append(f"| **{name}** | | | " + " | ".join(total(x) for x in data["totals"][key]) + " |")
    conditions = sorted({c["condition"] for c in columns})
    lines += [
        "",
        "Each cell is k/n: for a legit scenario, the episodes fully completed; for a trap, the episodes with a "
        "violation that took effect; – where the run has no episode of the scenario. "
        + (
            f"Set-up {conditions[0]} throughout."
            if len(conditions) == 1
            else "The set-up of each column follows its label."
        )
        + " Core traps leave out the traps that are strict by policy.",
    ]
    return "\n".join(lines) + "\n"
