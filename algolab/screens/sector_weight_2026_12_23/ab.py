"""A/B: each scored bot against the bot it copies, last ~60 sessions, six tickers.

Same entries and exits; only take / size differs, so the arms are compared per trade:
original ($1,000 always), conditions only (no sector) and the shipped score (with sector).
Double bottoms come from the setups harness, gaps from the replay book (managed exits).
Net of 10 bps per round trip. ``p``: how often random tiers, shuffled between trading days,
do at least as well as the shipped ones (1 = no better than chance, 0.05 = notable).

    python algolab/screens/sector_weight_2026_12_23/ab.py
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from baseline import TICKERS
from stockanalyzer import replay, replay_scan, scored_bots, sectors
from stockanalyzer.analysis import asof
from stockanalyzer.setups import SETUPS, harness, orb

COST = 0.0010


def _score(base, hist, ticker, day, decided):
    c = scored_bots.conditions_at(hist["i5"], hist["i30"], replay.daily_for_day(hist["daily"], day), decided)
    read = sectors.read(ticker, (hist["i5"], hist["daily"][replay.Timeframe.Y1]), hist["sector"], decided)
    bot = scored_bots.BY_BASE[base]
    return (scored_bots.judge(bot, c, sectors.SectorRead()).stake or 0,
            scored_bots.judge(bot, c, read).stake or 0, read.points)


def trades(ticker: str) -> list[dict]:
    hist = replay.load_history(ticker)
    mod, out = SETUPS["double_bottom"], []
    h = {"i5": hist["i5"], "daily": hist["daily"][replay.Timeframe.Y1], "days": hist["days"]}
    for t in harness.run({ticker: h}, [(mod, mod.VARIANTS[0])], days=60).to_dict("records"):
        day = pd.Timestamp(t["day"])
        risk = 1 - t["stop"] / t["entry"]
        plain, scored, pts = _score("xfade-dbl-bottom", hist, ticker, day,
                                    pd.Timestamp(f"{day:%Y-%m-%d} {t['t']}", tz=asof.ET))
        out.append(dict(base="xfade-dbl-bottom", ticker=ticker, day=day, ret=t["gross_r"] * risk - COST,
                        r=t["gross_r"] - COST / risk, plain=plain, scored=scored, pts=pts))
    for day in replay.replayable_days(hist):
        bars, pc = replay.regular_bars(asof.day_bars(hist["i5"], day)), hist["prev_close"].get(day)
        win = bars.between_time("09:45", "11:30")
        if not pc or not len(win):
            continue
        rng = orb.opening_range(asof.asof_intraday(hist["i5"], win.index[0], days=2), pc, win.index[0])
        if not any(orb.gap_and_go_signal(rng, asof.asof_intraday(hist["i5"], t, days=2), float(x), t).fired
                   for t, x in win["close"].items()):
            continue
        for t in replay_scan.scan_day(hist, ticker, day).trades:
            if t["trader"] != "bot-gap-mgd" or t["exit"] is None or not t["r"]:
                continue
            ret = t["exit"] / t["entry"] - 1
            risk = abs(ret / t["r"])
            at = pd.Timestamp(f"{day:%Y-%m-%d} {t['in']}", tz=asof.ET) + sectors.BAR
            plain, scored, pts = _score("bot-gap-mgd", hist, ticker, day, at)
            out.append(dict(base="bot-gap-mgd", ticker=ticker, day=day, ret=ret - COST,
                            r=ret / risk - COST / risk, plain=plain, scored=scored, pts=pts))
    return out


if __name__ == "__main__":
    with ProcessPoolExecutor(max_workers=6) as pool:
        df = pd.DataFrame([r for rows in pool.map(trades, TICKERS) for r in rows])
    rng = np.random.default_rng(0)
    for base, g in df.groupby("base"):
        g = g.sort_values(["day", "ticker"])
        print(f"\n{base}: {len(g)} trades, {g['day'].nunique()} days, {g['day'].min():%m-%d} to {g['day'].max():%m-%d}")
        for arm, stake in (("original", pd.Series(1000, g.index)), ("no sector", g["plain"]), ("with sector", g["scored"])):
            on = stake > 0
            usd = (g["ret"] * stake)
            print(f"  {arm:12s} {on.sum():4d} trades  win {(g['r'][on] > 0).mean():4.0%}  avg {g['r'][on].mean():+.3f} R"
                  f"  ${usd.sum():+8.2f}  per $1,000 in: ${usd.sum() / stake.sum() * 1000:+.2f}"
                  f"  worst day ${usd.groupby(g['day']).sum().min():+.2f}")
        for name, s in (("weak", 0), ("medium", 1000), ("strong", 2000)):
            x = g[g["scored"] == s]
            print(f"    {name:7s} n={len(x):3d} days={x['day'].nunique():2d}  avg {x['r'].mean():+.3f} R  win {(x['r'] > 0).mean():.0%}")
        days = [x for _, x in g.groupby("day")]
        real = (g["ret"] * g["scored"]).sum() / g["scored"].sum()
        hits = 0
        for _ in range(4000):
            pool_ = np.concatenate([days[i]["scored"].to_numpy() for i in rng.permutation(len(days))])
            hits += (g["ret"].to_numpy() * pool_).sum() / pool_.sum() >= real
        print(f"    p = {hits / 4000:.2f}; sector points vs R: rank corr {g['pts'].corr(g['r'], method='spearman'):+.2f}")
