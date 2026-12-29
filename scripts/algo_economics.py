"""Research-side execution math. Work in the traded instrument's prices, including ETFs."""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np


def unit_economics(entry, stop, target, qty, fee, drag):
    """Long fill (including an inverse fund). Drag is round-trip USD per share."""
    if not all(math.isfinite(x) for x in (entry, stop, target, qty, fee, drag)):
        raise ValueError("non-finite order")
    if not 0 < stop < entry < target or qty <= 0 or min(fee, drag) < 0:
        raise ValueError("invalid long geometry, quantity or cost")
    cost = fee + qty * drag
    gain = qty * (target - entry) - cost
    loss = qty * (entry - stop) + cost
    return dict(cost=cost, gain=gain, loss=loss, net_rr=gain/loss,
                break_even=loss/(qty * (target - stop)))


def risk_qty(entry, stop, target, budget, cap, fee, drag, gap=0.0):
    """Whole shares bounded by cash including half the fee, loss budget and gap stress.
    Zero means infeasible. No leverage multiplier on observed ETF prices.
    """
    unit_economics(entry, stop, target, 1, fee, drag)
    if not all(math.isfinite(x) and x >= 0 for x in (budget, cap, gap)):
        raise ValueError("invalid budget")
    q = max(0, min(math.floor((cap-fee/2)/entry),
                   math.floor((budget-fee)/(entry-stop+drag+gap))))
    return q if q * (target-entry-drag) > fee else 0


def price_trade(t, costs):
    """Reprice a simulated trade exactly once, before any aggregation. The same contract as
    ``stockanalyzer.costs.booked_pnl``, written out because the base tree may not have it."""
    e, s, target = t["entry"], t["stop"], t["target"]
    q = t["shares"]
    x = t["raw_exit"]
    if not math.isfinite(x) or x <= 0 or t["why"] in ("open", "pending"):
        raise ValueError("no final fill")
    fee = t["fee_usd"]
    drag = costs.round_trip_cost(e)
    model = unit_economics(e, s, target, q, fee, drag)
    gross = q * (x-e)
    net = gross - model["cost"]
    return dict(net_usd=net, stress_usd=net-q*drag, gross_r=(x-e)/(e-s),
                r=net/(q*(e-s)), planned_loss=model["loss"],
                net_rr=model["net_rr"], binary_be=model["break_even"])


def interval(values, seed=514, draws=4000, block=5):
    """Circular moving-block bootstrap of mean dollars per session, including zeros."""
    v = np.asarray(values, dtype=float)
    n = len(v)
    if n < 2*block or not np.isfinite(v).all():
        return None
    rng = np.random.default_rng(seed)
    starts = rng.integers(n, size=(draws, math.ceil(n/block), 1))
    indices = ((starts + np.arange(block)) % n).reshape(draws, -1)[:, :n]
    return np.quantile(v[indices].mean(axis=1), [.025, .975]).tolist()


def evidence(base, change, by_exposure=False):
    """Absolute results and paired change by calendar date, retaining every tail.
    Direction is diagnostic only. A selected replay is never an approval.
    """
    dates = sorted({d for _, d in set(base) | set(change)})
    records = []
    for side in (base, change):
        groups = defaultdict(list)
        for (_, day), row in side.items():
            for t in row.get("trades", []):
                if "net_usd" not in t:
                    continue
                key = t["trader"]
                if by_exposure:
                    key += " / " + t.get("exposure", "unclassified")
                groups[key].append((day, t))
        records.append(groups)
    a, b = records
    out = {}
    for name in sorted(set(a) | set(b)):
        def daily(group, field):
            totals = defaultdict(float)
            for day, t in group:
                totals[day] += t[field]
            return np.array([totals[d] for d in dates], dtype=float)
        old, new = daily(a[name], "net_usd"), daily(b[name], "net_usd")
        delta = new-old
        active = len({d for d, _ in b[name]})
        moved = int(np.count_nonzero(abs(delta) > 1e-8))
        # Never turn unobserved bot days into zero-profit sessions for inference.
        selected = (any(t.get("family") != "setups" for _, t in a[name] + b[name])
                    and any(r.get("replayed") is False for r in (*base.values(), *change.values())))
        band, diff = (None, None) if selected else (interval(new), interval(delta))
        stress = daily(b[name], "stress_usd")
        eq = np.r_[0.0, np.cumsum(new)]
        # A floor for descriptive labels, not an assertion of sufficient power.
        def direction(series, count, ci):
            if count < 30 or ci is None:
                return "insufficient"
            if ci[0] > 0 and series.sum()-series.max() > 0:
                return "positive"
            if ci[1] < 0 and series.sum()-series.min() < 0:
                return "negative"
            return "uncertain"
        out[name] = dict(selected=selected, days=len(dates), active=active, changed=moved,
                         trades=len(b[name]), base_usd=float(old.sum()), net_usd=float(new.sum()),
                         stressed_usd=float(stress.sum()), delta_usd=float(delta.sum()),
                         no_best=float(new.sum()-new.max()), worst=float(new.min()),
                         drawdown=float((np.maximum.accumulate(eq)-eq).max()),
                         daily_ci=band, delta_daily_ci=diff,
                         edge=direction(new, active, band),
                         change=direction(delta, moved, diff) if a[name] else "new")
    return out


def table(data, title="Economic screen · research only"):
    if not data:
        return []
    lines = ["## " + title, "",
             "Dollar P&L at modeled size including fees and execution drag. Normalized: both "
             "sides are repriced from raw fills with the same costs. Stress doubles drag. "
             "Paired intervals use five-session blocks with zero days. Selected days and short "
             "samples cannot establish profitability. No shocks or outliers are deleted.", "",
             "| Bot | Active dates | Base $ | Change $ | Stress $ | Drawdown $ | "
             "Δ $/session 95% interval | Absolute | Paired |",
             "|---|---:|---:|---:|---:|---:|---|---|---|"]
    for bot, x in data.items():
        ci = x["delta_daily_ci"]
        label = f"{ci[0]:+.2f} to {ci[1]:+.2f}" if ci else "insufficient"
        if x["selected"]:
            label = "selected days"
        lines.append(f"| {bot} | {x['active']} | {x['base_usd']:+.2f} | {x['net_usd']:+.2f} | "
                     f"{x['stressed_usd']:+.2f} | {x['drawdown']:.2f} | {label} | "
                     f"{x['edge']} | {x['change']} |")
    return lines + [""]
