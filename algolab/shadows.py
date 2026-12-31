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

A verdict comes only from a registered ``Design``: which one or two shadows, on which tickers,
from which session to which, how many changed dates it needs and which daily difference
matters, all written down before the first of its sessions. It is read once, on its last
session. Any other run of this file is exploratory and says so. A design is never edited: a
change is a new one, and the old one stays in ``DESIGNS`` as the audit trail.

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
from dataclasses import asdict, dataclass, replace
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
from stockanalyzer.data.schedule import calendar, session_end, settles  # noqa: E402
from stockanalyzer.db import sandbox  # noqa: E402
from stockanalyzer.explain.swing import SOFT_VETOES  # noqa: E402
from stockanalyzer.setups import orb, reversal  # noqa: E402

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


# ── the registered evaluations ─────────────────────────────────────────────── #

@dataclass(frozen=True)
class Design:
    version: str
    shadows: tuple[str, ...]            # the family: Holm corrects over all of them
    universe: tuple[str, ...]
    links: tuple[tuple[str, str, float], ...]     # (fund, underlying, signed leverage)
    start: str                          # first and last session, YYYY-MM-DD
    end: str
    min_changed: int                    # dates on which the two sides differ
    effect_usd: float                   # smallest mean difference per session worth a change
    status: str                         # "active" | why it never gave a verdict

    @property
    def id(self) -> str:
        """Its content. ``tests/test_shadows.py`` pins the id of every design."""
        fixed = {k: v for k, v in asdict(self).items() if k != "status"}
        return hashlib.sha256(json.dumps(fixed, sort_keys=True).encode()).hexdigest()[:12]


_FUNDS = (("NBIZ", "NBIS", -2.0), ("SNDQ", "SNDK", -2.0), ("SNXX", "SNDK", 2.0))
_SIX = (*_FUNDS, ("ANTC", "ANT", 2.0), ("ANTQ", "ANT", -2.0), ("SOXL", "SOXX", 3.0))
DESIGNS = (
    Design("2026-12-29.1", tuple(s.name for s in SHADOWS), ("SNXX", "SNDQ", "NBIZ"), _FUNDS,
           "2026-12-29", "unset", 30, 0.0,
           "superseded before any verdict: it had no last session, and five comparisons at 5 to "
           "11 changed dates in 37 sessions would have taken most of a year"),
    # Chosen for how often they differ from their parent (6 and 9 of the 20 sessions before
    # 2026-12-24), never for what they earned there: a comparison that rarely differs can't
    # be decided in six months. With that spread it finds an edge of $8 and $5 a session at
    # least 85% of the time.
    Design("2026-12-30.1", ("shadow-gap-clock-volume", "shadow-rev-strong-volstop"),
           ("SNXX", "SNDQ", "NBIZ", "ANTC", "ANTQ", "SOXL"), _SIX,
           "2027-01-04", "2027-06-30", 30, 1.0, "active"),
)


def active_design() -> Design:
    (design,) = (d for d in DESIGNS if d.status == "active")
    return design


def sessions_between(start: str, end: str) -> set[str]:
    return {f"{d:%Y-%m-%d}" for d in calendar().sessions_in_range(start, end)}


def exploratory(shadow: Shadow) -> bool:
    """Does its live parent act on an unfinished bar, so that this replay compares two bots
    nobody runs? No result here can then promote the shadow, whatever its design says."""
    from scripts.algo_economics import FORMING_BAR_BOTS
    return shadow.parent.startswith(FORMING_BAR_BOTS)


def off_design(design: Design, tickers: list[str], links: list) -> str:
    """Why this run is not the registered one, or an empty string."""
    if sorted(tickers) != sorted(design.universe):
        return f"tickers differ from the design's {', '.join(design.universe)}"
    mine = sorted((lk.etf, lk.underlying, float(lk.leverage)) for lk in links)
    return "" if mine == sorted(design.links) else "fund links differ from the design's"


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
    """A book row as an order with a life: placed, perhaps filled, perhaps closed.
    ``status`` keeps the four ends apart: ``closed`` and ``open`` were filled; ``cancelled``
    and ``pending`` never were, so they have no entry time, no size at risk and no result.
    A pending order gives its cash back when its horizon ends."""
    filled = row.get("activated_ts")
    status = row["status"]
    if status == "closed" and row.get("close_reason") == "cancelled":
        status, filled = "cancelled", None
    pnl = costs.booked_pnl(row) if status == "closed" else None
    stamp = pd.Timestamp(filled or row["opened_ts"], unit="s", tz="UTC").tz_convert(asof.ET)
    ended = row.get("closed_ts") if status == "cancelled" else (
        session_end(row["opened_ts"], row.get("horizon_days") or 1) if status == "pending" else None)
    return {"shadow": name, "side": side, "ticker": row["ticker"], "day": f"{stamp:%Y-%m-%d}",
            "in": f"{stamp:%H:%M}", "status": status, "placed_ts": row["opened_ts"],
            "in_ts": filled, "out_ts": row.get("closed_ts") if filled else None, "end_ts": ended,
            "entry": row["entry"], "stop": row["init_stop"], "target": row["target"],
            "exit": row.get("exit_price") if filled else None,
            "why": row.get("close_reason") or row["status"],
            "shares": row["shares"], "fee_usd": row["fee_usd"], "managed": bool(row.get("managed")),
            "drag_per_share": costs.drag_per_share(row),
            "stake": row["entry"] * row["shares"] if filled else row["stake"],
            "net_usd": None if pnl is None else pnl.net_usd,
            "net_r": None if pnl is None else pnl.net_r}


def _day_of(ts: float) -> str:
    return f"{pd.Timestamp(ts, unit='s', tz='UTC').tz_convert(asof.ET):%Y-%m-%d}"


def as_of(trades: list[dict], cutoff: str) -> list[dict]:
    """The trades as they stood after the session ``cutoff``: later orders are gone, and a
    fill, exit or cancellation that came later has not happened yet. A report built from
    these can't change when the days after it do."""
    out = []
    for t in trades:
        if _day_of(t["placed_ts"]) > cutoff:
            continue
        if t["in_ts"] is not None and _day_of(t["in_ts"]) > cutoff:
            t = {**t, "status": "pending", "in_ts": None, "out_ts": None, "exit": None,
                 "why": "pending", "net_usd": None, "net_r": None, "day": _day_of(t["placed_ts"])}
        elif t["out_ts"] is not None and _day_of(t["out_ts"]) > cutoff:
            t = {**t, "status": "open", "out_ts": None, "exit": None, "why": "open",
                 "net_usd": None, "net_r": None}
        elif t["status"] == "cancelled" and _day_of(t["end_ts"]) > cutoff:
            t = {**t, "status": "pending", "why": "pending"}
        if t["status"] == "pending" and t["end_ts"] is not None and _day_of(t["end_ts"]) > cutoff:
            t = {**t, "end_ts": None}
        out.append(dict(t))
    return out


# ── what one account could have held ───────────────────────────────────────── #

def portfolio(trades: list[dict], links: list, cash: float = ACCOUNT_USD) -> None:
    """Set ``refused`` on each order of ONE side that a single cash account would not have
    taken (``scripts.algo_economics.allocate``): the symbol or its underlying already held,
    or not enough settled cash. Walked in event order; an exit nobody knows holds its cash."""
    from scripts.algo_economics import allocate
    allocate(trades, links, cash, etf_links.related_held, settles)


# ── the report ─────────────────────────────────────────────────────────────── #

def _side(trades: list[dict], rows: list[dict], days: list[str]) -> dict:
    """One side over the sessions ``days``. ``trades`` are ``as_of`` the last of them."""
    kept = [t for t in trades if not t["refused"]]
    filled = [t for t in kept if t["in_ts"] is not None]
    sample_rows = [r for r in rows if r["day"] in days]
    done, unresolved = [], 0
    by_day = dict.fromkeys(days, 0.0)
    marks = {(r["ticker"], r["day"]): r.get("mark") for r in rows}
    dates = sorted({r["day"] for r in rows if r["day"] <= days[-1]})
    missing = any(not r["complete"] for r in sample_rows)
    for t in filled:
        closed = None if t["out_ts"] is None else _day_of(t["out_ts"])
        if closed and closed < days[0]:
            continue
        if closed and t["net_usd"] is not None:
            done.append(t)
        else:
            unresolved += 1
        prior = 0.0
        for day in dates:
            if day < t["day"] or (closed and day > closed):
                continue
            if day == closed:
                value = t["net_usd"]
                if value is None:
                    missing = True
                    continue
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
            "pending": sum(t["status"] == "pending" for t in kept),
            "cancelled": sum(t["status"] == "cancelled" and t["day"] in days for t in kept),
            "ambiguous": sum(x["ambiguous"] for x in sample_rows),
            "refused_account": sum(bool(t["refused"]) for t in trades if t["day"] in days),
            "refused_entry": sum(bool(x["refused"]) for x in sample_rows),
            "by_day": {d: round(v, 2) for d, v in by_day.items()}}


def decide(delta: list[float], design: Design, tests: int = 0) -> dict:
    """The reading of ONE registered comparison from its paired daily differences, before the
    family correction. The whole procedure is measured in ``algolab/calibrate.py``.

    ``ineligible`` until ``design.min_changed`` dates differ: a short comparison is
    inconclusive, not a draw. ``p`` is None then."""
    from scripts.algo_economics import paired_test
    changed = sum(abs(d) > 1e-9 for d in delta)
    out = {"daily_ci": None, "p": None, "holm_p": None,
           "mean_daily_usd": statistics.mean(delta) if delta else 0.0,
           "delta_no_best": sum(delta) - max(delta, default=0.0)}
    if changed < design.min_changed:
        return {**out, "reading": f"inconclusive: {changed} of the {design.min_changed} changed dates "
                                  "the design asks for. Not eligible for promotion"}
    found = paired_test(delta)
    if found is None:
        return {**out, "reading": "inconclusive: too few sessions, or no spread to measure. "
                                  "Not eligible for promotion"}
    return {**out, "daily_ci": found[0], "p": found[1], "reading": PENDING}


PENDING = "pending family comparison"


def judge_family(results: list[dict], design: Design) -> None:
    """Holm's correction over every comparison the design registered, decided or not, and the
    material effect it declared."""
    from scripts.algo_economics import holm
    tests = [r for r in results if r["reading"] == PENDING]
    for row, adjusted in zip(tests, holm([r["p"] for r in tests], len(design.shadows))):
        row["holm_p"], mean = adjusted, row["mean_daily_usd"]
        if adjusted >= .05:
            row["reading"] = "no measured difference after Holm correction. Not eligible for promotion"
        elif mean < 0:
            row["reading"] = "worse than parent after Holm correction: drop it"
        elif mean < design.effect_usd:
            row["reading"] = (f"better, but under the {design.effect_usd:g} $ a session the design "
                              "calls material. Not eligible for promotion")
        elif row["delta_no_best"] <= 0:
            row["reading"] = "better only because of one date. Not eligible for promotion"
        else:
            row["reading"] = "better than parent after Holm correction: eligible for review, not a release"
            row["promotes"] = True


def summarize(results: list[dict], links: list, shadows=SHADOWS, design: Design | None = None) -> list[dict]:
    """One entry per shadow and sample. The calendar holds every session that was run, so a
    day without a trade counts as $0 on both sides. Each sample is built from the trades as
    they stood at its last session.

    ``known``: sessions before the rule, or the design that registers it, was frozen. They
    show faults and confirm nothing. ``prospective``: the rest. Only the registered ``design``, run to its own last session,
    gets a verdict; without it, or for a shadow outside it, the sample is exploratory.
    ``after``: sessions past a design's last one, shown apart so that none disappears.

    ``promotes`` is True only for a verdict that found the shadow better."""
    rows = [r for x in results for r in x["rows"]]
    trades = [t for x in results for t in x["trades"]]
    days = sorted({r["day"] for r in rows})
    out = []
    for s in shadows:
        registered = design is not None and s.name in design.shadows
        first, last = (design.start, design.end) if registered else (s.since, "9999")
        for name, sample in (("known", [d for d in days if d < first]),
                             ("prospective", [d for d in days if first <= d <= last]),
                             ("after", [d for d in days if d > last])):
            if not sample:
                continue
            mine = {side: as_of([t for t in trades if (t["shadow"], t["side"]) == (s.name, side)],
                                sample[-1]) for side in ("parent", "shadow")}
            for side in mine.values():
                portfolio(side, links)
            a, b = (_side(mine[side], [r for r in rows if (r["shadow"], r["side"]) == (s.name, side)],
                          sample) for side in ("parent", "shadow"))
            delta = [b["by_day"][d] - a["by_day"][d] for d in sample]
            took = {side: {(t["ticker"], t["day"]): t for t in mine[side]
                           if t["day"] in sample and not t["refused"] and t["in_ts"] is not None}
                    for side in mine}
            result = {
                "shadow": s.name, "parent": s.parent, "change": s.change, "since": s.since,
                "sample": name, "from": sample[0], "to": sample[-1], "dates": len(sample),
                "changed_dates": sum(abs(d) > 1e-9 for d in delta),
                "parent_side": a, "shadow_side": b, "delta_usd": round(sum(delta), 2),
                "delta_no_best": round(sum(delta) - max(delta), 2),
                "skipped": [took["parent"][k] for k in sorted(took["parent"].keys() - took["shadow"].keys())],
                "added": [took["shadow"][k] for k in sorted(took["shadow"].keys() - took["parent"].keys())],
                "mean_daily_usd": statistics.mean(delta), "daily_ci": None, "p": None, "holm_p": None,
                "promotes": False}
            out.append(result)
            if name == "known":
                result["reading"] = "known sample: shows faults, confirms nothing"
            elif name == "after":
                result["reading"] = f"exploratory: after the design's last session {last}, no verdict"
            elif not registered:
                result["reading"] = "exploratory: not in the registered design, no verdict"
            elif exploratory(s):
                # Preserve the registration and Holm denominator. Neither parent
                # has demonstrated execution parity with the five-minute replay.
                result["reading"] = ("exploratory: live parent reads an unfinished bar. "
                                     "No promotion verdict from this replay")
            elif days[-1] < design.end:
                result["reading"] = (f"collecting: {result['changed_dates']} of {design.min_changed} changed "
                                     f"dates. One verdict, on {design.end}")
            elif gone := sessions_between(first, last) - set(sample):
                result["reading"] = f"inconclusive: {len(gone)} sessions missing. Not eligible for promotion"
            elif a["missing_marks"] or b["missing_marks"]:
                result["reading"] = "inconclusive: incomplete marks. Not eligible for promotion"
            else:
                result |= decide(delta, design)
    if design is not None:
        judge_family(out, design)
    return out


# Gap and reversal bots buy inside a bar when live; both sides here wait for the bar to finish.
NOT_LIVE = ("**Exploratory: does not carry over to the live bot.** Live, the parent buys inside a 5-minute "
            "bar. In December 1 of 16 reversal trades and 0 of 4 gap trades were the replay's "
            "(docs/replay-parity.md). This compares two bots nobody runs and can promote neither.")


def render(summary: list[dict], context: dict) -> str:
    unlike = {s.name for s in SHADOWS if exploratory(s)}

    def side(x: dict) -> str:
        return (f"{x['trades']} trades, {x['wins']} won, {x['net_usd']:+.2f} $, {x['net_r']:+.2f} R, "
                f"worst day {x['worst_day']:+.2f}, drawdown {x['drawdown']:.2f}")

    def money(trades: list[dict]) -> str:
        done = [t["net_usd"] for t in trades if t["net_usd"] is not None]
        held = len(trades) - len(done)
        return (f"{len(done)} ({sum(x <= 0 for x in done)} losers, {sum(x > 0 for x in done)} "
                f"winners, {sum(done):+.2f} $" + (f", {held} still open then)" if held else ")"))
    lines = ["# Shadow experiments", "",
             f"{', '.join(context['tickers'])} · {context['from']} to {context['to']} · "
             f"engine `{context['engine']}` · manifest `{context.get('manifest', '-')}`. "
             "Offline only: no bot trades these rules.", ""]
    if context.get("design"):
        lines += [context["design"], ""]
    lines += [f"- Left out: {line}" for line in context.get("input_problems", [])] + [""]
    for x in summary:
        a, b = x["parent_side"], x["shadow_side"]
        lines += [f"## {x['shadow']} ({x['sample']}, {x['dates']} sessions)", "",
                  f"Parent `{x['parent']}`. Only change: {x['change']}. Frozen {x['since']}.", "",
                  *([NOT_LIVE, ""] if x["shadow"] in unlike else []),
                  f"- Parent: {side(a)}", f"- Shadow: {side(b)}",
                  f"- Difference {x['delta_usd']:+.2f} $ over {x['changed_dates']} changed dates; "
                  f"{x['delta_no_best']:+.2f} $ without the best date",
                  f"- Parent trades it skipped: {money(x['skipped'])}. Trades it added: {money(x['added'])}",
                  f"- Refused at the entry (fee, room or time): {a['refused_entry']} → {b['refused_entry']}"
                  f" ticker-days. Refused by the account: {a['refused_account']} → {b['refused_account']}",
                  f"- Orders never filled: {a['cancelled']} → {b['cancelled']} cancelled, "
                  f"{a['pending']} → {b['pending']} still waiting. They have no result",
                  f"- Exit unknown: {a['unresolved']} → {b['unresolved']}. Stop and target in one bar "
                  f"(booked as the stop): {a['ambiguous']} → {b['ambiguous']}",
                  f"- Mean daily difference {x['mean_daily_usd']:+.2f} $, "
                  f"95% interval {x['daily_ci']}, Holm p {x['holm_p']}",
                  f"- **{x['reading']}**", ""]
    return "\n".join(lines)


# ── driver ─────────────────────────────────────────────────────────────────── #

@functools.lru_cache(maxsize=1)
def _manifest(path: str) -> dict:
    from scripts.algo_replay_ab import read_manifest
    return read_manifest(Path(path))


@functools.lru_cache(maxsize=4)
def _frozen(folder: str, ticker: str, path: str) -> dict:
    from scripts.algo_replay_ab import frozen_bars
    return pickle.loads(frozen_bars(Path(folder), ticker, _manifest(path)))


def _worker(job: tuple) -> dict:
    from scripts.algo_replay_ab import with_context
    folder, path, ticker, day = job
    hist = with_context(_frozen(folder, ticker, path), ticker, _manifest(path),
                        lambda t: _frozen(folder, t, path))
    return run_day(hist, ticker, day)


def engine_id() -> str:
    """The decision code and this file together: logs of different versions never mix."""
    own = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return hashlib.sha256((replay_scan.engine_fingerprint() + own).encode()).hexdigest()[:16]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="*", help="default: the active design's")
    ap.add_argument("--owner", help="use the owner’s stored ETF links")
    ap.add_argument("--hist", help="folder of <TICKER>.pkl histories this project wrote")
    ap.add_argument("--from", dest="start", help="first ET day")
    ap.add_argument("--to", dest="end", help="last ET day")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--out", default=str(ROOT / ".local" / "shadows"), help="report folder")
    a = ap.parse_args(argv)
    from scripts import algo_replay_ab as ab
    design = active_design()
    tickers = [t.upper() for t in a.tickers] or list(design.universe)
    folder = a.hist
    if not folder:                                  # fetch once, then every process reads it
        folder = str(Path(a.out) / "hist" / f"{pd.Timestamp.now(asof.ET):%Y-%m-%d}")
        Path(folder).mkdir(parents=True, exist_ok=True)
    found = ab.freeze_links(tickers, Path(folder), a.owner)
    links = [etf_links.EtfLink(**x["link"]) for x in found.values() if x["link"]]
    for t in sorted(set(tickers) | {ab.MARKET} | {lk.underlying for lk in links}):
        file = Path(folder) / f"{t}.pkl"
        if not file.exists():
            if a.hist:
                ap.error(f"missing reference history for {t}")
            file.write_bytes(pickle.dumps(replay.load_history(t)))
    market = pickle.loads((Path(folder) / f"{ab.MARKET}.pkl").read_bytes())["days"]
    manifest = {"version": 1, "market": ab.MARKET, "universe": tickers, "links": found,
                "owner": a.owner and hashlib.sha256(a.owner.encode()).hexdigest()[:12],
                "engine": engine_id(), "design": design.id, "cash": ACCOUNT_USD}
    ab.freeze_inputs(manifest, Path(folder), a.start or str(pd.Timestamp(market[1]).date()),
                     a.end or str(pd.Timestamp(market[-1]).date()))
    out = Path(a.out)
    path = ab.write_manifest(manifest, out)
    jobs = [(folder, str(path), t, d) for t in tickers for d in ab.usable_days(manifest, t)]
    if not jobs:
        ap.error("no usable sessions in that range: " + " | ".join(ab.input_problems(manifest)))
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        played = list(pool.map(_worker, jobs))
    results = [merge([p for j, p in zip(jobs, played) if j[2] == t]) for t in tickers]
    days = manifest["sessions"]
    why = off_design(design, tickers, links)
    if not why and days[0] > design.start:
        why = f"it starts after the design's first session {design.start}"
    summary = summarize(results, links, design=None if why else design)
    note = (f"Registered design {design.version} (`{design.id}`): {', '.join(design.shadows)} on "
            f"{', '.join(design.universe)}, {design.start} to {design.end}, at least {design.min_changed} "
            f"changed dates and {design.effect_usd:g} $ a session.")
    if all(exploratory(s) for s in SHADOWS if s.name in design.shadows):
        note += " **It can give no verdict:** every parent in it acts on an unfinished bar when live."
    context = {"fund_links": found, "tickers": tickers, "from": days[0], "to": days[-1],
               "engine": manifest["engine"], "manifest": path.stem, "input_problems": ab.input_problems(manifest),
               "design": note + (f" This run is exploratory: {why}." if why else "")}
    stem = f"{design.version}_{days[0]}_{days[-1]}_{path.stem.removeprefix('manifest-')}"
    (out / f"{stem}.json").write_text(json.dumps({**context, "summary": summary}, default=str,
                                                 indent=1), encoding="utf-8")
    report = render(summary, context)
    (out / f"{stem}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
