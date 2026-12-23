"""Inputs for the sector-weight plan (docs/plans/2026-12-23-sector-weight-plan.md).

1. Which benchmark explains each ticker best: R2 of SMH, SOXX, QQQ on daily returns and
   on 5-minute returns, whole window and both halves.
2. How many trades the live setup variants give on the six tickers in the ~60 sessions
   Yahoo keeps, and how much their R varies (what a two-month A/B can detect).

It never relates a sector reading to a trade result: that is what the A/B tests.

    python algolab/screens/sector_weight_2026_12_23/baseline.py benchmarks   # seconds
    python algolab/screens/sector_weight_2026_12_23/baseline.py trades       # slower
"""
from __future__ import annotations

import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from stockanalyzer import replay, setup_bots  # noqa: E402
from stockanalyzer.setups import harness  # noqa: E402

TICKERS = ["NVDA", "AMD", "MU", "INTC", "SNDK", "NBIS"]
BENCH = ["SMH", "SOXX", "QQQ"]
PEERS = ["CRWV", "IREN"]                       # the AI-cloud basket proposed for NBIS


def intraday_returns(hist: dict) -> pd.Series:
    """5-minute close-to-close returns inside each regular session (no overnight)."""
    c = harness._regular(hist["i5"])["close"]
    return c.groupby(c.index.date).pct_change().dropna()


def daily_returns(hist: dict, n: int = 120) -> pd.Series:
    d = hist["daily"]["close"].astype(float)
    d.index = pd.DatetimeIndex(d.index).normalize()
    return d[d.index < pd.Timestamp.now().normalize()].pct_change().dropna().iloc[-n:]


def r2(y: pd.Series, x: pd.Series) -> tuple[float, float, float, float, int]:
    df = pd.concat([y, x], axis=1, join="inner").dropna()
    a, b = df.iloc[:, 0], df.iloc[:, 1]
    h = len(df) // 2
    f = lambda i, j: float(np.corrcoef(a[i:j], b[i:j])[0, 1] ** 2)
    return f(0, None), f(0, h), f(h, None), float(np.cov(a, b)[0, 1] / b.var()), len(df)


def own_weights() -> dict:
    """Each ticker's weight in SMH / SOXX today (yfinance lists the top 10 holdings)."""
    import yfinance as yf
    out = {}
    for b in ("SMH", "SOXX"):
        top = yf.Ticker(b).funds_data.top_holdings["Holding Percent"]
        out[b] = {t: float(top.get(t, 0.0)) for t in TICKERS}
    return out


def without_self(bench: pd.Series, own: pd.Series, w: float) -> pd.Series:
    """The fund's return with the ticker itself taken out."""
    df = pd.concat([bench, own], axis=1, join="inner").dropna()
    return (df.iloc[:, 0] - w * df.iloc[:, 1]) / (1 - w)


def benchmarks() -> None:
    hist = {t: harness.load(t) for t in TICKERS + BENCH + PEERS}
    days = hist["SMH"]["days"]
    print(f"sessions {days[0]:%Y-%m-%d} .. {days[-1]:%Y-%m-%d} ({len(days)})\n")
    weights = own_weights()
    for label, fn in (("daily, 120 sessions", daily_returns), ("5-minute", intraday_returns)):
        ret = {t: fn(h) for t, h in hist.items()}
        ret["CRWV+IREN"] = pd.concat([ret["CRWV"], ret["IREN"]], axis=1, join="inner").mean(axis=1)
        print(f"R2 {label}: all (half1/half2) beta")
        for t in TICKERS:
            cells = []
            for b in BENCH + ["CRWV+IREN"]:
                full, h1, h2, beta, n = r2(ret[t], ret[b])
                cells.append(f"{b} {full:.0%} ({h1:.0%}/{h2:.0%}) b={beta:.2f}")
            print(f"  {t:5s} " + " | ".join(cells) + f" | n={n}")
        print("  ... with the ticker's own weight taken out of the fund")
        for t in TICKERS:
            cells = []
            for b in ("SMH", "SOXX"):
                w = weights[b][t]
                full, h1, h2, _, _ = r2(ret[t], without_self(ret[b], ret[t], w))
                cells.append(f"{b} w={w:.1%} {full:.1%} ({h1:.1%}/{h2:.1%})")
            print(f"  {t:5s} " + " | ".join(cells))
        print()


def _simulate(book: dict) -> pd.DataFrame:
    return harness.run(book, setup_bots.variants(), days=60)


def trades() -> None:
    hist = {t: harness.load(t) for t in TICKERS}
    market = replay.yf_intraday("QQQ", "5m", replay.INTRADAY_PERIOD)
    books = [{t: {**hist[t], "market_i5": market, "market_sign": 1, "ref": None}}
             for t in TICKERS]
    with ProcessPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        tr = pd.concat(pool.map(_simulate, books), ignore_index=True)
    print("trades of the live setup variants")
    g = tr.groupby("variant")
    print(pd.DataFrame({"n": g.size(), "dates": g["day"].nunique(), "sd_R": g["net_r"].std(),
                        "avg_R": g["net_r"].mean()}).round(2).to_string())
    print(tr.groupby(["variant", "ticker"]).size().unstack(fill_value=0).to_string())
    print(f"\nall: n={len(tr)} dates={tr['day'].nunique()} sd={tr['net_r'].std():.2f}")
    # xfade-chop / sb-mkt are subsets of their parents: count each idea once
    ideas = tr.drop_duplicates(["ticker", "day", "setup"])
    by_day = ideas.groupby("day")["net_r"].sum()
    n, sd = len(ideas), ideas["net_r"].std()
    deff = by_day.var() / (sd ** 2 * ideas.groupby("day").size().mean())
    print(f"distinct ideas: n={n} dates={ideas['day'].nunique()} sd={sd:.2f} "
          f"same-day design effect={deff:.2f}")
    for share in (0.2, 0.3):
        k = n * share
        print(f"  gate refusing {share:.0%} = {k:.0f} trades; refused trades must average "
              f"{-2.8 * sd / np.sqrt(k):+.2f} R to be seen (80% power, 5% two-sided, vs 0)")


if __name__ == "__main__":
    {"benchmarks": benchmarks, "trades": trades}[sys.argv[1]]()
