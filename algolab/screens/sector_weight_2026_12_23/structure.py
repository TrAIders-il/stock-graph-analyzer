"""Second set of inputs for the sector-weight plan, asked for by its review.

    python algolab/screens/sector_weight_2026_12_23/structure.py factors    # QQQ vs sector, NBIS peers
    python algolab/screens/sector_weight_2026_12_23/structure.py windows ARCHIVE.db   # "usual move" window
    python algolab/screens/sector_weight_2026_12_23/structure.py exposure   # trades open at once

Like baseline.py, it never relates a sector reading to a trade result.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from baseline import TICKERS, _simulate, intraday_returns, own_weights, without_self
from stockanalyzer import replay
from stockanalyzer.setups import harness


def fit(y: pd.Series, *xs: pd.Series) -> float:
    """R2 of a least-squares fit with an intercept."""
    df = pd.concat([y, *xs], axis=1, join="inner").dropna().to_numpy()
    x = np.column_stack([np.ones(len(df)), df[:, 1:]])
    res = df[:, 0] - x @ np.linalg.lstsq(x, df[:, 0], rcond=None)[0]
    return 1 - res.var() / df[:, 0].var()


def factors() -> None:
    ret = {t: intraday_returns(harness.load(t))
           for t in TICKERS + ["SOXX", "QQQ", "CRWV", "IREN"]}
    w = own_weights()["SOXX"]
    basket = pd.concat([ret["CRWV"], ret["IREN"]], axis=1, join="inner").mean(axis=1)
    print("5-minute R2: QQQ alone, QQQ + sector (own weight removed), added by the sector")
    for t in TICKERS:
        sec = basket if t == "NBIS" else without_self(ret["SOXX"], ret[t], w[t])
        q, both = fit(ret[t], ret["QQQ"]), fit(ret[t], ret["QQQ"], sec)
        print(f"  {t:5s} {q:.0%} -> {both:.0%}  (+{both - q:.0%})")
    print(f"SOXX explained by QQQ: {fit(ret['SOXX'], ret['QQQ']):.0%}")
    print("NBIS by one peer, first / second half")
    for p in ("CRWV", "IREN"):
        df = pd.concat([ret["NBIS"], ret[p]], axis=1, join="inner").dropna()
        h = len(df) // 2
        print(f"  {p} {fit(df.iloc[:h, 0], df.iloc[:h, 1]):.0%} / {fit(df.iloc[h:, 0], df.iloc[h:, 1]):.0%}")


def windows(db: str) -> None:
    """How well the median |move since the open| of the last N sessions predicts the
    same clock's |move| next session (mean absolute error; SOXL/3, 2020-2022 only)."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    d = pd.read_sql("select bar_time, open, close from archived_bars where ticker='SOXL' "
                    "and bar_time < '2023-01-01'", con)
    t = pd.to_datetime(d["bar_time"], utc=True).dt.tz_convert("America/New_York")
    d = d.assign(day=t.dt.date, clock=t.dt.strftime("%H:%M")).sort_values("bar_time")
    d["move"] = (d["close"] / d.groupby("day")["open"].transform("first") - 1).abs() / 3
    m = d.pivot(index="day", columns="clock", values="move")
    cols, pred = [], {}
    for n in (20, 40, 60):
        pred[n] = m.rolling(n, min_periods=n).median().shift(1)
        cols.append(pred[n])
    ok = cols[-1].notna() & m.notna()
    print(f"SOXL/3 {m.index[0]} .. {m.index[-1]}, {len(m)} sessions; usual move at "
          + ", ".join(f"{c} {m[c].median():.2%}" for c in ("09:30", "09:45", "11:00", "15:55")))
    for n, p in pred.items():
        big = (m > 1.5 * p / 0.6745)[ok].sum().sum() / ok.sum().sum()
        print(f"  {n} sessions: error {(m - p).abs()[ok].stack().mean():.3%}, "
              f"readings at the +/-1 clip {big:.0%}")


def exposure() -> None:
    from stockanalyzer import setup_bots  # noqa: F401  (live variants, used by _simulate)
    market = replay.yf_intraday("QQQ", "5m", replay.INTRADAY_PERIOD)
    books = [{t: {**harness.load(t), "market_i5": market, "market_sign": 1, "ref": None}}
             for t in TICKERS]
    with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        tr = pd.concat(pool.map(_simulate, books), ignore_index=True)
    tr = tr.drop_duplicates(["ticker", "day", "setup"])
    print("entries by clock:", tr["t"].str[:2].value_counts().sort_index().to_dict(),
          "| before 09:45:", int((tr["t"] < "09:45").sum()))
    chips = tr[tr["ticker"] != "NBIS"]
    peak = []
    for _, g in chips.groupby("day"):
        peak.append(max(int(((g["t"] <= x) & (g["exit_t"].fillna("16:00") > x)).sum() or 1)
                        for x in g["t"]))
    print("chip trades open at once, most per day -> days:",
          pd.Series(peak).value_counts().sort_index().to_dict())
    print("risk as % of price:", tr["risk_pct"].describe()[["25%", "50%", "75%"]].round(2).to_dict())


if __name__ == "__main__":
    {"factors": factors, "windows": windows, "exposure": exposure}[sys.argv[1]](*sys.argv[2:])
