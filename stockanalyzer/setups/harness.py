"""Bar-by-bar backtest of the context-based setups over real 5-min history.

    .venv/Scripts/python.exe -m stockanalyzer.setups.harness SNXX SNDQ NBIZ --days 40
    .venv/Scripts/python.exe -m stockanalyzer.setups.harness SNXX --setup silver_bullet --trades
    .venv/Scripts/python.exe -m stockanalyzer.setups.harness SNXX --days 20 --offset 40   # older 20

For every regular-session bar of every ticker-day it rebuilds the as-of context
(today's bars up to that bar, yesterday's session, today's pre-market, daily bars
before today) and asks each variant's ``signal``. The first fire per variant per
day is the trade. It is judged stop-first over the rest of the session and
flattened at the last regular bar's close, 15:55 or 12:55 on an early close
(``replay.judge_intraday``, the same judge as the
day-trade backtest and the replay), including round-trip commission and modeled execution drag.

Read the output with the guardrails in ``algolab/LEARNINGS.md``: distinct days,
not rows; both halves; the best day removed. yfinance serves 5-min bars for the
trailing 60 sessions only.
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from stockanalyzer import costs, replay
from stockanalyzer.analysis import asof
from stockanalyzer.data.market_session import regular_bars, regular_slots
from stockanalyzer.data.schema import Timeframe

from . import SETUPS
from .base import SetupContext, SetupDecision, after_fill, fill_in_bar, in_opening_freeze

SPREAD_PER_SHARE = 0.02     # round trip, the flat cost the book charges (store/manage)
MIN_SESSION_BARS = 60       # of 78; fewer = an illiquid tape, skipped
FULL_SESSION_SLOTS = 78     # 5-min bars in a 09:30-16:00 session
HISTORY_SESSIONS = 14       # prior sessions handed to setups as ``ctx.history``
MARKET = "QQQ"              # the market proxy handed to setups as ``ctx.market``
_PRE_START = "04:00"


def load(ticker: str, provider=None) -> dict:
    """60 sessions of 5-min bars (with pre/post) + two years of daily bars, so the oldest
    session still has a full year before it. ``provider`` (tests) gives the daily bars."""
    i5 = replay.yf_intraday(ticker, "5m", replay.INTRADAY_PERIOD)
    daily = (replay.yf_daily(ticker) if provider is None
             else provider.fetch_cached(ticker, Timeframe.Y1).copy())
    if isinstance(daily.index, pd.DatetimeIndex) and daily.index.tz is not None:
        daily.index = daily.index.tz_localize(None)
    return {"i5": i5, "daily": daily, "days": asof.trading_days(i5)}


def fund_sign(ticker: str) -> int:
    """-1 for an inverse ETF, from its yfinance fund name; 1 otherwise or offline."""
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
        return inverse_sign([info.get("longName"), info.get("shortName")])
    except Exception:
        return 1


def _regular(bars: pd.DataFrame) -> pd.DataFrame:
    return regular_bars(bars)


def enough_bars(sess: pd.DataFrame, day) -> bool:
    """The session traded at least 60/78 of its scheduled 5-min bars. An early-close
    day (42 slots) is judged on its own slots, the way the live setup bots judge
    coverage on the bars so far (``setup_bots.MIN_COVERAGE``)."""
    return len(sess) >= MIN_SESSION_BARS * regular_slots(day) / FULL_SESSION_SLOTS


def valid_prefix(sess):
    if sess.empty or not sess.index.is_unique or not sess.index.is_monotonic_increasing:
        return False
    first, last = sess.index[0], sess.index[-1]
    slots = (last - first) / pd.Timedelta(minutes=5) + 1
    return first.strftime("%H:%M") == "09:30" and len(sess) >= slots * MIN_SESSION_BARS / FULL_SESSION_SLOTS


def history_before(i5: pd.DataFrame, days: list, i: int,
                   n: int = HISTORY_SESSIONS) -> pd.DataFrame | None:
    """Regular bars of the ``n`` sessions before ``days[i]`` (``ctx.history``)."""
    prior = days[max(0, i - n):i]
    if not prior:
        return None
    reg = _regular(i5)
    return reg[asof.naive_dates(reg.index).isin(prior)]


def market_day(market_i5: pd.DataFrame | None, day) -> pd.DataFrame | None:
    """The market proxy's regular bars on ``day`` (sliced as-of by the caller)."""
    if market_i5 is None or not len(market_i5):
        return None
    m = _regular(asof.day_bars(market_i5, day))
    return m if len(m) else None


def load_ref(ticker: str, manual: dict | None = None) -> dict | None:
    """The underlying of a leveraged / inverse single-stock ETF:
    ``{"ticker", "i5", "daily", "leverage"}``, from ``manual`` (``{etf: (underlying,
    leverage)}``, the CLI's ``--link``, like a user link in the app) or the fund name
    (``etf_links.lookup``). None for a verified ordinary ticker (its own reference);
    ``missing`` when the underlying or its bars can't be had, so level setups stand aside,
    as they do live."""
    try:
        if manual and ticker in manual:
            underlying, lev = manual[ticker]
        else:
            from stockanalyzer.etf_links import lookup
            link = lookup(ticker)
            if link is None or not link.follows:
                return (None if link and link.source == "plain"
                        else {"ticker": None, "missing": True})
            underlying, lev = link.underlying, link.leverage
        hist = load(underlying)
        return {"ticker": underlying, "i5": hist["i5"], "daily": hist["daily"],
                "leverage": float(lev)}
    except Exception:
        if "underlying" in locals():
            return {"ticker": underlying, "missing": True}
        raise


def ref_day(ref: dict | None, day):
    """(regular bars of ``day``, daily bars before it, leverage) of a reference, or None."""
    if not ref or ref.get("missing"):
        return None
    bars = _regular(asof.day_bars(ref["i5"], day))
    if not len(bars):
        return None
    daily = asof.year_before(ref["daily"], day)
    return bars, daily, float(ref["leverage"])


def inverse_sign(names) -> int:
    """-1 when a fund name says the ETF is inverse ("Short", "Inverse", "Bear")."""
    words = {"short", "inverse", "bear"}
    return -1 if any(words & set(str(n or "").lower().replace("-", " ").split())
                     for n in (names or [])) else 1


def judge(dec: SetupDecision, sess: pd.DataFrame, j: int,
          spread: float | None = None, target_first: bool = False) -> dict:
    """Outcome of a decision that fired on bar ``j`` of ``sess``, in R, and the clock
    of the bar it exits on (``exit_t``; None while still open). ``target_first`` gives the
    optimistic bound of a bar that holds both the stop and the target."""
    if dec.filled_intrabar and float(sess["low"].iloc[j]) <= dec.stop:
        status, r = "stop", -1.0                # resting order filled, same bar stopped
        exit_t = sess.index[j].strftime("%H:%M")
    else:
        rest = sess.iloc[j + 1:]
        status, r = replay.judge_intraday(rest, dec.entry, dec.stop, dec.target, dec.rr,
                                          target_first)
        exit_t = _exit_time(rest, dec.stop, dec.target)
    cost = costs.net_r(dec.entry, dec.stop, r, drag=spread)
    return {"status": status, "gross_r": float(r), "net_r": cost,
            "risk_pct": (dec.entry - dec.stop) / dec.entry * 100, "exit_t": exit_t}


def _exit_time(rest: pd.DataFrame, stop: float, target: float) -> str | None:
    """Clock of the bar ``replay.judge_intraday`` exits on: the first bar that touches
    the stop or the target, else the last bar (flat at the close)."""
    if not len(rest):
        return None
    hit = ((rest["low"] <= stop) | (rest["high"] >= target)).to_numpy()
    k = int(hit.argmax()) if hit.any() else len(rest) - 1
    return rest.index[k].strftime("%H:%M")


def run_day(hist: dict, i: int, variants: list[tuple], spread: float | None = None,
            ticker: str = "", cost_gate: bool = True, every=frozenset()) -> list[dict]:
    """Step one session bar by bar; the first fire per (setup, variant) that is worth
    its broker fee on the book's stake (``costs.entry_check``, as live) is a trade.
    ``cost_gate=False`` takes every first fire: the setup's raw edge. ``every`` names the
    variants whose later fires are listed too, marked ``later``: what the bot could still
    have taken had one account refused the first."""
    i5, days = hist["i5"], hist["days"]
    day = days[i]
    allbars = asof.day_bars(i5, day)
    sess = _regular(allbars)
    if sess.empty:
        return []
    pre = allbars.between_time(_PRE_START, asof.REG_START, inclusive="left")
    prev = _regular(asof.day_bars(i5, days[i - 1])) if i > 0 else None
    daily = asof.year_before(hist["daily"], day)
    prev_close = float(daily["close"].iloc[-1]) if len(daily) else None
    history = history_before(i5, days, i)
    mkt = market_day(hist.get("market_i5"), day)
    sign = int(hist.get("market_sign", 1))
    ref = ref_day(hist.get("ref"), day)

    pending, taken = list(variants), set()
    trades = []
    for j in range(len(sess)):
        if not pending:
            break
        now = sess.index[j]
        if not valid_prefix(sess.iloc[:j + 1]):
            continue
        ctx = SetupContext(sess.iloc[:j + 1], prev, pre, prev_close, daily,
                           history=history,
                           market=None if mkt is None else mkt[mkt.index <= now],
                           market_sign=sign, reference_required=bool(hist.get("ref")),
                           **({} if ref is None else
                              {"ref_session": ref[0][ref[0].index <= now],
                               "ref_daily": ref[1], "ref_leverage": ref[2]}))
        for mod, cfg in list(pending):
            if in_opening_freeze(mod, ctx.decision_at):
                continue
            dec = mod.signal(ctx, cfg)
            if not dec.fired or j + 1 >= len(sess):
                continue
            k = j + 1
            if "volume" in sess and not 0 < sess.volume.iloc[k] < float("inf"):
                continue
            if sess.index[k] != now + pd.Timedelta(minutes=5):
                continue
            dec = fill_in_bar(dec, sess.iloc[k], sess.index[k], cost_gate)
            if dec:
                # Judge from the fill on: the whole bar after an entry at its open, only what
                # surely came later after an entry inside it.
                def outcome_of(target_first=False):
                    seen = after_fill(dec, sess, k, target_first)
                    if hasattr(mod, "judge_trade"):
                        return mod.judge_trade(dec, seen, k, cfg, spread, target_first)
                    return judge(dec, seen, k - 1, spread, target_first)

                outcome = outcome_of()
                # A trade is booked stop-first. ``best_r`` is the same trade target-first.
                outcome["best_r"] = outcome_of(target_first=True)["net_r"]
                from ..data.market_session import last_bar_clock
                if outcome["status"] == "eod" and outcome["exit_t"] != last_bar_clock(day):
                    outcome.update(status="open", exit_t=None, gross_r=None, net_r=None, best_r=None)
                if outcome["gross_r"] is not None:
                    outcome["raw_exit"] = dec.entry + outcome["gross_r"] * (dec.entry - dec.stop)
                trades.append({"ticker": ticker, "day": day, "t": sess.index[k].strftime("%H:%M"),
                               "signal_t": now.strftime("%H:%M"),
                               "setup": mod.NAME, "variant": cfg.name, "entry": dec.entry,
                               "stop": dec.stop, "target": dec.target, "rr": dec.rr,
                               "later": cfg.name in taken, **outcome})
                taken.add(cfg.name)
                if cfg.name not in every:
                    pending.remove((mod, cfg))
    return trades


def run(histories: dict, variants: list[tuple], days: int = 40, offset: int = 0,
        spread: float | None = None, cost_gate: bool = True) -> pd.DataFrame:
    """Trades for the ``days`` sessions ending ``offset`` sessions before the latest."""
    rows = []
    for tk, hist in histories.items():
        n = len(hist["days"])
        hi = n - offset
        for i in range(max(0, hi - days), hi):
            rows += run_day(hist, i, variants, spread, ticker=tk, cost_gate=cost_gate)
    return pd.DataFrame(rows)


def summarize(trades: pd.DataFrame) -> pd.DataFrame:
    """Per variant: n, distinct days, win rate, avg gross/net R, total, both halves of
    the date range, the average with the single best day removed, per ticker."""
    out = []
    if trades.empty:
        return pd.DataFrame(out)
    if trades["net_r"].isna().any():
        raise ValueError("Unresolved outcomes require a complete exit history")
    dates = sorted(trades["day"].unique())
    mid = dates[len(dates) // 2]
    for (setup, variant), g in trades.groupby(["setup", "variant"], sort=False):
        by_day = g.groupby("day")["net_r"].sum()
        rest = g[g["day"] != by_day.idxmax()]
        out.append({
            "setup": setup, "variant": variant, "n": len(g), "days": g["day"].nunique(),
            "win_pct": round((g["net_r"] > 0).mean() * 100),
            "avg_gross": round(g["gross_r"].mean(), 2), "avg_net": round(g["net_r"].mean(), 2),
            "total_net": round(g["net_r"].sum(), 1),
            # bars that held both the stop and the target: how many, and the average
            # if the target had come first every time
            "ambiguous": int((g["best_r"] > g["net_r"] + 1e-9).sum()),
            "avg_best": round(g["best_r"].mean(), 2),
            "half1": round(g[g["day"] < mid]["net_r"].mean(), 2),
            "half2": round(g[g["day"] >= mid]["net_r"].mean(), 2),
            "no_best_day": round(rest["net_r"].mean(), 2) if len(rest) else np.nan,
            "per_ticker": " ".join(f"{tk}:{x['net_r'].mean():+.2f}({len(x)})"
                                   for tk, x in g.groupby("ticker")),
        })
    return pd.DataFrame(out)


def random_entry_null(histories: dict, trades: pd.DataFrame, reps: int = 200,
                      spread: float | None = None, seed: int = 7,
                      start: str = "09:35", end: str = "15:00") -> np.ndarray:
    """Average net R of ``reps`` fake books: every trade re-entered at a random
    bar's open on the same ticker-day, with the same risk % and R target. If the
    setup's timing beats this, the pattern adds something beyond its geometry."""
    rng = np.random.default_rng(seed)
    sessions, means = {}, []
    for tr in trades.itertuples():
        if (tr.ticker, tr.day) not in sessions:
            s = _regular(asof.day_bars(histories[tr.ticker]["i5"], tr.day))
            t = np.asarray(s.index.strftime("%H:%M"))
            sessions[(tr.ticker, tr.day)] = (s, np.flatnonzero((t >= start) & (t <= end)))
    for _ in range(reps):
        nets = []
        for tr in trades.itertuples():
            s, idx = sessions[(tr.ticker, tr.day)]
            j = int(rng.choice(idx))
            e = float(s["open"].iloc[j])
            risk = e * tr.risk_pct / 100
            dec = SetupDecision(True, "", tr.setup, tr.variant, entry=e, stop=e - risk,
                                target=e + tr.rr * risk, rr=tr.rr)
            nets.append(judge(dec, s, j - 1, spread)["net_r"])
        means.append(np.mean(nets))
    return np.array(means)


def coverage(hist: dict) -> float:
    """Median regular-session bars per day (78 = every 5-min bar traded)."""
    reg = _regular(hist["i5"])
    return float(reg.groupby(asof.naive_dates(reg.index)).size().median()) if len(reg) else 0.0


def main(argv=None) -> None:
    import sys
    try:                                   # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tickers", nargs="+")
    ap.add_argument("--setup", action="append", choices=sorted(SETUPS),
                    help="limit to these setups (repeatable; default all)")
    ap.add_argument("--days", type=int, default=40)
    ap.add_argument("--offset", type=int, default=0,
                    help="skip this many most recent sessions (holdout windows)")
    ap.add_argument("--spread", type=float, default=None)
    ap.add_argument("--no-cost-gate", action="store_true",
                    help="keep fires whose target doesn't pay for the broker fee")
    ap.add_argument("--trades", action="store_true", help="list every trade")
    ap.add_argument("--link", action="append", default=[], metavar="ETF=STOCK:LEV",
                    help="an ETF's underlying when its fund name doesn't say, e.g. "
                         "ANTZ=ANT:-2 (repeatable; setups that read ref_* use it)")
    ap.add_argument("--null", type=int, default=0, metavar="REPS",
                    help="also run a random-entry null with this many repetitions")
    a = ap.parse_args(argv)

    mods = [SETUPS[s] for s in (a.setup or sorted(SETUPS))]
    variants = [(m, cfg) for m in mods for cfg in m.VARIANTS]
    try:
        market_i5 = replay.yf_intraday(MARKET, "5m", replay.INTRADAY_PERIOD)
    except Exception as exc:
        print(f"{MARKET}: load failed ({exc}); setups that need the market stand aside")
        market_i5 = None
    manual = {}
    for spec in a.link:
        etf, _, rest = spec.upper().partition("=")
        und, _, lev = rest.partition(":")
        manual[etf] = (und, float(lev or 1))
    histories = {}
    for tk in (t.upper() for t in a.tickers):
        try:
            hist = load(tk)
            hist["market_i5"], hist["market_sign"] = market_i5, fund_sign(tk)
            hist["ref"] = load_ref(tk, manual)
            if hist["ref"] and hist["ref"].get("missing"):
                raise ValueError(f"{tk}: missing required underlying")
            if hist["ref"]:
                hist["market_sign"] = -1 if hist["ref"]["leverage"] < 0 else 1
                print(f"{tk}: levels from {hist['ref']['ticker']} "
                      f"(leverage {hist['ref']['leverage']:+g})")
        except Exception as exc:
            print(f"{tk}: load failed ({exc})")
            continue
        bars = coverage(hist)
        if bars < MIN_SESSION_BARS:
            print(f"⚠ {tk}: only ~{bars:.0f}/78 five-minute bars trade per session — "
                  f"too illiquid to backtest intraday (and to fill); skipped")
            continue
        histories[tk] = hist

    trades = run(histories, variants, a.days, a.offset, a.spread,
                 cost_gate=not a.no_cost_gate)
    if trades.empty:
        print("no trades")
        return
    first, last = trades["day"].min().date(), trades["day"].max().date()
    print(f"{', '.join(histories)} · {a.days} sessions (offset {a.offset}) · trades "
          f"{first}..{last} · round-trip fee plus drag {a.spread if a.spread is not None else 'modeled'}\n")
    pd.set_option("display.width", 200)
    unresolved = trades["net_r"].isna()
    if unresolved.any():
        print(f"⚠ {int(unresolved.sum())} trade(s) have no exit in the data (outage or a session "
              "still trading). They are counted here and left out of the table:")
        print(trades[unresolved].groupby("variant").size().to_string(), "\n")
        trades = trades[~unresolved]
    print(summarize(trades).to_string(index=False))
    print("\ndays = distinct dates (two legs of one pair on a date count once). "
          "half1/half2 split the date range; no_best_day drops the best date.\n"
          "ambiguous = stopped in a bar that also held the target; avg_best books those "
          "at the target (an upper bound, not a result).")
    if a.null:
        print(f"\nrandom-entry null ({a.null} reps; same ticker-day, risk % and R target):")
        for (setup, variant), g in trades.groupby(["setup", "variant"], sort=False):
            sims = random_entry_null(histories, g, a.null, a.spread)
            actual = g["net_r"].mean()
            print(f"  {variant:<20} actual {actual:+.2f}R · null {sims.mean():+.2f} "
                  f"± {sims.std():.2f} · p(null ≥ actual) = {np.mean(sims >= actual):.3f}")
    if a.trades:
        cols = ["ticker", "day", "t", "variant", "entry", "stop", "target", "rr",
                "status", "gross_r", "net_r", "risk_pct"]
        print("\n" + trades.sort_values(["variant", "day", "ticker"])[cols]
              .to_string(index=False, float_format=lambda x: f"{x:.3f}"))


if __name__ == "__main__":
    main()
