"""Research-side execution math. Work in the traded instrument's prices, including ETFs."""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np


def _model():
    """Use the driver tariff and drag even when a baseline predates the tariff."""
    import importlib.util
    import sys
    from pathlib import Path
    name = "_gate_costs"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / "stockanalyzer/costs.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def commission(qty):
    return _model().round_trip_fee(qty)


def round_trip_cost(entry):
    return _model().round_trip_cost(entry)


BAR_S = 300                     # an exit is stamped with its bar's start
# The worker trades these families inside a forming bar. The five-minute replay
# cannot support a live improvement claim for either (docs/replay-parity.md). For every other
# bot the claim needs a parity file (``algo_evidence.unproven``).
FORMING_BAR_BOTS = ("rev-", "bot-gap-")

# The universes a comparison can run on. ``etf``: the leveraged funds the day-trade bots are
# meant for. ``full`` is mostly ordinary shares, where the same setups behave differently.
MODES = {
    "fast": ("SNXX", "SNDQ", "NBIZ", "NBIS"),
    "etf": ("SNXX", "SNDQ", "NBIZ", "SOXL"),
    "full": ("INTC", "AMD", "NVDA", "TSLA", "PLTR", "SMCI", "MU", "SNDK",
             "SNXX", "SNDQ", "NBIZ", "NBIS"),
}


PRIORITY = ("earliest order, then best planned net reward:risk, then ticker, then the plan's own "
            "numbers, then the strategy's place in the frozen list; never the bot's name")


def priority(t):
    """Who goes first when several orders want the account at the same moment (``PRIORITY``).
    Declared before any outcome is known, and reads none."""
    plan = [t.get(k) or 0.0 for k in ("entry", "stop", "target", "shares")]
    rr = 0.0
    if 0 < plan[1] < plan[0] < plan[2] and plan[3] > 0:
        rr = unit_economics(*plan, t.get("fee_usd", 0.0), round_trip_cost(plan[0]))["net_rr"]
    return (-round(rr, 6), t["ticker"], *plan, bool(t.get("managed")), t.get("rank", 0))


def _placed(t):
    return t.get("placed_ts", t["in_ts"])


def allocate(orders, links, cash, related_held, settles=None, trace=None):
    """One cash account, walked in the order things happened. Sets ``refused`` on each order.
    ``trace``: a list that gets (order, settled cash, unsettled proceeds) before each decision.

    An order reserves its cost from ``placed_ts`` (default: its fill, ``in_ts``). Filled, it
    holds the symbol to the end of the bar it leaves in (``out_ts``), because within a bar
    nobody knows what came first, and its proceeds buy again only from ``settles(out_ts)``.
    Never filled (``in_ts`` None), it gives the reservation back when it is cancelled or
    expires (``end_ts``) and never touches the profit. An order whose end is unknown holds
    its cash to the end. The account never holds two positions in one symbol or in funds
    on one underlying, whichever bots ask.

    ``later`` marks a further entry of the same bot, ticker and day: it counts only if the
    account refused the ones before it."""
    settled, due, held, entered = cash, [], [], set()
    for order in sorted(orders, key=lambda t: (_placed(t), priority(t))):
        now, working = _placed(order), []
        for h in held:
            if h["in_ts"] is None:
                if h.get("end_ts") is None or h["end_ts"] > now:
                    working.append(h)
                else:
                    settled += h["_cost"]
            elif h["out_ts"] is None or h["net_usd"] is None or h["out_ts"] + BAR_S > now:
                working.append(h)
            else:
                due.append((settles(h["out_ts"]) if settles else h["out_ts"] + BAR_S,
                            h["_cost"] + h["net_usd"]))
        held = working
        settled += sum(usd for when, usd in due if when <= now)
        due = [(when, usd) for when, usd in due if when > now]
        if trace is not None:
            trace.append((order, settled, sum(usd for _, usd in due)))
        symbols = [h["ticker"] for h in held]
        related = related_held(links, order["ticker"], symbols)
        cost = order["stake"] + order.get("fee_usd", 0) / 2
        once = (order.get("trader"), order["ticker"], order.get("day"))
        order["refused"] = ""
        if order.get("later") and once in entered:
            order["refused"] = "entered earlier"
        elif order["ticker"] in symbols:
            order["refused"] = f"already holds {order['ticker']}"
        elif related:
            order["refused"] = f"{related[0][1]} with {related[0][0]}"
        elif settled < cost:
            order["refused"] = ("cash not settled yet" if settled + sum(usd for _, usd in due) >= cost
                                else "no cash left")
        else:
            entered.add(once)
            settled -= cost
            held.append({**order, "_cost": cost})


def whole_shares(t, costs):
    """The trade as an account would place it: whole shares within the bot's stake, priced
    again at that size. None when not even one share, or its target does not pay the fee."""
    shares = math.floor(round(t["stake"] / t["entry"], 6))
    if shares < 1 or not costs.entry_check(t["entry"], t["stop"], t["target"], shares * t["entry"]).ok:
        return None
    sized = {**t, "shares": shares, "stake": shares * t["entry"], "fee_usd": costs.round_trip_fee(shares)}
    return {**sized, **price_trade(sized, costs)}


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
    fee = costs.round_trip_fee(q) if hasattr(costs, "round_trip_fee") else commission(q)
    drag = costs.round_trip_cost(e)
    model = unit_economics(e, s, target, q, fee, drag)
    gross = q * (x-e)
    net = gross - model["cost"]
    return dict(net_usd=net, stress_usd=net-q*drag, gross_r=(x-e)/(e-s),
                r=net/(q*(e-s)), planned_loss=model["loss"],
                net_rr=model["net_rr"], binary_be=model["break_even"])


def cautious(rows, frames):
    """(``rows`` as bad as their five-minute bars allow, {bot: what is in doubt}).

    A bar's low says that a price was printed, not that the worker, which looks once or twice
    a minute, was offered it. So a purchase below the bar's open that made money may never have
    happened: it earns nothing here, while a losing one stays. A stop is sold at the low of its
    bar, not at the stop. Both sides of a comparison are treated alike, so a trade that did not
    change still doesn't. A trade whose bars are missing keeps no result."""
    clocks, out, doubts = {}, {}, {}
    for (ticker, day), row in rows.items():
        if ticker not in clocks:
            bars = frames.get(ticker)
            clocks[ticker] = {} if bars is None else {
                (f"{t:%Y-%m-%d}", f"{t:%H:%M}"): (float(o), float(low))
                for t, o, low in zip(bars.index, bars["open"], bars["low"])}
        kept = []
        for t in row.get("trades") or []:
            if "net_usd" not in t:
                kept.append(t)
                continue
            seen = doubts.setdefault(t["trader"], dict(fills=0, stops=0, missing=0, usd=0.0))
            stopped = str(t["why"]).startswith("stop")
            bought = clocks[ticker].get((day, t["in"]))
            left = clocks[ticker].get((day, t.get("out") or t.get("held_until")))
            if bought is None or (stopped and left is None):
                seen["missing"] += 1
                kept.append({k: v for k, v in t.items() if k != "net_usd"})
                continue
            if round(t["entry"], 4) < round(bought[0], 4):
                seen["fills"] += 1
                if t["net_usd"] > 0:
                    seen["usd"] -= t["net_usd"]
                    continue
            if stopped and left[1] < t["raw_exit"]:
                worse = {**t, "raw_exit": left[1]}
                worse.update(price_trade(worse, _model()))
                seen["stops"] += 1
                seen["usd"] += worse["net_usd"] - t["net_usd"]
                t = worse
            kept.append(t)
        out[ticker, day] = {**row, "trades": kept}
    return out, {bot: x for bot, x in doubts.items() if x["fills"] or x["stops"] or x["missing"]}


def paired_test(values, block=5):
    """(95% interval of the mean per session, two-sided p), zeros included, or None when there
    are fewer than six groups or nothing varies.

    Neighbouring sessions move together, so the independent unit is a group of ``block`` of
    them, judged with Student's t on the number of groups. A bootstrap of the same blocks
    called 4.5% of pure noise significant at 1% with 30 sessions and 2.6% with 60; this calls
    0.5% to 1.6% (``algolab/calibrate.py``)."""
    from scipy.stats import t as student
    v = np.asarray(values, dtype=float)
    n, groups = len(v), len(v) // block
    if groups < 6 or not np.isfinite(v).all():
        return None
    mean = float(v.mean())
    sums = np.array([(w - mean).sum() for w in np.array_split(v, groups)])
    error = math.sqrt(groups / (groups - 1) * float((sums ** 2).sum())) / n
    if error <= 1e-12 * max(1.0, abs(mean)):
        return None
    half = float(student.ppf(.975, groups - 1)) * error
    return [mean - half, mean + half], float(2 * student.sf(abs(mean) / error, groups - 1))


def holm(ps, count):
    """Holm's adjusted p for each of ``ps``, for a family of ``count`` tests: every candidate
    that could have been picked, not only the ones with enough evidence for a p."""
    out, running = [0.0] * len(ps), 0.0
    for i, k in enumerate(sorted(range(len(ps)), key=ps.__getitem__)):
        running = max(running, min(1.0, (count - i) * ps[k]))
        out[k] = running
    return out


def promotion(economics, family, effect_usd, min_changed=30):
    """{bot: why it is NOT shown to be better, or ""} for a claimed improvement of ``family``.
    All of it was fixed before the result: who is in the family, the smallest mean difference
    per session worth a change, and how many dates have to differ."""
    found = {bot: economics.get(bot) or {} for bot in family}
    tested = [bot for bot, x in found.items()
              if x.get("delta_p") is not None and x["changed"] >= min_changed and not x["uncosted"]]
    adjusted = dict(zip(tested, holm([found[b]["delta_p"] for b in tested], len(found))))
    out = {}
    for bot, x in found.items():
        mean = x.get("delta_mean", 0.0)
        out[bot] = (
            f"{x['uncosted']} rows without a cost" if x.get("uncosted") else
            f"inconclusive, {x.get('changed', 0)} of {min_changed} changed dates" if bot not in adjusted else
            f"no measured difference (Holm p {adjusted[bot]:.3f})" if adjusted[bot] >= .05 else
            f"worse than before by {-mean:.2f} $ a session" if mean < 0 else
            f"{mean:+.2f} $ a session is under the declared {effect_usd:g} $" if mean < effect_usd else
            "better only because of one date" if x["delta_no_best"] <= 0 else
            f"still {x['edge']} on its own result" if x["edge"] != "positive" else "")
    return out


def evidence(base, change, by_exposure=False):
    """Absolute results and paired change by calendar date, retaining every tail.
    Direction is diagnostic only. A selected replay is never an approval.
    """
    dates = sorted({d for _, d in set(base) | set(change)})
    records = []
    uncosted = defaultdict(int)          # rows no cost can be put on: counted, never certified
    for side in (base, change):
        groups = defaultdict(list)
        for (_, day), row in side.items():
            for t in row.get("trades", []):
                key = t["trader"]
                if by_exposure:
                    key += " / " + t.get("exposure", "unclassified")
                if "net_usd" not in t:
                    uncosted[key] += 1
                    continue
                groups[key].append((day, t))
        records.append(groups)
    a, b = records
    out = {}
    for name in sorted(set(a) | set(b) | set(uncosted)):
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
        (band, _), (diff, p) = ((None, None),) * 2 if selected else (
            paired_test(x) or (None, None) for x in (new, delta))
        stress = daily(b[name], "stress_usd")
        eq = np.r_[0.0, np.cumsum(new)]
        # A floor for descriptive labels, not an assertion of sufficient power.
        def direction(series, count, ci):
            if uncosted[name]:
                return "uncosted rows"
            if count < 30 or ci is None:
                return "insufficient"
            if ci[0] > 0 and series.sum()-series.max() > 0:
                return "positive"
            if ci[1] < 0 and series.sum()-series.min() < 0:
                return "negative"
            return "uncertain"
        out[name] = dict(selected=selected, days=len(dates), active=active, changed=moved,
                         trades=len(b[name]), uncosted=uncosted[name], base_usd=float(old.sum()), net_usd=float(new.sum()),
                         stressed_usd=float(stress.sum()), delta_usd=float(delta.sum()),
                         no_best=float(new.sum()-new.max()), worst=float(new.min()),
                         drawdown=float((np.maximum.accumulate(eq)-eq).max()),
                         daily_ci=band, delta_daily_ci=diff, delta_p=p,
                         delta_mean=float(delta.mean()), delta_no_best=float(delta.sum()-delta.max()),
                         edge=direction(new, active, band),
                         change=direction(delta, moved, diff) if a[name] else "new")
    return out


def table(data, title="Economic screen · research only"):
    if not data:
        return []
    lines = ["## " + title, "",
             "Dollar P&L at modeled size including fees and execution drag. Normalized: both "
             "sides are repriced from raw fills with the same costs. Stress doubles drag. "
             "Paired intervals compare groups of five sessions, zero days included. Selected days and short "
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
    missing = {bot: x["uncosted"] for bot, x in data.items() if x.get("uncosted")}
    if missing:
        lines += ["", "Rows without a usable size, stop or final fill. They are in no dollar figure "
                  "above and block any conclusion about their bot: "
                  + ", ".join(f"{bot} {n}" for bot, n in missing.items()) + "."]
    return lines + [""]
