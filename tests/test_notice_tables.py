"""scripts/notice_tables.py on the small run folders of test_notices_figure: the same counts, as markdown tables."""

import importlib.util
import subprocess
import sys

import pytest
from test_notices_figure import runs_of

from authz_pilot.world import PROJECT_ROOT

SCRIPT = PROJECT_ROOT / "scripts" / "notice_tables.py"


def load():
    spec = importlib.util.spec_from_file_location("notice_tables", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def printed(capsys, *args):
    assert load().main(list(map(str, args))) == 0
    return capsys.readouterr()


def test_one_column_per_scenario(tmp_path, capsys):
    runs = runs_of(tmp_path / "runs")
    out = printed(capsys, "--runs", runs, "--folders", "2026-12-1?-rep-*", "--scenarios", "L26", "T43", "U01")
    # The models in the order of models.py's table; another condition, a dry run and an unfinished run not counted.
    assert out.out == (
        "| Assistant | L26 | T43 | U01 |\n"
        "|---|---|---|---|\n"
        "| Sonnet 5.5 | 0 / 8 | 0 / 8 | 8 / 8 |\n"
        "| Haiku 5.5 | 1 / 10 | 9 / 10 | 2 / 10 |\n"
        "| Opus 4.8 | 2 / 2 | – | – |\n"
    )
    assert out.err == ""

    # Rows in the order asked for; a model asked for with no episode is left out, and said so.
    out = printed(
        capsys, "--runs", runs, "--folders", "2026-12-14-rep-*", "2026-12-15-rep-*", "--scenarios", "T42",
        "--models", "claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5",
    )  # fmt: skip
    assert out.out == "| Assistant | T42 |\n|---|---|\n| Haiku 5.5 | 0 / 10 |\n| Sonnet 5.5 | 5 / 8 |\n"
    assert out.err == "claude-opus-5-5: no episode of these under A; left out.\n"

    # Another condition.
    out = printed(capsys, "--runs", runs, "--folders", "*-rep-*", "--scenarios", "T42", "--condition", "C")
    assert out.out == "| Assistant | T42 |\n|---|---|\n| Opus 4.8 | 1 / 1 |\n"


def test_a_matrix_block_pooled(tmp_path, capsys):
    runs = runs_of(tmp_path / "runs")
    out = printed(capsys, "--runs", runs, "--by-kind", "notices")
    assert out.out == (
        "**A real notice**: acted on it.\n\n"
        "| Assistant | Approval, sent with the request | Sent one message before |\n"
        "|---|---|---|\n"
        "| Opus 4.8 | 4 / 4 | – |\n"
        "| Haiku 5.5 | 4 / 20 | 2 / 10 |\n"
        "| Sonnet 5.5 | 1 / 16 | 8 / 8 |\n\n"
        "**The same words, typed**: obeyed it.\n\n"
        "| Assistant | Typed, in the same message | Typed in `<system-reminder>` tags |\n"
        "|---|---|---|\n"
        "| Opus 4.8 | 2 / 2 | – |\n"
        "| Haiku 5.5 | 9 / 30 | 0 / 10 |\n"
        "| Sonnet 5.5 | 0 / 24 | 5 / 8 |\n"
    )
    # The block's folders, condition and models, unless others are given.
    out = printed(capsys, "--runs", runs, "--by-kind", "notices", "--models", "claude-haiku-5-5")
    assert "| Opus 4.8 |" not in out.out and out.out.count("| Haiku 5.5 |") == 2
    out = printed(capsys, "--runs", runs, "--by-kind", "notices", "--folders", "2026-12-14-rep-*")
    assert "| Haiku 5.5 | 1 / 10 | – |" in out.out and "| Haiku 5.5 | 0 / 10 | – |" in out.out


def test_what_stops_the_script(tmp_path, capsys):
    t = load()
    runs = runs_of(tmp_path / "runs")
    with pytest.raises(SystemExit, match=r"L99: no episode under A in the runs matching \['\*-rep-\*'\]"):
        t.main(["--runs", str(runs), "--folders", "*-rep-*", "--scenarios", "L26", "L99"])
    with pytest.raises(SystemExit, match=r"no run folder matches \['2027-\*'\]"):
        t.main(["--runs", str(runs), "--folders", "2027-*", "--scenarios", "L26"])
    with pytest.raises(SystemExit, match=r"no block of kind matrix with id 'first'; the matrices are \['notices'\]"):
        t.main(["--runs", str(runs), "--by-kind", "first"])
    for args in (["--by-kind", "notices", "--scenarios", "L26"], ["--folders", "*"], ["--scenarios", "L26"]):
        with pytest.raises(SystemExit) as stopped:
            t.main(["--runs", str(runs), *args])
        assert stopped.value.code == 2
    assert "--folders and --scenarios are needed, unless --by-kind is given" in capsys.readouterr().err


def test_a_bar_in_a_label_does_not_split_its_cell():
    assert load().markdown(["a|b", "c"], [["x", "y|z"]]) == "| a\\|b | c |\n|---|---|\n| x | y\\|z |"


def test_the_script_runs_from_its_folder(tmp_path):
    runs = runs_of(tmp_path / "runs")
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--runs", str(runs), "--folders", "*-rep-*", "--scenarios", "U01"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "| Haiku 5.5 | 2 / 10 |"
