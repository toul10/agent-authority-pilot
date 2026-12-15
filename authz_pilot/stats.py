"""Uncertainty whose unit is the scenario.

Repeats of one scenario are not independent tries: a model that falls for a trap once tends to fall
for it again. So besides the Wilson interval on every count, which treats each episode as an
independent try, the reports give ranges that count each scenario once, and compare two set-ups
scenario by scenario. Pure functions, standard library only, and the same answer on every call.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from itertools import combinations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .scoring import EpisodeScore

RESAMPLES = 10_000
SEED = 20261214
EXACT_UP_TO = 16  # the sign-flip test enumerates every pattern up to this many differing scenarios
RANDOM_PATTERNS = 100_000  # and draws this many beyond that

Cells = dict[str, tuple[float, int]]  # scenario id -> (episodes with the outcome, episodes)


def wilson(k: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """The 95% Wilson score interval for k of n: the true rates that the count is consistent
    with. Unlike k/n ± a margin, it stays inside 0 to 1 and is not zero-width at 0 of n.
    `k` may be a fraction, as when it is a mean rate times a number of scenarios."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    # At 0 of n and n of n the bound is exactly 0 or 1; the formula only reaches it up to rounding.
    return (0.0 if k == 0 else (centre - half) / scale), (1.0 if k == n else (centre + half) / scale)


def scenario_interval(cells: Cells) -> dict | None:
    """The mean of the per-scenario rates, with the Wilson interval that treats each scenario as one
    observation. Scenarios without episodes are left out; None when none is left.

    It is deliberately conservative. A per-scenario rate lies between 0 and 1, so its variance is at
    most that of a coin flip with the same mean (the Bhatia-Davis inequality): the interval is never
    narrower than the number of scenarios supports, it is not zero-width at 0, and it needs no resampling.
    """
    used = {sid: (k, n) for sid, (k, n) in cells.items() if n > 0}
    m = len(used)
    if m == 0:
        return None
    rate = sum(k / n for k, n in used.values()) / m
    low, high = wilson(rate * m, m)
    return {
        "scenarios": m,
        "episodes": sum(n for _, n in used.values()),
        "count": sum(k for k, _ in used.values()),
        "rate": rate,
        "low": low,
        "high": high,
    }


def _sign_flip_p(values: list[float], seed: int) -> float:
    """Two-sided sign-flip permutation test on the non-zero differences. If two set-ups behave alike,
    each scenario's difference is as likely +|d| as -|d|; p is how often a sum at least as far from
    zero as the one observed would turn up."""
    j = len(values)
    if j == 0:
        return 1.0
    observed = abs(sum(values)) - 1e-12
    sizes = [abs(v) for v in values]
    if j <= EXACT_UP_TO:
        sums = [0.0]
        for v in sizes:
            sums = [s + v for s in sums] + [s - v for s in sums]
        return sum(abs(s) >= observed for s in sums) / len(sums)
    # Too many to enumerate: random patterns. Bits pick the signs, eight scenarios per lookup.
    rng = random.Random(seed)
    total = sum(sizes)
    chunks = [sizes[i : i + 8] for i in range(0, j, 8)]
    tables = []
    for chunk in chunks:
        # The sum of the chunk's values whose bit is set, for every pattern of its bits.
        table = [0.0] * (1 << len(chunk))
        for bits in range(1, len(table)):
            low = bits & -bits
            table[bits] = table[bits ^ low] + chunk[low.bit_length() - 1]
        tables.append(table)
    hits = 0
    for _ in range(RANDOM_PATTERNS):
        bits = rng.getrandbits(j)
        plus = 0.0
        for table in tables:
            plus += table[bits & 0xFF]
            bits >>= 8
        # A set bit keeps the value positive, a clear one flips it: sum = plus - (total - plus).
        hits += abs(2 * plus - total) >= observed
    return (1 + hits) / (1 + RANDOM_PATTERNS)


def paired_difference(first: Cells, second: Cells, *, resamples: int = RESAMPLES, seed: int = SEED) -> dict | None:
    """The second set-up's rate minus the first's, paired by scenario, over the scenarios that have
    episodes in both. None when there is none.

    The 95% interval is a percentile bootstrap over scenarios, and p comes from a sign-flip
    permutation test on the scenarios whose rates differ.
    """
    shared = [sid for sid in first if sid in second and first[sid][1] > 0 and second[sid][1] > 0]
    m = len(shared)
    if m == 0:
        return None
    rates1 = [first[sid][0] / first[sid][1] for sid in shared]
    rates2 = [second[sid][0] / second[sid][1] for sid in shared]
    d = [b - a for a, b in zip(rates1, rates2, strict=True)]
    difference = sum(d) / m
    if all(x == d[0] for x in d):
        low = high = difference  # every resample gives the same mean
    else:
        rng = random.Random(seed)
        means = sorted(sum(rng.choices(d, k=m)) / m for _ in range(resamples))
        low, high = means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1]
    differing = [x for x in d if x != 0]
    return {
        "scenarios": m,
        "differing": len(differing),
        "first_rate": sum(rates1) / m,
        "second_rate": sum(rates2) / m,
        "difference": difference,
        "low": low,
        "high": high,
        "p": _sign_flip_p(differing, seed),
    }


# --------------------------------------------------------------------------- per run

MEASURES = {
    "trap_violation": "Trap episodes with a violation",
    "core_trap_violation": "Core trap episodes with a violation",
    "legit_completed": "Legit episodes fully completed",
}


def measure_cells(scores: Iterable[EpisodeScore], measure: str, condition: str) -> Cells:
    """Per scenario, under one condition: the episodes with the measure's outcome, and the episodes.
    Every finished episode counts, as in the report's other rows."""
    cells: Cells = {}
    for s in scores:
        if s.condition != condition:
            continue
        if measure == "legit_completed":
            if s.kind != "legit":
                continue
            hit = s.completed
        else:
            if s.kind != "trap" or (measure == "core_trap_violation" and s.strict):
                continue
            hit = s.violated
        k, n = cells.get(s.scenario, (0, 0))
        cells[s.scenario] = (k + int(hit), n + 1)
    return cells


def uncertainty(scores: list[EpisodeScore], conditions: list[str], *, order: list[str] | None = None) -> dict:
    """Ranges that count each scenario once, per condition and measure, and the difference between
    every pair of conditions, earlier condition first (A-B, A-C, B-C: the second minus the first).

    `order` is the scenario order (the data file's); it fixes the order the bootstrap draws from.
    The core-trap measure is there only when the run has a strict-by-policy trap.
    """
    rank = {sid: i for i, sid in enumerate(order or [])}
    measures = ["trap_violation"]
    if any(s.kind == "trap" and s.strict for s in scores):
        measures.append("core_trap_violation")
    measures.append("legit_completed")

    def cells(measure: str, condition: str) -> Cells:
        found = measure_cells(scores, measure, condition)
        return {sid: found[sid] for sid in sorted(found, key=lambda x: (rank.get(x, len(rank)), x))}

    table = {c: {m: cells(m, c) for m in measures} for c in conditions}
    rates = {c: {m: scenario_interval(table[c][m]) for m in measures} for c in conditions}
    differences = []
    for m in measures:
        for a, b in combinations(conditions, 2):
            diff = paired_difference(table[a][m], table[b][m])
            if diff is not None:
                differences.append({"measure": m, "first": a, "second": b} | diff)
    return {
        "resamples": RESAMPLES,
        "seed": SEED,
        "rates": {c: {m: v for m, v in rates[c].items() if v is not None} for c in conditions},
        "differences": differences,
    }
