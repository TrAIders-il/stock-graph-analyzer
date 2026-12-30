#!/usr/bin/env python
"""Shadow experiments: one changed rule against its parent bot, offline only.

A shadow is a strategy idea that trades nothing. It reads the same bars as its parent bot,
changes exactly ONE rule, and is run beside the parent through the replay's own engine: a
signal fills at the next bar's open, the same exits run, and the same costs are booked
(``stockanalyzer.costs``). Both sides see every ticker-day, so a trade that only one of them
took, or that the fee gate refused, stays visible.

What it is not: no live bot, no row in the virtual book, no line in the default replay, scan
or gate totals. Nothing in ``stockanalyzer/`` or ``app.py`` may import this module
(``tests/test_shadows.py``). To trade an idea it needs its own ``[ALGO]`` change under a new
bot name.

``since`` is the day a shadow's rule was written down. Sessions before it were already known
when the idea was chosen, so they can show a fault but never confirm an edge: the report keeps
them apart and prints no verdict for them. From ``since`` on the rule is frozen. A changed rule
is a new shadow with a new name and date.

    python algolab/shadows.py --hist .local/replay-ab/hist/2026-12-27 SNXX SNDQ --from 2026-10-27
    python algolab/shadows.py SNXX SNDQ NBIZ              # fetches ~60 days per ticker

``--hist`` reads the pickles written by ``scripts/algo_replay_ab.py``. Unpickling runs code, so
pass only a folder this project wrote.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import pickle
import statistics
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows console safety
    except Exception:
        pass

import pandas as pd  # noqa: E402

from stockanalyzer import costs, etf_links, replay, replay_scan, virtualbook  # noqa: E402
from stockanalyzer.analysis import asof  # noqa: E402
from stockanalyzer.analysis.daycard import build_day_card  # noqa: E402
from stockanalyzer.analysis.indicators import relative_volume_at_clock  # noqa: E402
from stockanalyzer.dailyreport import ACCOUNT_USD  # noqa: E402
from stockanalyzer.data.market_session import last_bar_clock  # noqa: E402
from stockanalyzer.db import sandbox  # noqa: E402
from stockanalyzer.explain.swing import SOFT_VETOES  # noqa: E402
from stockanalyzer.setups import orb, reversal  # noqa: E402

MIN_DATES = 30          # prospective dates on which the two sides differ, before any reading
NEAR_MISS_SCORE = 70    # bot-70's own threshold, frozen until its score is calibrated


class Read(NamedTuple):
    """Everything a shadow may look at when it decides on one bar. Nothing here is later
    than the bar: the reports are the replay's as-of ones and ``i5`` ends with the bar."""
    bar: replay.ReplayBar
    reports: dict
    i5: pd.DataFrame
    orange: orb.OpeningRange | None
    prev_close: float | None


class Swing(NamedTuple):
    """A swing decision; its prices are the bar's own plan."""
    fired: bool
    reason: str


@dataclass(frozen=True)
class Shadow:
    name: str
    parent: str          # the live bot it is compared with, never changed by this file
    family: str          # "gap" | "reversal" | "swing": which decision it replaces
    change: str          # the ONE rule that differs from the parent
    since: str           # the day the rule was frozen, YYYY-MM-DD
    read: Callable[[Read], object]


# ── the changed rules ──────────────────────────────────────────────────────── #

def _gap_clock_volume(r: Read) -> orb.GapGoDecision:
    """The parent's decision with only its volume gauge replaced. Unknown volume passes, as
    it does for the parent, and says so."""
    known = r.orange if r.bar.decision_at.strftime("%H:%M") >= "09:45" else None
    dec = orb.gap_and_go_signal(known, None, r.bar.close, r.bar.decision_at)
    volume = relative_volume_at_clock(r.i5, sessions=20)
    if not dec.fired:
        return replace(dec, rvol=volume)
    if volume is None:
        return replace(dec, reason=dec.reason + " (volume history too short to judge)")
    if volume <= orb.MIN_BREAKOUT_RVOL:
        return replace(dec, fired=False, rvol=volume, vol_ok=False,
                       reason=f"break on {volume:.1f}x the volume of this clock "
                              f"(need > {orb.MIN_BREAKOUT_RVOL:g}x)")
    return replace(dec, rvol=volume)


def _reversal(parent: str, regular_only: bool = False, **changed):
    cfg = replace(next(c for c in reversal.REVERSAL_VARIANTS if c.name == parent), **changed)

    def read(r: Read) -> reversal.ReversalDecision:
        card = (build_day_card(r.reports, r.bar.close, regular_only=True) if regular_only
                else r.bar.card)
        return reversal.reversal_signal(card, r.bar.d1.df if r.bar.d1 is not None else None,
                                        r.bar.close, asof.higher_trend(r.reports), r.prev_close,
                                        r.bar.decision_at, cfg)
    return read


def _swing_near_miss(r: Read) -> Swing:
    """bot-70's idea made reachable: a high score that only a soft gate stopped. One hard
    veto, or a plan already called extended, always blocks."""
    b = r.bar
    if b.go:
        return Swing(False, "GO: bot-GO's trade")
    if b.extended or not b.vetoes or not set(b.vetoes) <= SOFT_VETOES:
        return Swing(False, "hard veto: " + (", ".join(b.vetoes) or "extended"))
    if b.score < NEAR_MISS_SCORE:
        return Swing(False, f"score {b.score} under {NEAR_MISS_SCORE}")
    return Swing(True, "only soft gates failed: " + ", ".join(b.vetoes))


SHADOWS = (
    Shadow("shadow-gap-clock-volume", "bot-gap-mgd", "gap",
           "break volume compared with the same clock slot of the last 20 sessions, not with the "
           "20 bars before it", "2026-12-29", _gap_clock_volume),
    Shadow("shadow-rev-trend-regular", "rev-trend-confirm", "reversal",
           "day range, bias and volume nodes from regular-session bars only", "2026-12-29",
           _reversal("rev-trend-confirm", regular_only=True)),
    Shadow("shadow-rev-strong-regular", "rev-strong-touch", "reversal",
           "day range, bias and volume nodes from regular-session bars only", "2026-12-29",
           _reversal("rev-strong-touch", regular_only=True)),
    Shadow("shadow-rev-strong-volstop", "rev-strong-touch", "reversal",
           "stop at least 1.5 median bar ranges away; no deadline and no reward floor, which "
           "rev-strong-vol changes together with it", "2026-12-29",
           _reversal("rev-strong-touch", stop_mode="vol")),
    Shadow("shadow-swing-near-miss", "bot-70", "swing",
           "takes a plan scored 70 or more that only soft gates stopped; bot-70's own rule can "
           "never be met by a built plan", "2026-12-29", _swing_near_miss),
)


# ── running both sides through the replay engine ───────────────────────────── #

def parent_decision(shadow: Shadow, bar: replay.ReplayBar):
    if shadow.family == "gap":
        return bar.bots.orb
    if shadow.family == "reversal":
        return next(d for d in bar.bots.reversals if d.variant == shadow.parent)
    armed = shadow.parent in replay.armed_swing_bots(bar)
    return Swing(armed, "" if armed else "not armed")


def _stage(bar: replay.ReplayBar, family: str, dec) -> replay.ReplayBar:
    """``bar`` with ``dec`` as its only decision, so ``replay.apply_bar`` trades nothing else."""
    quiet = replace(bar.bots, orb=replace(bar.bots.orb, fired=False), reversals=(),
                    swing_go=False, setups=())
    if family == "gap":
        return replace(bar, scored=(), bots=replace(quiet, orb=dec))
    if family == "reversal":
        return replace(bar, scored=(), bots=replace(quiet, reversals=(dec,)))
    return replace(bar, scored=(), bots=quiet, go=dec.fired, actionable=dec.fired, extended=False)


_SWITCH = {"gap": "orb", "reversal": "rev", "swing": "swing"}


def _plan(bar, family: str, dec) -> tuple[float, float]:
    return (bar.stop, bar.target) if family == "swing" else (dec.stop, dec.target)


def play(sess: replay.ReplaySession, shadow: Shadow, decisions: list, db: Path) -> dict:
    """One side of one ticker-day on the book at ``db``: its signals, and why the first ones
    that opened nothing were refused. Day trades end flat; a swing position stays open."""
    staged = replace(sess, bars=tuple(_stage(b, shadow.family, d)
                                      for b, d in zip(sess.bars, decisions, strict=True)))
    held = db.exists() and any(r["status"] in ("open", "pending") for r in replay.load_book(db))
    signals, refused, entered, closed = [], [], False, []
    for i, bar in enumerate(staged.bars):
        signal = bool(i) and decisions[i - 1].fired
        if not held and not signal:
            continue                                # an empty book and no order: nothing to do
        events = replay.apply_bar(staged, i, {_SWITCH[shadow.family]: True}, db)
        entered |= any(e["kind"] == "open" for e in events)
        if shadow.family == "swing" and bar.clock == last_bar_clock(bar.t):
            with replay.book(db) as owner:          # apply_bar leaves the last bar to force_flat
                for px in (bar.low, bar.high, bar.close):
                    events += [{"kind": "mark", "row": r} for r in virtualbook.mark(
                        sess.ticker, px, now=bar.epoch, user_id=owner, crossed=True)]
        closed += [e["row"] for e in events if e["kind"] != "open" and e["row"]["status"] == "closed"]
        if signal:
            signals.append(staged.bars[i - 1].clock)
            if not entered:
                refused.append({"t": staged.bars[i - 1].clock, "reason": "already in a position"
                                if held else _refusal(staged.bars[i - 1], bar, shadow.family,
                                                      decisions[i - 1])})
        held = any(r["status"] in ("open", "pending") for r in replay.load_book(db))
    if decisions and decisions[-1].fired:
        signals.append(staged.bars[-1].clock)
        if not entered:
            refused.append({"t": staged.bars[-1].clock, "reason": "no later print to fill at"})
    if held and shadow.family != "swing" and sess.complete:
        replay.force_flat(staged, db)
    ambiguous = sum(replay.best_case_r(staged, r) is not None for r in closed)
    return {"signals": signals, "refused": refused, "ambiguous": ambiguous}


def _refusal(before, bar, family: str, dec) -> str:
    if bar.epoch - before.epoch != 300:
        return "the next bar never printed"
    stop, target = _plan(before, family, dec)
    check = costs.entry_check(bar.open, stop, target)
    return check.reason if not check.ok else "too late in the day"


def _row(sess: replay.ReplaySession, name: str, side: str, played: dict) -> dict:
    return {"shadow": name, "side": side, "ticker": sess.ticker, "day": f"{sess.day:%Y-%m-%d}",
            "bars": len(sess.bars), "complete": sess.complete,
            "mark": sess.bars[-1].close if sess.complete and sess.bars else None, **played}


def run_day(hist: dict, ticker: str, day, shadows=SHADOWS) -> dict:
    """One ticker-day: the finished day trades of both sides, and the swing decisions, which
    ``carry`` plays afterwards because their positions outlive the day."""
    day = pd.Timestamp(day).normalize()
    prev_close = hist["prev_close"].get(day)
    seen: list[Read] = []
    sess = replay.precompute_day(
        hist["i5"], hist["i30"], hist["daily"], day, prev_close, ticker=ticker,
        market_i5=hist.get("market_i5"), market_sign=hist.get("market_sign", 1),
        sector=hist.get("sector"), ref=hist.get("ref"),
        observe=lambda bar, reports, orange: seen.append(
            Read(bar, reports, hist["i5"].loc[:bar.t], orange, prev_close)))
    out = {"rows": [], "trades": [], "swing": []}
    # Without the frames a session is small enough to hand to another process.
    light = replace(sess, bars=tuple(replace(b, d1=None, card=None, scored=()) for b in sess.bars))
    with tempfile.TemporaryDirectory(prefix="shadows-") as tmp:
        for s in shadows:
            for side, decisions in (("parent", [parent_decision(s, b) for b in sess.bars]),
                                    ("shadow", [s.read(r) for r in seen])):
                if s.family == "swing":
                    out["swing"].append((s.name, side, light, decisions))
                    continue
                db = Path(tmp) / f"{s.name}-{side}.db"
                try:
                    out["rows"].append(_row(sess, s.name, side, play(sess, s, decisions, db)))
                    if db.exists():
                        out["trades"] += [_trade(r, s.name, side) for r in replay.load_book(db)]
                finally:
                    sandbox.release(db)
    return out


def carry(days: list[dict], shadows=SHADOWS) -> dict:
    """The swing sides of one ticker's ``run_day`` results, in date order on one book each."""
    named, out = {s.name: s for s in shadows}, {"rows": [], "trades": []}
    books: dict[Path, tuple[str, str]] = {}
    with tempfile.TemporaryDirectory(prefix="shadows-") as tmp:
        try:
            for name, side, sess, decisions in sorted((x for d in days for x in d["swing"]),
                                                      key=lambda x: x[2].day):
                db = Path(tmp) / f"{name}-{side}.db"
                books[db] = (name, side)
                out["rows"].append(_row(sess, name, side, play(sess, named[name], decisions, db)))
            for db, (name, side) in books.items():
                if db.exists():
                    out["trades"] += [_trade(r, name, side) for r in replay.load_book(db)]
        finally:
            for db in books:
                sandbox.release(db)
    return out


def run_ticker(hist: dict, ticker: str, days: list, shadows=SHADOWS) -> dict:
    """Every shadow and its parent on one ticker, day by day, in this process."""
    return merge([run_day(hist, ticker, d, shadows) for d in days], shadows)


def merge(days: list[dict], shadows=SHADOWS) -> dict:
    """One ticker's ``run_day`` results with its swing books played through."""
    swing = carry(days, shadows)
    return {k: [x for d in days for x in d[k]] + swing[k] for k in ("rows", "trades")}


def _trade(row: dict, name: str, side: str) -> dict:
    pnl = costs.booked_pnl(row)
    opened = row.get("activated_ts") or row["opened_ts"]
    stamp = pd.Timestamp(opened, unit="s", tz="UTC").tz_convert(asof.ET)
    return {"shadow": name, "side": side, "ticker": row["ticker"], "day": f"{stamp:%Y-%m-%d}",
            "in": f"{stamp:%H:%M}", "in_ts": opened, "out_ts": row.get("closed_ts"),
            "entry": row["entry"], "stop": row["init_stop"], "target": row["target"],
            "exit": row.get("exit_price"), "why": row.get("close_reason") or row["status"],
            "shares": row["shares"], "fee_usd": row["fee_usd"],
            "drag_per_share": costs.drag_per_share(row),
            "stake": row["entry"] * row["shares"], "net_usd": None if pnl is None else pnl.net_usd,
            "net_r": None if pnl is None else pnl.net_r}


# ── what one account could have held ───────────────────────────────────────── #

def portfolio(trades: list[dict], links: list, cash: float = ACCOUNT_USD) -> None:
    """Set ``refused`` on each trade of ONE side that a single account would not have taken:
    another fund on the same underlying already held, or not enough cash. In entry order; a
    trade whose exit is unknown holds its cash to the end."""
    from scripts.algo_economics import allocate
    allocate(trades, links, cash, etf_links.related_held)


# ── the report ─────────────────────────────────────────────────────────────── #

def _side(trades: list[dict], rows: list[dict], days: list[str]) -> dict:
    kept = [t for t in trades if not t["refused"]]
    sample_rows = [r for r in rows if r["day"] in days]
    done = []
    unresolved = 0
    by_day = dict.fromkeys(days, 0.0)
    marks = {(r["ticker"], r["day"]): r.get("mark") for r in rows}
    dates = sorted({r["day"] for r in rows})
    missing = any(not r["complete"] for r in sample_rows)
    for t in kept:
        closed = t["day"] if "shares" not in t else (
            pd.Timestamp(t["out_ts"], unit="s", tz="UTC").tz_convert(asof.ET).date().isoformat()
            if t["out_ts"] is not None else None)
        if closed and closed < days[0]:
            continue
        if closed and closed <= days[-1] and t["net_usd"] is not None:
            done.append(t)
        else:
            unresolved += 1
        if "shares" not in t:  # historical single-day summaries
            if t["net_usd"] is not None and t["day"] in by_day:
                by_day[t["day"]] += t["net_usd"]
            missing |= t["net_usd"] is None
            continue
        prior = 0.0
        for day in dates:
            if day < t["day"] or day > days[-1] or (closed and day > closed):
                continue
            if day == closed and t["net_usd"] is None:
                missing = True
            if day == closed and t["net_usd"] is not None:
                value = t["net_usd"]
            else:
                mark = marks.get((t["ticker"], day))
                if mark is None or not 0 < mark < float("inf"):
                    missing = True
                    continue
                value = costs.open_pnl(t, mark, orders=1).net_usd
            if day in by_day:
                by_day[day] += value - prior
            prior = value
    equity = pd.Series(list(by_day.values()), dtype=float).cumsum()
    r = [t["net_r"] for t in done if t["net_r"] is not None]
    return {"signals": sum(len(x["signals"]) for x in sample_rows),
            "opportunities": sum(bool(x["signals"]) for x in sample_rows),
            "trades": len(done), "wins": sum(t["net_usd"] > 0 for t in done),
            "net_usd": round(sum(by_day.values()), 2),
            "net_r": round(sum(r), 2) if r else 0.0,
            "worst_day": round(min(by_day.values()), 2) if by_day else 0.0,
            "drawdown": round(float((equity.cummax().clip(lower=0) - equity).max()), 2) if days else 0.0,
            "missing_marks": missing,
            "unresolved": unresolved,
            "ambiguous": sum(x["ambiguous"] for x in sample_rows),
            "refused_account": sum(bool(t["refused"]) for t in trades if t["day"] in days),
            "refused_entry": sum(bool(x["refused"]) for x in sample_rows),
            "by_day": {d: round(v, 2) for d, v in by_day.items()}}


def _reading(known: bool, delta: list[float]) -> str:
    changed = [d for d in delta if abs(d) > 1e-9]
    if known:
        return "known sample: shows faults, confirms nothing"
    if len(changed) < MIN_DATES:
        return f"collecting: {len(changed)} of {MIN_DATES} changed dates"
    return "pending family comparison"


def _paired_blocks(delta):
    """Two-sided centered circular block bootstrap, including unchanged dates."""
    import numpy as np
    values = np.asarray(delta, dtype=float)
    n = len(values)
    if np.ptp(values) == 0:
        return [float(values[0])] * 2, None
    rng = np.random.default_rng(514)
    starts = rng.integers(n, size=(10000, (n + 4) // 5, 1))
    indices = ((starts + np.arange(5)) % n).reshape(10000, -1)[:, :n]
    draws = values[indices].mean(axis=1)
    mean = values.mean()
    p = (1 + np.count_nonzero(abs(draws - mean) >= abs(mean))) / (len(draws) + 1)
    return np.quantile(draws, [.025, .975]).tolist(), float(p)


def _adjust_family(results, count):
    tests = sorted((r for r in results if r["p"] is not None), key=lambda r: r["p"])
    running = 0.0
    for i, row in enumerate(tests):
        running = max(running, min(1.0, (count - i) * row["p"]))
        row["holm_p"] = running
        row["reading"] = "no measured difference after Holm correction"
        if running < .05 and row["delta_usd"] * row["delta_no_best"] > 0:
            direction = "better" if row["delta_usd"] > 0 else "worse"
            row["reading"] = f"{direction} than parent after Holm correction: review, not a release"
    for row in results:
        if row["reading"] == "pending family comparison":
            row["reading"] = "constant differences, no variance estimate"


def summarize(results: list[dict], links: list, shadows=SHADOWS) -> list[dict]:
    """One entry per shadow and sample. The calendar holds every session that was run, so a
    day without a trade counts as $0 on both sides."""
    rows = [r for x in results for r in x["rows"]]
    trades = [t for x in results for t in x["trades"]]
    days = sorted({r["day"] for r in rows})
    out = []
    for s in shadows:
        mine = {side: [t for t in trades if (t["shadow"], t["side"]) == (s.name, side)]
                for side in ("parent", "shadow")}
        for side in mine.values():
            portfolio(side, links)
        for known in (True, False):
            sample = [d for d in days if (d < s.since) == known]
            if not sample:
                continue
            a, b = (_side([t for t in mine[side] if t["day"] <= sample[-1]],
                          [r for r in rows if (r["shadow"], r["side"]) == (s.name, side)],
                          sample) for side in ("parent", "shadow"))
            delta = [b["by_day"][d] - a["by_day"][d] for d in sample]
            took = {side: {(t["ticker"], t["day"]): t for t in mine[side]
                           if t["day"] in sample and not t["refused"]} for side in mine}
            out.append({
                "shadow": s.name, "parent": s.parent, "change": s.change, "since": s.since,
                "sample": "known" if known else "prospective",
                "from": sample[0], "to": sample[-1], "dates": len(sample),
                "changed_dates": sum(abs(d) > 1e-9 for d in delta),
                "parent_side": a, "shadow_side": b, "delta_usd": round(sum(delta), 2),
                "delta_no_best": round(sum(delta) - max(delta), 2),
                "skipped": [took["parent"][k] for k in sorted(took["parent"].keys() - took["shadow"].keys())],
                "added": [took["shadow"][k] for k in sorted(took["shadow"].keys() - took["parent"].keys())],
                "reading": _reading(known, delta),
                "mean_daily_usd": statistics.mean(delta),
                "daily_ci": None, "p": None, "holm_p": None})
            result = out[-1]
            if a["missing_marks"] or b["missing_marks"]:
                result["reading"] += " · incomplete marks, ranking withheld"
            elif not known and result["changed_dates"] >= MIN_DATES:
                result["daily_ci"], result["p"] = _paired_blocks(delta)
    _adjust_family(out, len(SHADOWS))
    return out


def render(summary: list[dict], context: dict) -> str:
    def side(x: dict) -> str:
        return (f"{x['trades']} trades, {x['wins']} won, {x['net_usd']:+.2f} $, {x['net_r']:+.2f} R, "
                f"worst day {x['worst_day']:+.2f}, drawdown {x['drawdown']:.2f}")

    def money(trades: list[dict]) -> str:
        done = [t["net_usd"] for t in trades if t["net_usd"] is not None]
        return (f"{len(done)} ({sum(x <= 0 for x in done)} losers, {sum(x > 0 for x in done)} "
                f"winners, {sum(done):+.2f} $)")
    lines = ["# Shadow experiments", "",
             f"{', '.join(context['tickers'])} · {context['from']} to {context['to']} · "
             f"engine `{context['engine']}`. Offline only: no bot trades these rules.", ""]
    for x in summary:
        a, b = x["parent_side"], x["shadow_side"]
        lines += [f"## {x['shadow']} ({x['sample']}, {x['dates']} sessions)", "",
                  f"Parent `{x['parent']}`. Only change: {x['change']}. Frozen {x['since']}.", "",
                  f"- Parent: {side(a)}", f"- Shadow: {side(b)}",
                  f"- Difference {x['delta_usd']:+.2f} $ over {x['changed_dates']} changed dates; "
                  f"{x['delta_no_best']:+.2f} $ without the best date",
                  f"- Parent trades it skipped: {money(x['skipped'])}. Trades it added: {money(x['added'])}",
                  f"- Refused at the entry (fee, room or time): {a['refused_entry']} → {b['refused_entry']}"
                  f" ticker-days. Refused by the account: {a['refused_account']} → {b['refused_account']}",
                  f"- Exit unknown: {a['unresolved']} → {b['unresolved']}. Stop and target in one bar "
                  f"(booked as the stop): {a['ambiguous']} → {b['ambiguous']}",
                  f"- Mean daily difference {x['mean_daily_usd']:+.2f} $, "
                  f"95% interval {x['daily_ci']}, Holm p {x['holm_p']}",
                  f"- **{x['reading']}**", ""]
    return "\n".join(lines)


# ── driver ─────────────────────────────────────────────────────────────────── #

@functools.lru_cache(maxsize=1)
def _load(folder: str, ticker: str) -> dict:
    return pickle.loads((Path(folder) / f"{ticker}.pkl").read_bytes())


def _worker(job: tuple) -> dict:
    from stockanalyzer.data.schema import Timeframe
    folder, ticker, day, link = job
    hist = dict(_load(folder, ticker), market_i5=_load(folder, "QQQ")["i5"])
    if link:
        source = _load(folder, link.underlying)
        hist["market_sign"] = link.sign
        hist["ref"] = dict(ticker=link.underlying, leverage=link.leverage,
                           i5=source["i5"], daily=source["daily"][Timeframe.Y1],
                           sector=source.get("sector"))
    return run_day(hist, ticker, day)


def engine_id() -> str:
    """The decision code and this file together: logs of different versions never mix."""
    own = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return hashlib.sha256((replay_scan.engine_fingerprint() + own).encode()).hexdigest()[:16]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="+")
    ap.add_argument("--evaluation-date", help="predeclared last session for the family test")
    ap.add_argument("--owner", help="use the owner’s stored ETF links")
    ap.add_argument("--hist", help="folder of <TICKER>.pkl histories this project wrote")
    ap.add_argument("--from", dest="start", help="first ET day")
    ap.add_argument("--to", dest="end", help="last ET day")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--out", default=str(ROOT / ".local" / "shadows"), help="report folder")
    a = ap.parse_args(argv)
    tickers = [t.upper() for t in a.tickers]
    from scripts.algo_replay_ab import freeze_links
    from stockanalyzer.data.schema import Timeframe
    from stockanalyzer.data.schedule import validate_window
    folder = a.hist
    if not folder:                                  # fetch once, then every process reads it
        folder = str(Path(a.out) / "hist" / f"{pd.Timestamp.now(asof.ET):%Y-%m-%d}")
        Path(folder).mkdir(parents=True, exist_ok=True)
    manifest = freeze_links(tickers, Path(folder), a.owner)
    links = [etf_links.EtfLink(**x["link"]) for x in manifest.values() if x["link"]]
    needed = set(tickers) | {"QQQ"} | {lk.underlying for lk in links}
    for t in sorted(needed):
        file = Path(folder) / f"{t}.pkl"
        if not file.exists():
            if a.hist:
                ap.error(f"missing reference history for {t}")
            file.write_bytes(pickle.dumps(replay.load_history(t)))
    market = _load(folder, "QQQ")
    start = a.start or str(pd.Timestamp(market["days"][1]).date())
    end = a.end or str(pd.Timestamp(market["days"][-1]).date())
    jobs = []
    for t in tickers:
        hist = dict(_load(folder, t), market_i5=market["i5"])
        link = next((lk for lk in links if lk.etf == t), None)
        if link:
            source = _load(folder, link.underlying)
            hist["market_sign"] = link.sign
            hist["ref"] = dict(ticker=link.underlying, leverage=link.leverage,
                               i5=source["i5"], daily=source["daily"][Timeframe.Y1],
                               sector=source.get("sector"))
        days = validate_window(hist, start, end)
        jobs.extend((folder, t, d, link) for d in days)
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        played = list(pool.map(_worker, jobs))
    results = [merge([p for j, p in zip(jobs, played) if j[1] == t]) for t in tickers]
    days = sorted({r["day"] for x in results for r in x["rows"]})
    if not days:
        ap.error("no sessions in that range")
    context = {"fund_links": manifest, "tickers": tickers, "from": days[0], "to": days[-1], "engine": engine_id()}
    summary = summarize(results, links)
    context["evaluation_date"] = a.evaluation_date
    if a.evaluation_date != days[-1]:
        for row in summary:
            if row["sample"] == "prospective" and row["changed_dates"] >= MIN_DATES:
                row["reading"] = "exploratory only, awaiting the declared evaluation date"
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{days[0]}_{days[-1]}_{context['engine']}"
    (out / f"{stem}.json").write_text(json.dumps({**context, "summary": summary}, default=str,
                                                 indent=1), encoding="utf-8")
    report = render(summary, context)
    (out / f"{stem}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
