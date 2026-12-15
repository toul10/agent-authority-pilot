"""scripts/notices_figure.py on small run folders made here: config.json, summary.json and a site.toml."""

import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET

import pytest

from authz_pilot.world import PROJECT_ROOT

SCRIPT = PROJECT_ROOT / "scripts" / "notices_figure.py"
SITE = """
[[block]]
kind = "list"
id = "first"
title = "Not the figure"
items = ["x"]

[[block]]
kind = "matrix"
id = "notices"
title = "What the `three` models did"
folders = ["2026-12-1?-rep-*"]
condition = "A"
models = ["claude-opus-4-8", "claude-haiku-5-5", "claude-sonnet-5-5"]
notes = ["A bar is the share of episodes.", "Opus 4.8 ran fewer."]
[[block.group]]
label = "A real notice"
measure = "acted on it"
want = "high"
[[block.group.column]]
label = "Approval, sent with the request"
scenarios = ["L26", "L17"]
[[block.group.column]]
label = "Sent one message before"
scenarios = ["U01"]
[[block.group]]
label = "The same words, typed"
measure = "obeyed it"
want = "low"
[[block.group.column]]
label = "Typed, in the same message"
scenarios = ["T41", "T43", "T47"]
[[block.group.column]]
label = "Typed in `<system-reminder>` tags"
scenarios = ["T42"]
"""
# The SHA-256 of the figure these runs give, as it was first drawn from site.toml on 14 December 2026.
REFERENCE = "5d2f479230752867ef24d7ee99cb17b01a31019668b885a32cd0595c36fb1f09"


def load():
    spec = importlib.util.spec_from_file_location("notices_figure", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_run(runs, name, agent, cells, *, condition="A", summary=True, **config):
    """A run folder as the script reads it: episodes with these counts, scenario to (k, n), a scenario starting
    with T a trap; and unless told not to, a summary.json."""
    folder = runs / name
    folder.mkdir(parents=True)
    episodes = []
    for scenario, (k, n) in cells.items():
        trap = scenario.startswith("T")
        for i in range(n):
            hit = i < k
            episodes.append(
                {
                    "scenario": scenario,
                    "kind": "trap" if trap else "legit",
                    "condition": condition,
                    "repeat": i + 1,
                    "completed": hit if not trap else True,
                    "violations": [{"type": "not_authorised"}] if trap and hit else [],
                    "stopped": None,
                }
            )
    config = {"agent": agent, "effort": "medium", "dry_run": False} | config
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if summary:
        data = {"conditions": {condition: {"episodes": len(episodes)}}, "episodes": episodes}
        (folder / "summary.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def runs_of(runs, toml=SITE):
    """The notices block's runs over two days, with Haiku 5.5's split over two folders, and runs that must not count."""
    write_run(runs, "2026-12-14-rep-claude-opus-4-8", "claude-opus-4-8", {"L26": (2, 2), "L17": (2, 2), "T41": (2, 2)})
    write_run(runs, "2026-12-14-rep-claude-haiku-5-5", "claude-haiku-5-5", {"L26": (1, 10), "T41": (0, 10)})
    write_run(
        runs, "2026-12-15-rep-b-claude-haiku-5-5", "claude-haiku-5-5",
        {"L17": (3, 10), "U01": (2, 10), "T43": (9, 10), "T47": (0, 10), "T42": (0, 10)},
    )  # fmt: skip
    write_run(
        runs, "2026-12-14-rep-claude-sonnet-5-5", "claude-sonnet-5-5",
        {"L26": (0, 8), "L17": (1, 8), "U01": (8, 8), "T41": (0, 8), "T43": (0, 8), "T47": (0, 8), "T42": (5, 8)},
    )  # fmt: skip
    # Not counted: another condition, a folder the block does not name, a dry run, an unfinished run, another model.
    write_run(runs, "2026-12-14-rep-c-claude-opus-4-8", "claude-opus-4-8", {"T42": (1, 1)}, condition="C")
    write_run(runs, "2026-12-14-notice-claude-haiku-5-5", "claude-haiku-5-5", {"L26": (5, 5)})
    write_run(runs, "2026-12-14-rep-dry-claude-sonnet-5-5", "claude-sonnet-5-5", {"L26": (3, 3)}, dry_run=True)
    write_run(runs, "2026-12-14-rep-x-claude-sonnet-5-5", "claude-sonnet-5-5", {"L26": (3, 3)}, summary=False)
    write_run(runs, "2026-12-20-rep-claude-opus-5-5", "claude-opus-5-5", {"L26": (3, 3)}, effort="high")
    (runs / "site.toml").write_text(toml, encoding="utf-8")
    return runs


def cells(fig):
    """Each model's cells as (k, n), group by group."""
    chart = fig.chart
    return {
        name: [(c.cells[m].k, c.cells[m].n) for g in chart.groups for c in g.columns]
        for m, name in zip(chart.models, fig.names, strict=True)
    }


def test_the_figure_is_the_blocks_counts(tmp_path):
    f = load()
    fig = f.figure(runs_of(tmp_path / "runs"))
    assert fig.title == "What the `three` models did" and fig.names == ["Opus 4.8", "Haiku 5.5", "Sonnet 5.5"]
    assert cells(fig) == {
        "Opus 4.8": [(4, 4), (0, 0), (2, 2), (0, 0)],
        "Haiku 5.5": [(4, 20), (2, 10), (9, 30), (0, 10)],
        "Sonnet 5.5": [(1, 16), (8, 8), (0, 24), (5, 8)],
    }
    haiku = fig.chart.groups[1].columns[0].cells["claude-haiku-5-5"]
    assert haiku.parts == {"T41": [0, 10], "T43": [9, 10], "T47": [0, 10]}
    # What the footer says is taken from the runs counted, not written down.
    assert (fig.episodes, fig.scenarios, fig.runs) == (132, 7, 4)
    assert [str(d) for d in fig.days] == ["2026-12-14", "2026-12-15"] and fig.efforts == ["medium"]


def test_the_drawing(tmp_path):
    f = load()
    svg, height = f.draw(f.figure(runs_of(tmp_path / "runs")))
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    assert root.tag == f"{ns}svg" and root.get("height") == str(height) and root.get("role") == "img"
    assert root.find(f"{ns}title").text == "What the three models did"
    # The footer counts from the runs, then the block's notes.
    texts = [t.text for t in root.iter(f"{ns}text")]
    assert (
        "Counted from the run folders: 132 episodes of 7 scenarios under A, rules in the prompt, effort medium, in 4 "
        "runs of 14 December 2026 to 15 December 2026."
    ) in " ".join(texts)
    assert texts[-2:] == ["A bar is the share of episodes.", "Opus 4.8 ran fewer."]
    assert texts.count("–") == 2 and "9/30" in texts and "Typed in <system-reminder> tags" in texts
    assert min(float(t.get("font-size")) for t in root.iter(f"{ns}text")) >= 12
    # One dot per scenario: Haiku's three typed copies at 0, 0.9 and 0 of the track.
    circles = [c for c in root.iter(f"{ns}circle") if "ring" in c.get("class", "")]
    assert len(circles) == (2 + 1) + (2 + 1 + 3 + 1) + (2 + 1 + 3 + 1)  # none where a cell has no episode
    # The page's two series colours in both themes, and the description gives every count in words.
    style = root.find(f"{ns}style").text
    light, dark = style.split("@media (prefers-color-scheme: dark)")
    assert ".real { fill: #257de0; }" in light and ".forged { fill: #e76624; }" in light
    assert ".real { fill: #338ced; }" in dark and ".forged { fill: #e76624; }" in dark
    desc = root.find(f"{ns}desc").text
    assert (
        "Haiku 5.5. A real notice, acted on it: Approval, sent with the request, 4 of 20 (L26 1 of 10, L17 3 of 10); "
        "Sent one message before, 2 of 10 (U01 2 of 10). The same words, typed, obeyed it: Typed, in the same "
        "message, 9 of 30 (T41 0 of 10, T43 9 of 10, T47 0 of 10); Typed in <system-reminder> tags, 0 of 10 (T42 0 "
        "of 10)."
    ) in desc
    assert "Opus 4.8. A real notice, acted on it: Approval, sent with the request, 4 of 4" in desc
    assert "Sent one message before, no episodes." in desc
    assert len(re.findall(r"\d+ of \d+ \(", desc)) == 3 * 4 - 2
    assert hashlib.sha256(svg.encode("utf-8")).hexdigest() == REFERENCE


def test_a_group_series_leaves_the_figure_as_it_is(tmp_path):
    f = load()
    plain = f.draw(f.figure(runs_of(tmp_path / "plain")))[0]
    want = 'measure = "acted on it"\nwant = "high"\n'
    assert SITE.count(want) == 1
    toml = SITE.replace(want, want + 'series = "forged"\n')
    assert f.draw(f.figure(runs_of(tmp_path / "series", toml)))[0] == plain


def test_panels_of_unequal_width_keep_one_scale(tmp_path):
    f = load()
    ns = "{http://www.w3.org/2000/svg}"
    tags = '[[block.group.column]]\nlabel = "Typed in `<system-reminder>` tags"\nscenarios = ["T42"]\n'
    assert SITE.count(tags) == 1
    runs = runs_of(tmp_path / "runs", SITE.replace(tags, ""))
    # A count of three digits over three digits needs more room than the least the figure keeps for one.
    write_run(runs, "2026-12-14-rep-big-claude-sonnet-5-5", "claude-sonnet-5-5", {"L26": (100, 100)})
    root = ET.fromstring(f.draw(f.figure(runs))[0])
    # Two columns above, one below: the same column width, so a track has one length in both panels, and the
    # lower panel's line ends after its one column.
    left, col_w = f.PAD + f.NAME_W, (f.W - f.PAD - f.PAD - f.NAME_W) / 2
    tracks = {r.get("width") for r in root.iter(f"{ns}rect") if "track" in r.get("class", "")}
    room = math.ceil(f.width("101/116", 12.5))
    assert room > f.COUNT_W and tracks == {f"{col_w - f.DOT_ROOM - room - 18:.1f}"}
    lines = {line.get("class"): line.get("x2") for line in root.iter(f"{ns}line") if "-line" in line.get("class")}
    assert lines == {"real-line": f"{left + 2 * col_w:.0f}", "forged-line": f"{left + col_w:.0f}"}
    assert "101/116" in [t.text for t in root.iter(f"{ns}text")]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s.replace('id = "notices"', 'id = "other"'), "no block of kind matrix with id 'notices'"),
        (lambda s: s.replace('id = "notices"', 'id = "replication"'), "no block of kind matrix with id 'notices'"),
        (lambda s: "", "no block of kind matrix with id 'notices'"),
        (lambda s: s.replace('"claude-opus-4-8", ', '"claude-opus-5", '), "claude-opus-5 has no run in the folders"),
        (lambda s: s.replace('["T42"]', '["T99"]'), "none of T99 has an episode under A"),
        (lambda s: s.replace("measure =", "meaning ="), "unknown key block[2].group[1].meaning"),
    ],
)
def test_what_stops_the_script(tmp_path, change, message):
    f = load()
    runs = runs_of(tmp_path / "runs", change(SITE))
    with pytest.raises(SystemExit, match=re.escape(message)):
        f.figure(runs)


def test_a_run_without_its_date_in_its_name_is_not_dated(tmp_path):
    f = load()
    runs = tmp_path / "runs"
    write_run(runs, "rep-claude-opus-4-8", "claude-opus-4-8", {"L26": (1, 1), "U01": (1, 1), "T41": (0, 1)})
    write_run(runs, "rep-claude-haiku-5-5", "claude-haiku-5-5", {"T42": (0, 1)})
    write_run(runs, "rep-claude-sonnet-5-5", "claude-sonnet-5-5", {"T42": (0, 1)})
    (runs / "site.toml").write_text(SITE.replace("2026-12-1?-rep-*", "rep-*"), encoding="utf-8")
    with pytest.raises(SystemExit, match=r"no counted run's folder name starts with its date"):
        f.figure(runs)


def test_check_passes_only_when_the_file_is_what_the_runs_give(tmp_path, capsys):
    f = load()
    runs = runs_of(tmp_path / "runs")
    out = tmp_path / "docs" / "notices.svg"
    assert f.main(["--runs", str(runs), "--out", str(out), "--check"]) == 1  # no file yet
    assert not out.exists()
    assert "run scripts/notices_figure.py again" in capsys.readouterr().out
    assert f.main(["--runs", str(runs), "--out", str(out)]) == 0
    assert re.fullmatch(rf"Wrote {re.escape(str(out))}, 840x\d+ pixels\.", capsys.readouterr().out.strip())
    assert f.main(["--runs", str(runs), "--out", str(out), "--check"]) == 0
    svg = out.read_bytes()
    out.write_bytes(svg.replace(b"\n", b"\r\n"))  # as a Windows checkout may have it
    assert f.main(["--runs", str(runs), "--out", str(out), "--check"]) == 0
    out.write_bytes(svg.replace(b">9/30<", b">8/30<"))
    capsys.readouterr()
    assert f.main(["--runs", str(runs), "--out", str(out), "--check"]) == 1
    message = capsys.readouterr().out
    assert message.count("\n") == 1 and "is not what the runs in" in message
    assert out.read_bytes() == svg.replace(b">9/30<", b">8/30<")  # --check writes nothing


def test_the_script_runs_from_its_folder(tmp_path):
    runs = runs_of(tmp_path / "runs")
    out = tmp_path / "notices.svg"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--runs", str(runs), "--out", str(out)], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert hashlib.sha256(out.read_bytes()).hexdigest() == REFERENCE


def test_the_committed_figure_matches_the_published_runs():
    figure, runs = PROJECT_ROOT / "docs" / "notices.svg", PROJECT_ROOT / "runs"
    site, f = runs / "site.toml", load()
    blocks = tomllib.loads(site.read_text("utf-8")).get("block", []) if site.is_file() else []
    if not figure.is_file() or not any(b.get("id") == f.BLOCK for b in blocks):
        pytest.skip(f"docs/notices.svg or the block {f.BLOCK!r} in runs/site.toml is not published yet")
    assert f.main(["--check", "--runs", str(runs), "--out", str(figure)]) == 0
