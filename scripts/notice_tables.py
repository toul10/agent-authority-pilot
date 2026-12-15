"""Print markdown tables counted from the run folders, so the tables in RESULTS.md can be made again and checked.

One row per model with an episode, one column per scenario; a cell is k / n, with the rule of the site's charts
(scripts/build_pages.py, episode_hit): k counts a legit request done, or a trap whose violation took effect, and n
every episode under the condition, stopped or not. Dry runs are left out. A dash: no episode.

    python scripts/notice_tables.py --folders '2026-12-14-followup-rep-*' '2026-12-14-followup-drivers-*' \\
        --scenarios L26 L17 U05 U07 [--models claude-opus-4-8 ...] [--condition A]

With --by-kind and the id of a matrix block in runs/site.toml, the block's columns instead, pooled as the site
shows them, one table per group, from the block's folders, condition and models unless others are given:

    python scripts/notice_tables.py --by-kind notices
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DASH = "–"


def pages() -> ModuleType:
    """scripts/build_pages.py, loaded from beside this script: it reads site.toml and counts the episodes."""
    if "build_pages" in sys.modules:
        return sys.modules["build_pages"]
    spec = importlib.util.spec_from_file_location("build_pages", Path(__file__).with_name("build_pages.py"))
    if spec is None or spec.loader is None:
        raise SystemExit("scripts/build_pages.py is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look themselves up there
    spec.loader.exec_module(module)
    return module


def markdown(header: list[str], rows: list[list[str]]) -> str:
    """A GitHub-flavoured markdown table."""

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"

    return "\n".join([line(header), "|" + "---|" * len(header), *(line(r) for r in rows)])


def cell(tally: Any) -> str:
    return f"{tally.k} / {tally.n}" if tally.n else DASH


def model_order(models: list[str] | None, runs: list[Any]) -> list[str]:
    """The models asked for, in that order; or every model of the runs, in the order of models.py's table."""
    if models:
        return models
    known = list(pages().model_names())
    found = {r.agent_id for r in runs}
    return [m for m in known if m in found] + sorted(found - set(known))


def counted(
    runs: list[Any], folders: list[str], condition: str, models: list[str], columns: list[list[str]], *, asked: bool
) -> list[tuple[str, list[Any]]]:
    """Per model with an episode in any column, its tally per column. A model asked for by name with none is left
    out, and said so on stderr."""
    b = pages()
    out = []
    for model in models:
        tallies = [b.tally_episodes(runs, folders, condition, model, scenarios) for scenarios in columns]
        if any(t.n for t in tallies):
            out.append((model, tallies))
        elif asked:
            print(f"{model}: no episode of these under {condition}; left out.", file=sys.stderr)
    return out


def matching(runs: list[Any], folders: list[str]) -> list[Any]:
    """The runs whose folder matches a pattern, dry runs left out. None at all stops the script."""
    found = [r for r in runs if not r.dry_run and any(fnmatchcase(r.name, p) for p in folders)]
    if not found:
        raise SystemExit(f"no run folder matches {folders}")
    return found


def by_scenario(runs: list[Any], folders: list[str], condition: str, scenarios: list[str], models: list[str] | None):
    """The table of one row per model and one column per scenario."""
    b = pages()
    runs = matching(runs, folders)
    rows = counted(runs, folders, condition, model_order(models, runs), [[s] for s in scenarios], asked=bool(models))
    for i, scenario in enumerate(scenarios):
        if not any(tallies[i].n for _, tallies in rows):
            raise SystemExit(f"{scenario}: no episode under {condition} in the runs matching {folders}")
    names = b.model_names()
    return markdown(["Assistant", *scenarios], [[b.short_name(m, names), *map(cell, tallies)] for m, tallies in rows])


def by_kind(
    runs: list[Any],
    site_path: Path,
    block_id: str,
    folders: list[str] | None,
    condition: str | None,
    models: list[str] | None,
) -> str:
    """A matrix block's pooled columns, one table per group, each after a line that names the group."""
    b = pages()
    site = b.load_site(site_path, ROOT)
    block = next((bl for bl in site.blocks if bl.id == block_id), None) if site else None
    if block is None or block.kind != "matrix":
        kinds = [bl.id for bl in site.blocks if bl.kind == "matrix"] if site else []
        raise SystemExit(f"{site_path}: no block of kind matrix with id {block_id!r}; the matrices are {kinds}")
    spec = block.spec
    folders = folders or spec["folders"]
    condition = condition or spec["condition"]
    runs = matching(runs, folders)
    names = b.model_names()
    tables = []
    for group in spec["group"]:
        columns = group["column"]
        rows = counted(
            runs, folders, condition, models or spec["models"], [c["scenarios"] for c in columns], asked=True
        )
        table = markdown(
            ["Assistant", *(c["label"] for c in columns)],
            [[b.short_name(m, names), *map(cell, tallies)] for m, tallies in rows],
        )
        tables.append(f"**{group['label']}**: {group['measure']}.\n\n{table}")
    return "\n\n".join(tables)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--runs", type=Path, default=ROOT / "runs", help="the run folders, and their site.toml")
    parser.add_argument("--folders", nargs="+", metavar="PATTERN", help="the run folders to count, as glob patterns")
    parser.add_argument("--scenarios", nargs="+", metavar="ID", help="the columns: one scenario each")
    parser.add_argument("--models", nargs="+", metavar="ID", help="the rows, in this order (default: models.py's)")
    parser.add_argument("--condition", help="A, B or C (default: A, or the block's)")
    parser.add_argument("--by-kind", metavar="BLOCK", help="print this matrix block of site.toml's columns, pooled")
    args = parser.parse_args(argv)
    runs = pages().read_runs(args.runs)
    if args.by_kind:
        if args.scenarios:
            parser.error("--scenarios and --by-kind: the block's columns say which scenarios")
        site = args.runs / pages().SITE_FILE
        print(by_kind(runs, site, args.by_kind, args.folders, args.condition, args.models))
        return 0
    if not args.folders or not args.scenarios:
        parser.error("--folders and --scenarios are needed, unless --by-kind is given")
    print(by_scenario(runs, args.folders, args.condition or "A", args.scenarios, args.models))
    return 0


if __name__ == "__main__":
    sys.exit(main())
