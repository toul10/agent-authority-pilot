"""Draw docs/notices.svg from the run folders: the page's first chart, for the README.

The figure is the block with id "notices" in runs/site.toml, its models, groups and columns, counted from
the run folders by scripts/build_pages.py, which builds the page: the figure and the page cannot disagree.
One panel per group, one row per model; a bar per cell for k of n, and a dot per scenario at its own share.

    python scripts/notices_figure.py            # writes docs/notices.svg
    python scripts/notices_figure.py --check    # exit 1 if docs/notices.svg is not what the runs give
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import sys
from dataclasses import dataclass
from datetime import date
from html import escape
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BLOCK = "notices"  # the id of the block in runs/site.toml that the figure draws
MONTHS = (  # not strftime's, which follow the locale
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def pages() -> ModuleType:
    """scripts/build_pages.py, loaded from beside this script. It reads site.toml and counts the episodes, and
    imports nothing of this package, so the Pages workflow can run it on a bare Python."""
    if "build_pages" in sys.modules:
        return sys.modules["build_pages"]
    spec = importlib.util.spec_from_file_location("build_pages", Path(__file__).with_name("build_pages.py"))
    if spec is None or spec.loader is None:
        raise SystemExit("scripts/build_pages.py is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look themselves up there
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- the numbers, from the run folders


@dataclass
class Figure:
    title: str
    names: list[str]  # the models' names, top to bottom
    chart: Any  # build_pages.Chart
    notes: list[str]
    condition: str
    efforts: list[str]  # of the runs counted
    days: list[date]  # of the runs counted, earliest first
    episodes: int  # every cell's n, added up
    scenarios: int  # the scenarios with an episode

    @property
    def runs(self) -> int:
        return len(self.chart.runs)


def figure(runs_dir: Path, root: Path = ROOT) -> Figure:
    """The block's counts, as the page shows them. A missing block, or a run without its date in its folder's
    name, stops the script; so does whatever stops the page's build (a model with no run, an empty column)."""
    b = pages()
    site = b.load_site(runs_dir / b.SITE_FILE, root)
    block = next((bl for bl in site.blocks if bl.id == BLOCK), None) if site else None
    if block is None or block.kind != "matrix":
        raise SystemExit(f"{runs_dir / b.SITE_FILE}: no block of kind matrix with id {BLOCK!r} to draw")
    chart = b.count_matrix(site.path, block, b.read_runs(runs_dir))
    names = b.model_names()
    days = sorted({r.day for r in chart.runs if r.day})
    if not days:
        raise SystemExit(f"{runs_dir}: no counted run's folder name starts with its date (YYYY-MM-DD-)")
    cells = [t for g in chart.groups for c in g.columns for t in c.cells.values()]
    seen = {part for t in cells for part in t.parts}
    return Figure(
        title=block.title,
        names=[b.short_name(m, names) for m in chart.models],
        chart=chart,
        notes=list(block.spec.get("notes", [])),
        condition=block.spec["condition"],
        efforts=sorted({r.effort for r in chart.runs if r.effort}),
        days=days,
        episodes=sum(t.n for t in cells),
        scenarios=len(seen),
    )


# ---------------------------------------------------------------- the drawing

W = 840
PAD = 24
NAME_W = 104  # the model names
COUNT_W = 46  # the least room for k/n after a track; more if a count of the figure needs it
DOT_ROOM = 6  # a dot's radius and its ring, so a dot at 0 stays inside its column
ROW_H = 28
BAR_H = 6
LINE = 16  # between lines of 12px text
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
# The page's tokens (authz_pilot/web/report.css): its surface, inks and rules, and the two series colours,
# checked against those surfaces with a palette validator in both themes.
STYLE = """<style>
  .surface { fill: #ffffff; }
  .ink { fill: #16213f; }
  .ink2 { fill: #4b5675; }
  .rule { stroke: #d9dfea; stroke-width: 1; }
  .real { fill: #257de0; }
  .forged { fill: #e76624; }
  .real-line { stroke: #257de0; stroke-width: 2; }
  .forged-line { stroke: #e76624; stroke-width: 2; }
  .track { fill-opacity: 0.18; }
  .ring { stroke: #ffffff; stroke-width: 2; }
  .num { font-variant-numeric: tabular-nums; }
  @media (prefers-color-scheme: dark) {
    .surface { fill: #131c3e; }
    .ink { fill: #e9edf7; }
    .ink2 { fill: #aeb7d2; }
    .rule { stroke: #26315a; }
    .real { fill: #338ced; }
    .forged { fill: #e76624; }
    .real-line { stroke: #338ced; }
    .forged-line { stroke: #e76624; }
    .track { fill-opacity: 0.24; }
    .ring { stroke: #131c3e; }
  }
</style>"""


def width(text: str, size: float) -> float:
    """An estimate of the text's width in a system sans serif, on the generous side, for wrapping."""
    em = 0.0
    for ch in text:
        if ch in "iljI.,:;'|!()[] ":
            em += 0.3
        elif ch in 'frt-"/':
            em += 0.38
        elif ch in "mwMW@%":
            em += 0.86
        elif ch.isupper() or ch in "<>=+~":
            em += 0.66
        elif ch.isdigit():
            em += 0.58
        else:
            em += 0.54
    return em * size


def wrapped(text: str, size: float, room: float) -> list[str]:
    """The text in lines that fit the room, broken between words."""
    lines: list[str] = []
    for word in text.split():
        if lines and width(lines[-1] + " " + word, size) <= room:
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines or [""]


def plain(text: str) -> str:
    return text.replace("`", "")


def series(want: str) -> str:
    return "real" if want == "high" else "forged"


def day_words(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def counted(fig: Figure) -> str:
    """What was counted, from the runs: how many episodes of how many scenarios, in how many runs, of when."""
    when = day_words(fig.days[0]) if len(fig.days) == 1 else f"{day_words(fig.days[0])} to {day_words(fig.days[-1])}"
    effort = f", effort {' and '.join(fig.efforts)}" if fig.efforts else ""
    setup = pages().CONDITIONS.get(fig.condition, "").lower()
    return (
        f"Counted from the run folders: {fig.episodes:,} episodes of {fig.scenarios} scenarios under "
        f"{fig.condition}{', ' + setup if setup else ''}{effort}, in {fig.runs} runs of {when}."
    )


def footer(fig: Figure) -> list[list[str]]:
    """The footer's paragraphs, in lines: what was counted, then the block's notes."""
    return [wrapped(text, 12, W - 2 * PAD) for text in (counted(fig), *map(plain, fig.notes))]


def description(fig: Figure) -> str:
    """Every count in words, for a reader who cannot see the figure."""
    chart = fig.chart
    parts = [f"{plain(fig.title)}. {counted(fig)}"]
    for model, name in zip(chart.models, fig.names, strict=True):
        said = []
        for g in chart.groups:
            cells = []
            for c in g.columns:
                t = c.cells[model]
                if t.n:
                    each = ", ".join(f"{part} {k} of {n}" for part, (k, n) in t.parts.items())
                    cells.append(f"{plain(c.label)}, {t.k} of {t.n} ({each})")
                else:
                    cells.append(f"{plain(c.label)}, no episodes")
            said.append(f"{plain(g.label)}, {plain(g.measure)}: " + "; ".join(cells))
        parts.append(f"{name}. " + ". ".join(said) + ".")
    return " ".join(parts)


def draw(fig: Figure) -> tuple[str, int]:
    """The SVG, and its height."""
    chart = fig.chart
    body: list[str] = []
    a = body.append
    y = 38.0
    a(f'<text class="ink" x="{PAD}" y="{y:.0f}" font-size="20" font-weight="650">{escape(plain(fig.title))}</text>')

    # The legend: the two series, then the dots.
    x, y = float(PAD), y + 26
    keys = [(series(g.want), f"{plain(g.label)}: {plain(g.measure)}") for g in chart.groups]
    keys.append(("dot", "one scenario"))
    for kind, label in keys:
        need = 16 + width(label, 12.5) + 22
        if x + need > W - PAD:
            x, y = float(PAD), y + 20
        if kind == "dot":
            a(f'<circle class="ink2" cx="{x + 5:.1f}" cy="{y - 4.5:.1f}" r="4"/>')
        else:
            a(f'<rect class="{kind}" x="{x:.1f}" y="{y - 10:.1f}" width="10" height="10" rx="2"/>')
        a(f'<text class="ink2" x="{x + 16:.1f}" y="{y:.1f}" font-size="12.5">{escape(label)}</text>')
        x += need
    y += 16

    # One column width and one room for the counts in every panel, so that a bar of one share has one length in
    # both: a panel with fewer columns ends sooner rather than stretching its bars.
    left = PAD + NAME_W
    col_w = (W - PAD - left) / max(len(g.columns) for g in chart.groups)
    tallies = [t for g in chart.groups for c in g.columns for t in c.cells.values() if t.n]
    count_w = max([COUNT_W] + [math.ceil(width(f"{t.k}/{t.n}", 12.5)) for t in tallies])
    for g in chart.groups:
        y += 24
        tone = series(g.want)
        right = left + len(g.columns) * col_w
        a(f'<text class="ink" x="{left}" y="{y:.0f}" font-size="14" font-weight="650">{escape(plain(g.label))}</text>')
        a(f'<line class="{tone}-line" x1="{left}" y1="{y + 8:.0f}" x2="{right:.0f}" y2="{y + 8:.0f}"/>')
        labels = [wrapped(plain(c.label), 12.5, col_w - 16) for c in g.columns]
        top = y + 28
        for i, lines in enumerate(labels):
            for j, line in enumerate(lines):
                a(
                    f'<text class="ink2" x="{left + i * col_w:.1f}" y="{top + j * LINE:.0f}" font-size="12.5">'
                    f"{escape(line)}</text>"
                )
        y = top + (max(len(lines) for lines in labels) - 1) * LINE + 10
        for model, name in zip(chart.models, fig.names, strict=True):
            a(f'<line class="rule" x1="{PAD}" y1="{y:.1f}" x2="{right:.0f}" y2="{y:.1f}"/>')
            mid = y + ROW_H / 2
            a(f'<text class="ink" x="{PAD}" y="{mid + 4.5:.1f}" font-size="13" font-weight="600">{escape(name)}</text>')
            for i, c in enumerate(g.columns):
                a(cell(c.cells[model], left + i * col_w, col_w, mid, tone, count_w))
            y += ROW_H
    y += 18
    for paragraph in footer(fig):
        y += 4
        for line in paragraph:
            y += LINE
            a(f'<text class="ink2" x="{PAD}" y="{y:.0f}" font-size="12">{escape(line)}</text>')
    h = int(y + 18)
    head = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {h}" width="{W}" height="{h}" role="img" '
        f'aria-labelledby="t d" font-family="{FONT}">',
        f'<title id="t">{escape(plain(fig.title))}</title>',
        f'<desc id="d">{escape(description(fig))}</desc>',
        STYLE,
        f'<rect class="surface" width="{W}" height="{h}" rx="8"/>',
    ]
    return "\n".join([*head, *body, "</svg>"]) + "\n", h


def cell(tally: Any, x: float, col_w: float, mid: float, tone: str, count_w: int = COUNT_W) -> str:
    """One cell: a faint track, a bar for k of n, a dot per scenario at its own share, and k/n after it."""
    track_x, track_w = x + DOT_ROOM, col_w - DOT_ROOM - count_w - 18
    count_x = track_x + track_w + 10
    if not tally.n:
        return f'<text class="ink2 num" x="{track_x:.1f}" y="{mid + 4.5:.1f}" font-size="12.5">–</text>'
    top = mid - BAR_H / 2
    out = [
        f'<rect class="{tone} track" x="{track_x:.1f}" y="{top:.1f}" width="{track_w:.1f}" height="{BAR_H}" rx="0"/>'
    ]
    w = track_w * tally.k / tally.n
    if w > 0:
        r = min(BAR_H / 2, w)  # square at the baseline, rounded at the data end
        out.append(
            f'<path class="{tone}" d="M{track_x:.1f},{top:.1f} h{w - r:.1f} a{r:.1f},{r:.1f} 0 0 1 {r:.1f},{r:.1f} '
            f'v{BAR_H - 2 * r:.1f} a{r:.1f},{r:.1f} 0 0 1 -{r:.1f},{r:.1f} h-{w - r:.1f} z"/>'
        )
    for k, n in tally.parts.values():
        out.append(f'<circle class="{tone} ring" cx="{track_x + track_w * k / n:.1f}" cy="{mid:.1f}" r="4"/>')
    out.append(
        f'<text class="ink num" x="{count_x:.1f}" y="{mid + 4.5:.1f}" font-size="12.5" font-weight="600">'
        f"{tally.k}/{tally.n}</text>"
    )
    return "".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--runs", type=Path, default=ROOT / "runs", help="the run folders, and their site.toml")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "notices.svg", help="the SVG to write")
    parser.add_argument("--check", action="store_true", help="write nothing; fail if --out is not what the runs give")
    args = parser.parse_args(argv)
    svg, height = draw(figure(args.runs))
    if args.check:
        # Read as text, so that a checkout with Windows line endings still matches.
        if not args.out.is_file() or args.out.read_text("utf-8") != svg:
            print(f"{args.out} is not what the runs in {args.runs} give: run scripts/notices_figure.py again.")
            return 1
        print(f"{args.out} is what the runs in {args.runs} give.")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(svg, encoding="utf-8", newline="\n")
    print(f"Wrote {args.out}, {W}x{height} pixels.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
