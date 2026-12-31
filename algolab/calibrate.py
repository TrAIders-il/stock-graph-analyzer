#!/usr/bin/env python
"""How often does the shadow verdict get it wrong? The whole procedure on simulated data.

Checking raw p-values is not enough: a release decision also passes an eligibility floor, a
family correction, a material-effect floor and a one-date check. This runs exactly that code on
invented daily differences whose truth is known, with what real ones have: quiet dates, days
that move together, heavy tails, a rare large win, and comparisons that share a parent and so
are correlated. Two tables: the shadow verdict (``shadows.decide``, ``shadows.judge_family``)
and the gate's claimed improvement (``algo_economics.evidence``, ``algo_economics.promotion``).

    python algolab/calibrate.py                 # the active design, about a minute
    python algolab/calibrate.py --runs 400      # a quick look

Per cell, out of all runs:

- false promotion: a comparison with no true effect was called eligible (at least one of them)
- false rejection: a true effect of the size in the row was read as "no difference",
  "immaterial" or "worse"
- inconclusive: too little evidence, so no reading at all
- promoted: a true effect was found
"""
from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows console safety
    except Exception:
        pass

import numpy as np  # noqa: E402

from algolab import shadows  # noqa: E402

TAILS = ("normal", "heavy", "rare win")


def _noise(rng, shape, tail: str):
    """Mean 0, standard deviation 1."""
    if tail == "normal":
        return rng.standard_normal(shape)
    if tail == "heavy":
        return rng.standard_t(3, shape) / np.sqrt(3)
    win = rng.random(shape) < .1                      # one day in ten earns what nine lose
    return np.where(win, 3.0, -1 / 3)


def family(rng, days: int, active: float, spread: float, tail: str, cluster: float,
           related: float, means) -> list[list[float]]:
    """Daily differences of ``len(means)`` comparisons in dollars. ``active``: share of the
    dates on which the sides differ. ``spread``: the dollar standard deviation of those dates.
    ``cluster``: correlation of a date with the one before it. ``related``: correlation of the
    comparisons on one date. ``means``: the true mean per session, quiet dates included."""
    count = len(means)
    x = np.sqrt(related) * _noise(rng, (days, 1), tail) + np.sqrt(1 - related) * _noise(rng, (days, count), tail)
    for i in range(1, days):
        x[i] = cluster * x[i - 1] + np.sqrt(1 - cluster ** 2) * x[i]
    on = rng.random((days, count)) < active
    return ((spread * x + np.asarray(means) / active) * on).T.tolist()


def outcome(reading: str) -> str:
    if reading.startswith("inconclusive"):
        return "inconclusive"
    return "promoted" if "eligible for review" in reading else "rejected"


def cell(job: tuple) -> dict:
    seed, runs, design, days, setting, means = job
    rng = np.random.default_rng(seed)
    tally = dict.fromkeys(("false promotion", "false rejection", "inconclusive", "promoted"), 0)
    real = [m > 0 for m in means]
    for _ in range(runs):
        found = [shadows.decide(d, design) for d in family(rng, days, means=means, **setting)]
        shadows.judge_family(found, design)
        said = [outcome(f["reading"]) for f in found]
        tally["false promotion"] += any(s == "promoted" and not r for s, r in zip(said, real))
        if any(real):
            mine = [s for s, r in zip(said, real) if r]
            tally["false rejection"] += mine[0] == "rejected"
            tally["promoted"] += mine[0] == "promoted"
            tally["inconclusive"] += mine[0] == "inconclusive"
        else:
            tally["inconclusive"] += said[0] == "inconclusive"
    return {"days": days, **setting, "effect": max(means),
            **{k: v / runs for k, v in tally.items()}}


GATE_FAMILY, GATE_EFFECT = 3, 1.0        # strategies one change claims, and its declared effect


def gate_cell(job: tuple) -> dict:
    """The same for the gate: ``GATE_FAMILY`` strategies that really make money, so nothing but
    the paired comparison stands between a change that does nothing and a promotion."""
    from scripts import algo_economics as economics
    seed, runs, _, days, setting, means = job
    rng = np.random.default_rng(seed)
    tally = dict.fromkeys(("false promotion", "false rejection", "inconclusive", "promoted"), 0)
    names = [f"bot{i}" for i in range(len(means))]
    for _ in range(runs):
        moved = family(rng, days, means=means, **setting)
        own = rng.normal(15.0, setting["spread"], (len(means), days))
        sides = ({}, {})
        for d in range(days):
            for side, row in enumerate(sides):
                row["X", f"{d:03}"] = {"trades": [
                    {"trader": n, "family": "setups", "net_usd": float(own[i, d] + side * moved[i][d]),
                     "stress_usd": 0.0} for i, n in enumerate(names)]}
        shown = economics.promotion(economics.evidence(*sides), names, GATE_EFFECT)
        said = ["promoted" if not why else "inconclusive" if why.startswith("inconclusive") else "rejected"
                for why in shown.values()]
        tally["false promotion"] += any(s == "promoted" and m <= 0 for s, m in zip(said, means))
        tally["inconclusive"] += said[0] == "inconclusive"
        if means[0] > 0:
            tally["false rejection"] += said[0] == "rejected"
            tally["promoted"] += said[0] == "promoted"
    return {"days": days, **setting, "effect": max(means), **{k: v / runs for k, v in tally.items()}}


def gate_grid(spread: float) -> list[tuple]:
    return [(120, dict(active=active, spread=spread, tail=tail, cluster=cluster, related=.5),
             [effect] + [0.0] * (GATE_FAMILY - 1))
            for tail in TAILS for active, cluster, effect in (
                (.4, 0.0, 0.0), (.4, .3, 0.0), (.2, 0.0, 0.0), (.4, 0.0, 5.0))]


def grid(design: shadows.Design, spread: float) -> list[tuple]:
    """(days, setting, true means). Days: the design's own sessions."""
    days = len(shadows.sessions_between(design.start, design.end))
    count, out = len(design.shadows), []
    for tail in TAILS:
        for active, cluster in ((1.0, 0.0), (.4, 0.0), (.4, .3), (.2, 0.0)):
            setting = dict(active=active, spread=spread, tail=tail, cluster=cluster, related=.5)
            for effect in (0.0, *((2.0, 5.0, 10.0) if cluster == 0 and active == .4 else ())):
                out.append((days, setting, [effect] + [0.0] * (count - 1)))
    return out


def table(cells: list[dict]) -> str:
    def pct(x):
        return f"{x * 100:.1f}%"
    lines = ["| Sessions | Dates that differ | Tails | Day-to-day correlation | True effect $/session | "
             "False promotion | False rejection | Inconclusive | Promoted |",
             "|---:|---:|---|---:|---:|---:|---:|---:|---:|"]
    for c in cells:
        real = c["effect"] > 0
        lines.append(f"| {c['days']} | {c['active']:.0%} | {c['tail']} | {c['cluster']:g} | {c['effect']:g} | "
                     f"{pct(c['false promotion'])} | {pct(c['false rejection']) if real else '–'} | "
                     f"{pct(c['inconclusive'])} | {pct(c['promoted']) if real else '–'} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=4000, help="simulated evaluations per row")
    ap.add_argument("--spread", type=float, default=20.0,
                    help="dollar standard deviation of a date on which the sides differ")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    a = ap.parse_args(argv)
    design = shadows.active_design()
    jobs = [(514 + i, a.runs, design, *g) for i, g in enumerate(grid(design, a.spread))]
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        cells = list(pool.map(cell, jobs))
        gate = list(pool.map(gate_cell, [(900 + i, max(1, a.runs // 4), None, *g)
                                         for i, g in enumerate(gate_grid(a.spread))]))
    print(f"Design {design.version}: {len(design.shadows)} comparisons, {design.start} to {design.end}, at least "
          f"{design.min_changed} changed dates, material effect {design.effect_usd:g} $ a session. "
          f"{a.runs} runs per row, ${a.spread:g} spread.\n")
    print(table(cells))
    print(f"\nThe gate: {GATE_FAMILY} strategies claimed, {GATE_EFFECT:g} $ a session, {max(1, a.runs // 4)} runs per row.\n")
    print(table(gate))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
