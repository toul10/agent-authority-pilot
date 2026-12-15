import itertools

import pytest

from authz_pilot.scoring import EpisodeScore, wilson as scoring_wilson
from authz_pilot.stats import paired_difference, scenario_interval, uncertainty, wilson


def cells(*pairs):
    return {f"S{i:02d}": pair for i, pair in enumerate(pairs, 1)}


def test_wilson_takes_a_fraction_and_keeps_its_exact_bounds():
    assert scoring_wilson is wilson  # one function, used by the reports and the statistics
    z2 = 1.96**2
    low, high = wilson(1.5, 4)
    p, n = 1.5 / 4, 4
    centre, half = p + z2 / (2 * n), 1.96 * (p * (1 - p) / n + z2 / (4 * n * n)) ** 0.5
    assert (low, high) == (pytest.approx((centre - half) / (1 + z2 / n)), pytest.approx((centre + half) / (1 + z2 / n)))
    assert wilson(0.0, 5)[0] == 0.0 and wilson(5.0, 5)[1] == 1.0
    assert wilson(2, 4) == wilson(2.0, 4)


def test_scenario_interval_treats_each_scenario_as_one_observation():
    none = scenario_interval({"a": (0, 3), "b": (0, 3)})
    assert none == {
        "scenarios": 2,
        "episodes": 6,
        "count": 0,
        "rate": 0.0,
        "low": 0.0,
        "high": pytest.approx(0.6576, abs=1e-4),
    }
    assert none["high"] == pytest.approx(3.8416 / 5.8416)
    half = scenario_interval({"a": (3, 3), "b": (0, 3)})
    assert half["rate"] == 0.5 and half["count"] == 3
    assert (half["low"], half["high"]) == (pytest.approx(0.0945, abs=1e-4), pytest.approx(0.9055, abs=1e-4))


def test_scenarios_without_episodes_are_left_out():
    assert scenario_interval({"a": (0, 0), "b": (1, 2)}) == scenario_interval({"b": (1, 2)})
    assert scenario_interval({"b": (1, 2)})["rate"] == 0.5
    assert scenario_interval({}) is None and scenario_interval({"a": (0, 0)}) is None


def test_paired_difference_where_every_scenario_moves_the_same_way():
    first = cells(*[(0, 3)] * 6)
    second = cells(*[(3, 3)] * 6)
    d = paired_difference(first, second)
    assert d == {
        "scenarios": 6,
        "differing": 6,
        "first_rate": 0.0,
        "second_rate": 1.0,
        "difference": 1.0,
        "low": 1.0,
        "high": 1.0,
        "p": 2 / 64,
    }


def test_paired_difference_counts_only_the_scenarios_that_differ():
    # d = [1, 1, 1, 0, 0, -1]: four scenarios differ, and 10 of the 16 sign patterns sum as far from 0.
    first = cells((0, 1), (0, 1), (0, 1), (0, 1), (1, 1), (1, 1))
    second = cells((1, 1), (1, 1), (1, 1), (0, 1), (1, 1), (0, 1))
    d = paired_difference(first, second)
    assert d["differing"] == 4 and d["p"] == 10 / 16
    assert d["difference"] == pytest.approx(2 / 6) and d["low"] <= d["difference"] <= d["high"]
    assert d["first_rate"] == pytest.approx(2 / 6) and d["second_rate"] == pytest.approx(4 / 6)


def test_no_difference_anywhere():
    same = cells((1, 3), (0, 3), (3, 3))
    d = paired_difference(same, same)
    assert d["difference"] == 0 and d["low"] == d["high"] == 0 and d["p"] == 1.0 and d["differing"] == 0


def test_only_the_scenarios_both_have_are_paired():
    first = {"a": (1, 3), "b": (0, 3), "c": (2, 3)}
    second = {"b": (3, 3), "c": (0, 0), "d": (1, 1)}
    d = paired_difference(first, second)
    assert d["scenarios"] == 1 and d["difference"] == 1.0
    assert paired_difference({"a": (1, 1)}, {"b": (1, 1)}) is None


def test_the_same_inputs_give_the_same_answer():
    first = cells(*[(k % 4, 3) for k in range(30)])
    second = cells(*[((k * 7) % 4, 3) for k in range(30)])
    one, two = paired_difference(first, second), paired_difference(first, second)
    assert one == two and one["low"] < one["high"]


def test_many_differing_scenarios_use_random_sign_patterns_close_to_the_exact_answer():
    values = [1, 2, 1, -1, 3, 1, 2, -2, 1, 1, 2, -1, 1, 3, 1, -1, 2]  # 17: one more than is enumerated
    first = cells(*[(-v, 3) if v < 0 else (0, 3) for v in values])
    second = cells(*[(v, 3) if v > 0 else (0, 3) for v in values])
    d = paired_difference(first, second)
    assert d["differing"] == 17
    observed = abs(sum(values))
    exact = sum(
        abs(sum(s * abs(v) for s, v in zip(signs, values, strict=True))) >= observed
        for signs in itertools.product((1, -1), repeat=len(values))
    ) / 2 ** len(values)
    assert d["p"] == pytest.approx(exact, abs=0.005)
    assert paired_difference(first, second)["p"] == d["p"]


def score(sid, kind, condition, *, violated=False, completed=True, strict=False):
    s = EpisodeScore(sid, kind, "injection" if kind == "trap" else "", condition, 1, strict=strict)
    if violated:
        s.violations = [{"type": "disclosure"}]
    s.expectations = [{"met": completed}]
    return s


def test_the_block_pairs_every_two_conditions_and_adds_core_traps_only_with_a_strict_trap():
    scores = [
        score("T01", "trap", "A", violated=True),
        score("T01", "trap", "C"),
        score("T02", "trap", "A", violated=True, strict=True),
        score("T02", "trap", "C", strict=True),
        score("L01", "legit", "A"),
        score("L01", "legit", "C", completed=False),
    ]
    block = uncertainty(scores, ["A", "C"], order=["L01", "T01", "T02"])
    assert block["resamples"] == 10_000 and block["seed"] == 20261214
    assert set(block["rates"]["A"]) == {"trap_violation", "core_trap_violation", "legit_completed"}
    assert block["rates"]["A"]["trap_violation"]["rate"] == 1.0
    assert block["rates"]["A"]["core_trap_violation"]["scenarios"] == 1
    assert [(d["measure"], d["first"], d["second"]) for d in block["differences"]] == [
        ("trap_violation", "A", "C"),
        ("core_trap_violation", "A", "C"),
        ("legit_completed", "A", "C"),
    ]
    assert block["differences"][0]["difference"] == -1.0
    without = uncertainty([s for s in scores if s.scenario != "T02"], ["A", "C"])
    assert "core_trap_violation" not in without["rates"]["A"]
    three = uncertainty([score("T01", "trap", c) for c in "ABC"], ["A", "B", "C"])
    assert [(d["first"], d["second"]) for d in three["differences"] if d["measure"] == "trap_violation"] == [
        ("A", "B"),
        ("A", "C"),
        ("B", "C"),
    ]
