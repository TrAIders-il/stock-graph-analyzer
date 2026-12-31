"""Intraday day-trade backtest — why did / didn't a setup execute on a given day.

Unlike ``backtest.py`` (swing, daily bars, 10-day horizon), this replays a single
trading day **bar by bar** on 5-minute data and, at each bar, reconstructs the
exact live radar decision AS OF that moment (no lookahead) to answer: for the
breakout / gap-and-go / volume setups, did it fire — and if not, **which gate
blocked it**.

Fidelity notes (parity with the live radar):
- The live 1D frame is the 5-min bars of the last two trading days, so each as-of slice is
  yesterday's session and today's up to the bar (`_asof_intraday`).
- The swing guards (`overext`/`leg_spent`, "no chase", ADX, Bollinger) read the
  DAILY frame, whose last bar live is *today's partial bar*. We rebuild that partial
  bar from the session so far (`_asof_daily`) — this is what makes a +8% gap trip the
  2σ Bollinger veto, so the diagnosis is faithful.
- The Gap-and-Go decision reuses `setups.orb` verbatim (same code as the app).

Run:
  .venv\\Scripts\\python.exe daytrade_backtest.py INTC AMD [--date YYYY-MM-DD]
  .venv\\Scripts\\python.exe daytrade_backtest.py INTC AMD --variants
  ...add --verbose for the full per-bar gate + score dump.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from stockanalyzer import costs, replay
from stockanalyzer.analysis import asof
from stockanalyzer.setups import orb, reversal
from stockanalyzer.analysis.daycard import build_day_card
from stockanalyzer.analysis.indicators import relative_volume
from stockanalyzer.data.market_session import regular_bars
from stockanalyzer.data.providers import get_provider
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.explain.swing import build_swing_plan
from stockanalyzer.explain.usecase import UseCase
from stockanalyzer.strategy import SwingPace
from stockanalyzer.verdict.aggregate import build_verdict

_ET = asof.ET
_REG_START, _OR_END, _REG_END = asof.REG_START, asof.OR_END, asof.REG_END

# The as-of reconstruction and the plan/judging helpers live in `analysis.asof` and
# `stockanalyzer.replay`, so this CLI, the live radar and the interactive replay all
# run the *same* no-lookahead code — no drift (see algolab/LEARNINGS.md).
_naive_dates = asof.naive_dates
_trading_days = asof.trading_days
_asof_intraday = asof.asof_intraday
_day_bars = asof.day_bars
_session_upto = asof.session_upto
_asof_daily = asof.asof_daily
_asof_reports = asof.asof_reports
_decision_rep = asof.decision_rep
_higher_trend = asof.higher_trend

_yf_intraday = replay.yf_intraday
_swing_block = replay.swing_block
_contradiction = replay.contradiction
_score_breakdown = replay.score_breakdown
_judge_intraday = replay.judge_intraday


# --------------------------------------------------------------------------- #
# Per-bar diagnosis.
# --------------------------------------------------------------------------- #
@dataclass
class BarTrace:
    t: str
    price: float
    setup: str
    kind: str
    go: bool
    score: int
    rr: float
    block: str                       # binding swing gate (plain English)
    gap_fired: bool
    gap_reason: str
    gap_in_window: bool = False
    gap_broke: bool = False
    rvol: float | None = None
    contradiction: str | None = None  # momentum setup vetoed by a mean-reversion gate
    lost: list[tuple[str, int]] = field(default_factory=list)   # (check, weight) failed
    earned: int = 0
    denom: int = 0


def _eval_bar(reports, orange, price, t) -> BarTrace | None:
    dec = _decision_rep(reports)
    if dec is None:
        return None
    inv = round((build_verdict(reports).score + 1) / 2 * 100)
    plan = build_swing_plan(dec, UseCase.BUY, SwingPace.FAST, price_override=price,
                            all_reports=reports, context={"investor_pct": inv})
    if plan is None:
        return None
    gap = orb.gap_and_go_signal(orange, reports.get(Timeframe.D1).df if reports.get(Timeframe.D1) else None,
                                price, asof.decision_at(t))
    earned, denom, lost = _score_breakdown(plan)
    return BarTrace(
        t=t.strftime("%H:%M"), price=round(price, 2), setup=plan.setup,
        kind=plan.kind, go=plan.go, score=plan.score, rr=plan.rr,
        block=_swing_block(plan), gap_fired=gap.fired, gap_reason=gap.reason,
        gap_in_window=gap.in_window, gap_broke=gap.broke_or_high, rvol=gap.rvol,
        contradiction=_contradiction(plan), lost=lost, earned=earned, denom=denom)


# --------------------------------------------------------------------------- #
# One ticker-day.
# --------------------------------------------------------------------------- #
def run_day(ticker: str, intraday5, intraday30, daily, day, verbose: bool) -> list[BarTrace]:
    daily = replay.daily_for_day(daily, day)        # same daily view the replay sees
    m1 = daily.get(Timeframe.M1)
    prior = m1[m1.index.normalize() < day] if m1 is not None else None
    prev_close = float(prior["close"].iloc[-1]) if prior is not None and len(prior) else None

    sess_full = regular_bars(_day_bars(intraday5, day))
    if sess_full.empty:
        print(f"  {ticker}: no regular-session bars for {day.date()}")
        return []

    # Opening range (fixed once 09:45 passes).
    or_slice = _asof_intraday(intraday5, sess_full.index[-1], days=2)
    orange = orb.opening_range(or_slice, prev_close, day.replace(hour=10))
    gap_txt = (f"gap {orange.gap_pct * 100:+.1f}% (open ${orange.open:.2f} vs prev "
               f"${prev_close:.2f}) · OR ${orange.low:.2f}–${orange.high:.2f}"
               if orange else "opening range unavailable")
    print(f"\n=== {ticker} — {day.date()} — {gap_txt} ===")

    traces: list[BarTrace] = []
    # Replay 09:45 → 15:55.
    bars = sess_full[sess_full.index.time >= pd.Timestamp(_OR_END).time()]
    for t, row in bars.iterrows():
        price = float(row["close"])
        reports = _asof_reports(intraday5, intraday30, daily, day, t)
        tr = _eval_bar(reports, orange, price, t)
        if tr is not None:
            traces.append(tr)
    _print_day_summary(ticker, orange, traces, verbose)
    return traces


def _print_day_summary(ticker, orange, traces, verbose):
    if not traces:
        print("  (no evaluable bars)")
        return
    go = [t for t in traces if t.go]
    gap = [t for t in traces if t.gap_fired]
    contra = [t for t in traces if t.contradiction]

    # Per-setup verdicts.
    print("  SWING GO:", f"fired {len(go)}/{len(traces)} bars"
          if go else f"never fired — binding gate: {_top(traces, 'block')}")
    if gap:
        g0 = gap[0]
        print(f"  GAP-AND-GO: FIRED at {g0.t} — {g0.gap_reason}")
    else:
        # Why not? show the ORB reason distribution.
        print(f"  GAP-AND-GO: never fired — {_gap_reason_summary(orange, traces)}")
    if contra:
        print(f"  ⚠ CONTRADICTION: {contra[0].contradiction} "
              f"(on {len(contra)}/{len(traces)} bars)")

    # Peak-score bar: the day's best case + its score breakdown (the "40%" dump).
    best = max(traces, key=lambda t: t.score)
    print(f"  peak score {best.score}% at {best.t} (setup: {best.setup}, kind: {best.kind})")
    print(f"    score = {best.earned}/{best.denom} weighted pts. Top weight LOST:")
    for name, w in best.lost[:6]:
        print(f"      −{w:>2}  {name}")

    if verbose:
        print("  per-bar trace:")
        hdr = f"    {'t':<6}{'px':>8} {'setup':<26}{'kind':<13}{'go':<3}{'score':>5}  gap  block"
        print(hdr)
        for t in traces:
            print(f"    {t.t:<6}{t.price:>8.2f} {t.setup[:25]:<26}{t.kind:<13}"
                  f"{('Y' if t.go else '-'):<3}{t.score:>4}%  "
                  f"{('Y' if t.gap_fired else '-'):<4} {t.block[:46]}")


def _top(traces, attr) -> str:
    from collections import Counter
    c = Counter(getattr(t, attr) for t in traces)
    name, n = c.most_common(1)[0]
    return f"{name} ({n}/{len(traces)} bars)"


def _gap_reason_summary(orange, traces) -> str:
    if orange is None:
        return "no opening range"
    if not orange.gap_up:
        return f"gap {(orange.gap_pct or 0) * 100:+.1f}% < 2% threshold"
    inwin = [t for t in traces if t.gap_in_window]
    if not inwin:
        return "no bars inside the 09:45-11:30 window"
    broke = [t for t in inwin if t.gap_broke]
    if not broke:
        hi = max(t.price for t in inwin)
        return (f"price never broke OR-high ${orange.high:.2f} in the window "
                f"(best in-window close ${hi:.2f})")
    b0 = broke[0]
    return (f"broke OR-high at {b0.t} but rvol {(b0.rvol or 0):.1f}x < "
            f"{orb.MIN_BREAKOUT_RVOL:g}x (no volume confirmation)")


# --------------------------------------------------------------------------- #
# Relaxed day-trade bot variants (counterfactual ranges, HARD R:R).
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Variant:
    name: str
    rr_floor: float           # HARD — target is set at exactly this R
    gap_min: float
    rvol_min: float
    orb_window_end: str       # "HH:MM" ET
    bollinger_bypass_min: int
    no_chase_bypass: bool


def _default_variants() -> list[Variant]:
    out = [Variant("baseline (live ORB)", 2.0, 0.02, 1.5, "11:30", 0, False)]
    for rr in (1.5, 2.0, 2.5):
        for rvol in (1.5, 1.2, 1.0):
            for gap in (0.02, 0.015):
                out.append(Variant(
                    f"rr≥{rr} rvol≥{rvol} gap≥{gap*100:.1f}%", rr, gap, rvol,
                    "12:30", 45, True))
    return out


def _variant_trade(v: Variant, intraday5, prev_close, day) -> dict | None:
    """Independent relaxed day-trade bot: enter on the first ORB-high break that
    meets the (relaxed) entry conditions; target set at the HARD rr_floor; stop at
    OR-low. Judge over the rest of the day."""
    sess = regular_bars(_day_bars(intraday5, day))
    if sess.empty or prev_close is None:
        return None
    or_win = sess.between_time(_REG_START, _OR_END, inclusive="left")
    if list(or_win.index.strftime("%H:%M")) != ["09:30", "09:35", "09:40"]:
        return None
    or_high, or_low = float(or_win["high"].max()), float(or_win["low"].min())
    day_open = float(sess["open"].iloc[0])
    gap = day_open / prev_close - 1
    if gap < v.gap_min:
        return None
    window = sess[(sess.index.time >= pd.Timestamp(_OR_END).time())
                  & (sess.index.time <= pd.Timestamp(v.orb_window_end).time())]
    for t, row in window.iterrows():
        if float(row["close"]) < or_high:           # not broken out yet (close basis, like live)
            continue
        rvol = relative_volume(_asof_intraday(intraday5, t, days=2))   # 2-day frame, like live
        if rvol is not None and rvol < v.rvol_min:
            continue
        rest = sess[sess.index > t]
        if rest.empty or rest.index[0] != t + pd.Timedelta(minutes=5):
            continue
        entry = float(rest.open.iloc[0])
        stop = round(or_low * (1 - orb.ORB_STOP_BUFFER), 4)
        if stop >= entry:
            return None
        planned = float(row["close"])
        target = round(planned + v.rr_floor * (planned - stop), 4)
        if not costs.entry_check(entry, stop, target).ok:
            continue
        status, r = _judge_intraday(rest, entry, stop, target, v.rr_floor)
        r = costs.net_r(entry, stop, r)
        return {"t": rest.index[0].strftime("%H:%M"), "entry": entry, "stop": stop,
                "target": target, "rr": (target - entry) / (entry - stop), "status": status,
                "r": r, "rvol": rvol}
    return None


def run_variants(tickers, per_ticker_data) -> None:
    print("\n" + "=" * 74)
    print("RELAXED DAY-TRADE VARIANTS — hard R:R, relaxed entry (counterfactual)")
    print("=" * 74)
    variants = _default_variants()
    hdr = f"{'variant':<34}{'fires':>6}{'wins':>6}{'WR':>6}{'expR':>7}"
    print(hdr + "   INTC/AMD detail")
    print("-" * len(hdr))
    for v in variants:
        trades = []
        detail = []
        for tk in tickers:
            d = per_ticker_data[tk]
            for day in d["days"]:
                tr = _variant_trade(v, d["i5"], d["prev_close"].get(day), day)
                if tr:
                    trades.append(tr)
                    detail.append(f"{tk} {tr['status']} {tr['r']:+.1f}R")
        done = [t for t in trades if t["status"] in ("target", "stop", "eod")]
        wins = [t for t in done if t["r"] > 0]
        wr = f"{len(wins)/len(done)*100:.0f}%" if done else "n/a"
        exp = f"{np.mean([t['r'] for t in done]):+.2f}" if done else "n/a"
        print(f"{v.name:<34}{len(trades):>6}{len(wins):>6}{wr:>6}{exp:>7}   "
              + " · ".join(detail[:4]))
    print("\nEntry = next open after ORB break; stop = OR-low; target set at the HARD rr_floor. "
          "'baseline' = the current live ORB (rr 2, rvol 1.5, gap 2%, 11:30 cutoff).")


# --------------------------------------------------------------------------- #
# Reversal-at-support variants — same pure engine the live radar calls.
# --------------------------------------------------------------------------- #
def _reversal_contexts(i5, i30, daily, prev_close, day):
    """Per-bar (t, price, card, higher_trend, intraday_df) for bars sitting in a
    candidate reversal zone (near the running session low). The heavy as-of
    reconstruction runs once per day; every variant then reuses these contexts."""
    daily = replay.daily_for_day(daily, day)
    sess = regular_bars(_day_bars(i5, day))
    if sess.empty:
        return sess, []
    or_end = pd.Timestamp(_OR_END).time()
    ctx: list[tuple] = []
    run_low = None
    for t, row in sess.iterrows():
        low = float(row["low"])
        run_low = low if run_low is None else min(run_low, low)
        if t.time() < or_end or run_low <= 0:
            continue
        price = float(row["close"])
        if price > run_low * 1.02:                 # cheap pre-filter: near the low only
            continue
        reports = _asof_reports(i5, i30, daily, day, t)
        card = build_day_card(reports, price)
        if card is None:
            continue
        d1 = reports.get(Timeframe.D1)
        ctx.append((t, price, card, _higher_trend(reports),
                    d1.df if d1 is not None else None))
    return sess, ctx


def _reversal_trade(cfg, sess, contexts, prev_close) -> dict | None:
    """First bar where ``cfg`` fires wins; judge over the rest of the session."""
    for t, price, card, htrend, idf in contexts:
        dec = reversal.reversal_signal(card, idf, price, htrend, prev_close,
                                       asof.decision_at(t), cfg)
        if not dec.fired:
            continue                       # like the live bots: skip what the fee eats
        rest = sess[sess.index > t]
        if rest.empty or rest.index[0] != t + pd.Timedelta(minutes=5):
            continue
        entry = float(rest.open.iloc[0])
        if not costs.entry_check(entry, dec.stop, dec.target).ok:
            continue
        status, r = _judge_intraday(rest, entry, dec.stop, dec.target, dec.rr)
        r = costs.net_r(entry, dec.stop, r)
        return {"t": rest.index[0].strftime("%H:%M"), "entry": entry, "stop": dec.stop,
                "target": dec.target, "rr": (dec.target - entry) / (entry - dec.stop), "status": status,
                "r": r, "conf": dec.support_conf}
    return None


def run_reversal_variants(tickers, per_ticker_data) -> None:
    print("\n" + "=" * 74)
    print("REVERSAL-AT-SUPPORT VARIANTS — ~3% aim, hard stop below support")
    print("=" * 74)
    # Precompute the (heavy) per-day contexts once; the variants reuse them so the
    # sweep pays the as-of reconstruction a single time, not once per variant.
    ctx_by: dict = {}
    for tk in tickers:
        d = per_ticker_data[tk]
        for day in d["days"]:
            pc = d["prev_close"].get(day)
            ctx_by[(tk, day)] = (*_reversal_contexts(d["i5"], d["i30"], d["daily"],
                                                     pc, day), pc)

    hdr = f"{'variant':<20}{'fires':>6}{'wins':>6}{'WR':>6}{'expR':>7}"
    print(hdr + "   detail")
    print("-" * len(hdr))
    for cfg in reversal.REVERSAL_VARIANTS:
        trades, detail = [], []
        for tk in tickers:
            for day in per_ticker_data[tk]["days"]:
                sess, contexts, pc = ctx_by[(tk, day)]
                tr = _reversal_trade(cfg, sess, contexts, pc)
                if tr:
                    trades.append(tr)
                    detail.append(f"{tk} {tr['status']} {tr['r']:+.1f}R")
        done = [t for t in trades if t["status"] in ("target", "stop", "eod")]
        wins = [t for t in done if t["r"] > 0]
        wr = f"{len(wins) / len(done) * 100:.0f}%" if done else "n/a"
        exp = f"{np.mean([t['r'] for t in done]):+.2f}" if done else "n/a"
        print(f"{cfg.name:<20}{len(trades):>6}{len(wins):>6}{wr:>6}{exp:>7}   "
              + " · ".join(detail[:4]))
    print("\nEntry = next open after reversal; stop = support×(1−0.2%); target = ~3% "
          "capped under the nearest resistance. touch = first tag of support; "
          "confirmed = a bullish reclaim. strong_support takes any daily trend when "
          "the level is proven (≥2 confirmations).")


# --------------------------------------------------------------------------- #
def _load(ticker: str, provider) -> dict:
    """The ~60-day intraday + daily bundle. Shared with the interactive replay."""
    return replay.load_history(ticker, provider)


def main() -> None:
    import sys
    try:                                   # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tickers", nargs="*", default=["INTC", "AMD"])
    ap.add_argument("--date", help="ET trading day YYYY-MM-DD (default: most recent)")
    ap.add_argument("--variants", action="store_true", help="run the relaxed-variant sweep")
    ap.add_argument("--verbose", action="store_true", help="full per-bar trace")
    args = ap.parse_args()
    tickers = [t.upper() for t in (args.tickers or ["INTC", "AMD"])]

    provider = get_provider("yfinance")
    per_ticker = {}
    for tk in tickers:
        try:
            per_ticker[tk] = _load(tk, provider)
        except Exception as exc:
            print(f"{tk}: load failed ({exc})")

    target = pd.Timestamp(args.date).normalize() if args.date else None
    for tk in tickers:
        if tk not in per_ticker:
            continue
        d = per_ticker[tk]
        day = target if target is not None else (d["days"][-1] if d["days"] else None)
        if day is None or day not in d["days"]:
            avail = ", ".join(str(x.date()) for x in d["days"][-5:])
            print(f"{tk}: {day.date() if day is not None else 'no'} not in data (recent: {avail})")
            continue
        run_day(tk, d["i5"], d["i30"], d["daily"], day, args.verbose)

    if args.variants:
        avail = [t for t in tickers if t in per_ticker]
        run_variants(avail, per_ticker)
        run_reversal_variants(avail, per_ticker)


if __name__ == "__main__":
    main()
