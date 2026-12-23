"""Third set of inputs for the sector-weight plan: checks of the second review.

    python algolab/screens/sector_weight_2026_12_23/revision3.py betas ARCHIVE.db   # daily vs intraday beta
    python algolab/screens/sector_weight_2026_12_23/revision3.py market             # QQQ without the stock itself
    python algolab/screens/sector_weight_2026_12_23/revision3.py history ARCHIVE.db # double bottom: n, risk, power
    python algolab/screens/sector_weight_2026_12_23/revision3.py exposure           # dollar risk open at once

Development data only (2020-2022) for ``betas`` and ``history``; the locked period is
filtered out in SQL. No sector reading is ever related to a trade result: ``history``
gives trades RANDOM sizes to see how noisy the A/B is.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from baseline import TICKERS, intraday_returns, without_self
from stockanalyzer.setups import SETUPS, harness

SOXX_WEIGHT = {"NVDA": 0.068, "INTC": 0.065}       # today's, from baseline.py
DEV_END = "2023-01-01"
LOOKBACK = 60


def bars(db: str, ticker: str) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    d = pd.read_sql("select bar_time, open, high, low, close, volume from archived_bars "
                    "where ticker=? and bar_time < ? order by bar_time", con, params=(ticker, DEV_END))
    d.index = pd.DatetimeIndex(pd.to_datetime(d.pop("bar_time"), utc=True)).tz_convert("America/New_York")
    return d


def betas(db: str) -> None:
    """Which beta best predicts the stock's NEXT session, on the move the score uses
    (since 09:30)? Every estimate uses earlier sessions only."""
    sec = bars(db, "SOXL")
    for t, w in SOXX_WEIGHT.items():
        own = bars(db, t)
        both = pd.concat({"y": own["close"], "x": sec["close"], "yo": own["open"], "xo": sec["open"]},
                         axis=1, join="inner").sort_index().dropna()
        day = both.index.tz_localize(None).normalize()
        # fund = SOXL/3 returns; the stock's own weight is then taken out
        out = lambda y, x: pd.DataFrame({"y": y, "x": (x / 3 - w * y) / (1 - w), "day": day}).dropna()
        five = out(both["y"].groupby(day).pct_change(), both["x"].groupby(day).pct_change())
        cum = out(both["y"] / both["yo"].groupby(day).transform("first") - 1,
                  both["x"] / both["xo"].groupby(day).transform("first") - 1)
        last = both.groupby(day)[["y", "x"]].last().pct_change()
        daily = pd.DataFrame({"y": last["y"], "x": (last["x"] / 3 - w * last["y"]) / (1 - w),
                              "day": last.index}).dropna()
        cols = {}
        for name, d in (("daily", daily), ("5-min", five), ("since-open", cum)):
            m = pd.DataFrame({"n": 1.0, "y": d["y"], "x": d["x"], "xy": d["x"] * d["y"],
                              "xx": d["x"] ** 2, "yy": d["y"] ** 2}).groupby(d["day"]).sum()
            r = m.rolling(LOOKBACK).sum().shift(1)              # completed sessions only
            cxy, cxx = r["xy"] - r["x"] * r["y"] / r["n"], r["xx"] - r["x"] ** 2 / r["n"]
            cols[name] = pd.DataFrame({"beta": cxy / cxx, "corr": cxy / np.sqrt(
                cxx * (r["yy"] - r["y"] ** 2 / r["n"]))})
        est = pd.concat(cols, axis=1).dropna()
        c = cum[cum["day"].isin(est.index)]
        print(f"{t}: {len(est)} sessions {est.index[0]:%Y-%m-%d} .. {est.index[-1]:%Y-%m-%d}; "
              f"no beta at all: error {c['y'].abs().mean():.3%}")
        for name in cols:
            b, r2 = est[name]["beta"], est[name]["corr"] ** 2
            err = (c["y"] - c["day"].map(b) * c["x"]).abs()
            print(f"  {name:10s} beta {b.median():.2f} ({b.quantile(.05):.2f}..{b.quantile(.95):.2f}) "
                  f"R2 {r2.median():.0%} ({r2.quantile(.05):.0%}..{r2.quantile(.95):.0%}) "
                  f"<25%: {(r2 < .25).mean():.0%} 25-35%: {((r2 >= .25) & (r2 < .35)).mean():.0%} "
                  f"daily change in corr {est[name]['corr'].diff().abs().mean():.3f} "
                  f"next-session error {err.mean():.3%}")
        print(f"  corr of the daily and 5-min R2 series: "
              f"{np.corrcoef(est['daily']['corr'], est['5-min']['corr'])[0, 1]:.2f}")


def market() -> None:
    import yfinance as yf
    from structure import fit
    top = {f: yf.Ticker(f).funds_data.top_holdings["Holding Percent"] for f in ("QQQ", "SOXX")}
    names = TICKERS + ["SOXX", "QQQ", "CRWV", "IREN"]
    ret = {t: intraday_returns(harness.load(t)) for t in names}
    basket = pd.concat([ret["CRWV"], ret["IREN"]], axis=1, join="inner").mean(axis=1)
    print("5-minute R2, own weight out of BOTH funds: QQQ alone -> QQQ + sector")
    for t in TICKERS:
        wq, ws = (float(top[f].get(t, 0.0)) for f in ("QQQ", "SOXX"))
        q = without_self(ret["QQQ"], ret[t], wq)
        s = basket if t == "NBIS" else without_self(ret["SOXX"], ret[t], ws)
        a, b = fit(ret[t], q), fit(ret[t], q, s)
        print(f"  {t:5s} weight in QQQ {wq:.1%}: {a:.1%} -> {b:.1%} (+{b - a:.1%})")


def _chunk(job) -> list[dict]:
    ticker, hist = job
    variants = [(SETUPS["double_bottom"], SETUPS["double_bottom"].VARIANTS[0])]
    return [r for i in range(1, len(hist["days"]))
            for r in harness.run_day(hist, i, variants, ticker=ticker)]


def history(db: str) -> None:
    jobs, sessions = [], 0
    for t in SOXX_WEIGHT:
        b = bars(db, t)
        d = b.index.tz_localize(None).normalize()
        daily = b.groupby(d).agg({"open": "first", "high": "max", "low": "min",
                                  "close": "last", "volume": "sum"})
        days = list(daily.index)
        sessions += len(days)
        for k in range(1, len(days), 40):
            part = days[k - 1:k + 40]
            jobs.append((t, {"i5": b[d.isin(part)], "days": part,
                             "daily": daily[daily.index <= part[-1]].iloc[-120:]}))
    with ProcessPoolExecutor(max_workers=max(1, min(6, (os.cpu_count() or 2) - 2))) as pool:
        tr = pd.DataFrame([r for rows in pool.map(_chunk, jobs) for r in rows])
    n, sd = len(tr), tr["net_r"].std()
    print(f"double bottom, NVDA + INTC, 2020-2022: {n} trades in {sessions} ticker-sessions "
          f"({n / sessions:.2f} per session), {tr['day'].nunique()} dates, sd {sd:.2f}, "
          f"avg {tr['net_r'].mean():+.3f} R")
    risk = tr["risk_pct"]
    # archived prices are split-adjusted, so a flat $0.02/share is far too much on old bars
    tr["cost_10bps"] = 0.10 / risk
    for t, g in [("both", tr), *tr.groupby("ticker")]:
        real = g["gross_r"] - g["cost_10bps"]
        print(f"  {t:5s} n={len(g)} median price ${g['entry'].median():.0f}: gross {g['gross_r'].mean():+.3f} R "
              f"(se {g['gross_r'].std() / np.sqrt(g['day'].nunique()):.3f}), "
              f"flat $0.02 costs {(g['gross_r'] - g['net_r']).mean():.3f} R, 10 bps costs "
              f"{g['cost_10bps'].mean():.3f} R, net at 10 bps {real.mean():+.3f} R")
    print("dollar risk on a $1,000 stake: " + ", ".join(
        f"{q:.0%} ${risk.quantile(q) * 10:.1f}" for q in (.05, .25, .5, .75, .95)))
    by_day = tr.groupby("day")["net_r"].mean()
    print("day-to-day correlation of the result, lags 1-5:",
          [round(by_day.autocorr(k), 2) for k in range(1, 6)])

    # noise of C - A when sizes are random but shared by whole days / whole weeks
    rng = np.random.default_rng(7)
    codes, uniq = pd.factorize(tr["day"], sort=True)
    r = tr["net_r"].to_numpy()
    for label, unit in (("each trade", np.arange(n)), ("whole days", codes), ("5-day blocks", codes // 5)):
        m = rng.choice([.5, 1, 1.5], p=[.25, .5, .25], size=(5000, unit.max() + 1))[:, unit]
        se = ((m * r).sum(1) / m.sum(1) - r.mean()).std()
        for target in (1450, 104):
            s = se * np.sqrt(n / target)
            print(f"  sizes shared by {label:12s} n={target}: se {s:.4f}, "
                  f"detectable C-A {2.49 * s:+.3f} R")


def _seen(ticker: str) -> pd.DataFrame:
    from baseline import _simulate
    return _simulate({ticker: {**harness.load(ticker), "market_i5": None, "market_sign": 1, "ref": None}})


def exposure() -> None:
    """Planned dollar risk open at once in the five chip stocks (seen period, $1,000 stakes)."""
    with ProcessPoolExecutor(max_workers=5) as pool:
        tr = pd.concat(pool.map(_seen, [t for t in TICKERS if t != "NBIS"]), ignore_index=True)
    tr = tr.drop_duplicates(["ticker", "day", "setup"])
    tr["usd"], tr["out"] = tr["risk_pct"] * 10, tr["exit_t"].fillna("16:00")
    peak = pd.Series([max(g.loc[(g["t"] <= x) & (g["out"] > x), "usd"].sum() for x in g["t"])
                      for _, g in tr.groupby("day")])
    print(f"{len(tr)} trades, {len(peak)} days; one trade: median ${tr['usd'].median():.1f}, "
          f"5-95% ${tr['usd'].quantile(.05):.1f}-{tr['usd'].quantile(.95):.1f}")
    print("peak open risk per day: " + ", ".join(f"{q:.0%} ${peak.quantile(q):.0f}" for q in (.5, .75, .9, 1)))
    for cap in (20, 30, 40):
        print(f"  cap ${cap}: reached on {(peak > cap).sum()} days at 1x, "
              f"{(1.5 * peak > cap).sum()} if every trade were 1.5x")


if __name__ == "__main__":
    {"betas": betas, "market": market, "history": history,
     "exposure": exposure}[sys.argv[1]](*sys.argv[2:])
