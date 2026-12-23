"""How are the scored bots' entry scores spread at the entries of the bots they copy?

Scores every bot-gap-mgd and xfade-dbl-bottom entry of the last ~60 sessions with the shipped
code (``scored_bots`` / ``sectors``, only bars closed before the entry) and prints the
percentiles the medium / strong cut-offs come from. Trade results are not looked at.

    python algolab/screens/sector_weight_2026_12_23/scores_at_entry.py
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from baseline import TICKERS
from stockanalyzer import replay, scored_bots, sectors
from stockanalyzer.analysis import asof
from stockanalyzer.setups import SETUPS, harness, orb


def entries(ticker: str) -> list[dict]:
    hist = replay.load_history(ticker)
    y1 = hist["daily"][replay.Timeframe.Y1]
    mod = SETUPS["double_bottom"]
    h = {"i5": hist["i5"], "daily": y1, "days": hist["days"]}
    fired = harness.run({ticker: h}, [(mod, mod.VARIANTS[0])], days=60).to_dict("records")
    at = [("xfade-dbl-bottom", pd.Timestamp(f"{pd.Timestamp(t['day']):%Y-%m-%d} {t['t']}", tz=asof.ET))
          for t in fired]
    for day in replay.replayable_days(hist):
        bars, pc = replay.regular_bars(asof.day_bars(hist["i5"], day)), hist["prev_close"].get(day)
        win = bars.between_time("09:45", "11:30")
        if not pc or not len(win):
            continue
        rng = orb.opening_range(asof.asof_intraday(hist["i5"], win.index[0], days=2), pc, win.index[0])
        for t, row in win.iterrows():
            if orb.gap_and_go_signal(rng, asof.asof_intraday(hist["i5"], t, days=2),
                                     float(row["close"]), t).fired:
                at.append(("bot-gap-mgd", t + sectors.BAR))
                break
    out = []
    for base, decided in at:
        day = decided.tz_localize(None).normalize()
        score = scored_bots.conditions_at(hist["i5"], hist["i30"],
                                          replay.daily_for_day(hist["daily"], day), decided)
        if score is not None:
            read = sectors.read(ticker, (hist["i5"], y1), hist["sector"], decided)
            v = scored_bots.judge(scored_bots.BY_BASE[base], score, read)
            out.append({"bot": base, "ticker": ticker, "day": day, "conditions": score, "score": v.score,
                        "sector": read.points, "why": read.reason, "tier": v.tier})
    return out


if __name__ == "__main__":
    with ProcessPoolExecutor(max_workers=6) as pool:
        df = pd.DataFrame([r for rows in pool.map(entries, TICKERS) for r in rows])
    for bot, g in df.groupby("bot"):
        print(f"{bot}: {len(g)} entries, {g['day'].nunique()} days; sector {g['why'].value_counts().to_dict()}")
        for col in ("conditions", "sector", "score"):
            print(f"  {col:10s} 10/25/50/75/90%: {g[col].quantile([.1, .25, .5, .75, .9]).round(1).tolist()}")
        print(f"  tiers now: {g['tier'].value_counts(normalize=True).round(2).to_dict()}; full 8 points "
              f"(|x| > 7): {(g['sector'].abs() > 7).mean():.0%}; "
              f"tier moved by the sector: {(g['tier'] != [scored_bots.judge(scored_bots.BY_BASE[bot], c, sectors.SectorRead()).tier for c in g['conditions']]).mean():.0%}")
