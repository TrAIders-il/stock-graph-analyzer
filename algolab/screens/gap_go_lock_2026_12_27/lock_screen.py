"""Gap & Go: does locking profit under each broken resistance beat today's exit?

PRE-REGISTERED 2026-12-27, before any result was seen. The owner's idea, from ANTC
2026-12-24 (entry ~58.26, stop 54.74, high 59.51 = +0.35R, then back under the entry):
once the trade has covered its cost and closed above a resistance, move the stop up
under that resistance, again at every new one.

Entries: the live rule (``orb.gap_and_go_signal`` at each 5-min close 09:45-11:30, first
fire of the day, ``costs.entry_check``). Every exit gets the SAME entries.

Exits (stops computed from bars up to k apply from bar k+1; stop before target in a bar;
a gap through the stop fills at the open; sold at the last regular bar's close):
- fixed      initial stop, 2R target.
- mgd        today's bot-gap-mgd: ``manage.assess_position`` itself, 2R target.
- lock       initial stop until a completed bar closes above a resistance that lies above
             the entry AND above entry + cost. Resistance = a confirmed 5-min swing high of
             today's session (``level_fade.pivot_highs``, 2 bars each side). Stop goes to
             max(level - 0.3%, entry + cost), ratchet only. Cost = $0.02 + $5 on $1,000.
             2R target.
- lock-run   lock without a target: it runs until the stop or the close.
- half       lock, plus: a high of +0.5R alone moves the stop to entry + cost. 2R target.
- half-run   half without a target.

Data: (a) archive, regular-session bars, NVDA INTC SOXL since 2020, SNDK since 2025-02;
(b) yfinance, last 60 days, 13 other tickers, chosen before running.
Pick on (a) before 2024: highest mean paired delta vs mgd. Holdout: (a) from 2024, then (b).
Judged by date (all trades of a date averaged): mean net R, paired delta vs mgd, t.
Known gaps: the archive has no pre-market bars, so rvol and EMA8 differ a little from live;
entries are at 5-min closes, live ones happen inside the bar.
"""
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from stockanalyzer import costs, manage                                   # noqa: E402
from stockanalyzer.analysis import asof                                   # noqa: E402
from stockanalyzer.analysis.engine import analyze_timeframe               # noqa: E402
from stockanalyzer.data.market_session import regular_bars                # noqa: E402
from stockanalyzer.data.schema import Timeframe                           # noqa: E402
from stockanalyzer.setups import level_fade, orb                          # noqa: E402

HERE = Path(__file__).parent
ARCHIVE = "file:C:/Users/Babani/Desktop/AI/.local/bar_archive.db?mode=ro"
OLD = ("NVDA", "INTC", "SOXL", "SNDK")
NEW = ("ANTC", "ANT", "ANTT", "SNXX", "NBIZ", "NBIS", "AMD", "AMDL", "INTW", "MU",
       "TSLA", "PLTR", "SMCI")
RULES = {"lock": (None, True), "lock-run": (None, False),
         "half": (0.5, True), "half-run": (0.5, False)}
PAD = 0.003


def load(ticker, src):
    if src == "old":
        with sqlite3.connect(ARCHIVE, uri=True) as c:
            df = pd.read_sql("select bar_time,open,high,low,close,volume from archived_bars "
                             "where ticker=? order by bar_time", c, params=(ticker,))
        df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("bar_time"), utc=True)).tz_convert(asof.ET)
        return df
    from stockanalyzer.replay import yf_intraday
    return yf_intraday(ticker, "5m", "60d")


def judge(o, h, l, c, j, entry, stop, target, stops):
    """stops[k] = stop in force on bar k (k > j)."""
    for k in range(j + 1, len(c)):
        if l[k] <= stops[k]:
            return ("stop" if stops[k] <= stop + 1e-9 else "trail"), min(stops[k], o[k]), k
        if target is not None and h[k] >= target:
            return "target", max(target, o[k]), k
    return "eod", c[-1], len(c) - 1


def day_rows(ticker, i5, day, pc):
    s = regular_bars(asof.day_bars(i5, day))
    if len(s) < 40:
        return []
    t0 = s.between_time("09:45", "11:30").index
    if not len(t0) or s["open"].iloc[0] / pc - 1 < orb.GAP_MIN_PCT:
        return []
    rng = orb.opening_range(asof.asof_intraday(i5, t0[0], 2), pc, t0[0])
    dec = None
    for t in t0:
        d = orb.gap_and_go_signal(rng, asof.asof_intraday(i5, t, 2), float(s.at[t, "close"]), t)
        if d.fired and costs.entry_check(d.entry, d.stop, d.target).ok:
            dec, j = d, s.index.get_loc(t)
            break
    if dec is None or j + 1 >= len(s):
        return []
    o, h, l, c = (s[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    n, e, init, tgt = len(s), dec.entry, dec.stop, dec.target
    risk, floor = e - init, e + 0.02 + e * costs.ACCOUNT_FEE / costs.STAKE_USD
    paths, tgts = {"fixed": np.full(n, init)}, {"fixed": tgt}
    cur, path = init, np.full(n, init)
    for k in range(j + 1, n - 1):
        rep = analyze_timeframe(asof.asof_intraday(i5, s.index[k], 2))
        reps = {Timeframe.D1: rep}
        ema8, cl = manage.intraday_readout(reps)
        for a in manage.assess_position({"entry": e, "init_stop": init, "stop": cur}, c[k], reps,
                                        None, rep.trend_change, 0, ema8_5m=ema8, intraday_close=cl):
            if a.new_stop and a.new_stop > cur:
                cur = a.new_stop
        path[k + 1] = cur
        if l[k] <= path[k]:
            break
    paths["mgd"], tgts["mgd"] = path, tgt
    for name, (arm, has_t) in RULES.items():
        cur, path = init, np.full(n, init)
        for k in range(j + 1, n - 1):
            new = cur
            if arm and h[k] >= e + arm * risk and c[k] > floor:
                new = max(new, floor)
            lv = [p for p in level_fade.pivot_highs(h[:k + 1]) if e < p < c[k]]
            if lv and c[k] > floor:
                new = max(new, floor, max(lv) * (1 - PAD))
            cur = path[k + 1] = new
        paths[name], tgts[name] = path, tgt if has_t else None
    out = []
    mfe = (h[j + 1:].max() - e) / risk
    for name in paths:
        why, px, k = judge(o, h, l, c, j, e, init, tgts[name], paths[name])
        out.append(dict(ticker=ticker, day=str(day.date()), t=s.index[j].strftime("%H:%M"), exit=name,
                        entry=e, stop=init, risk_pct=risk / e * 100, why=why, px=round(px, 4),
                        out=s.index[k].strftime("%H:%M"), mfe_r=mfe,
                        r=(px - e - costs.round_trip_cost(e)) / risk,
                        usd=costs.STAKE_USD * (px / e - 1) - costs.ACCOUNT_FEE))
    return out


def run(job):
    ticker, src, shard = job
    i5 = load(ticker, src)
    reg = regular_bars(i5)
    dates = asof.naive_dates(reg.index)
    last = reg.groupby(dates)["close"].last()
    first = reg.groupby(dates)["open"].first()
    days = [d for d in last.index if first[d] / last.shift(1)[d] - 1 >= orb.GAP_MIN_PCT]
    rows = []
    for d in days[shard::4]:
        win = i5[(i5.index >= d.tz_localize(asof.ET) - pd.Timedelta(days=5))
                 & (i5.index < d.tz_localize(asof.ET) + pd.Timedelta(days=1))]
        rows += [dict(r, src=src) for r in day_rows(ticker, win, d, float(last.shift(1)[d]))]
    return rows


if __name__ == "__main__":
    jobs = [(t, s, k) for s, ts in (("old", OLD), ("new", NEW)) for t in ts for k in range(4)]
    with ProcessPoolExecutor(10) as ex:
        rows = [r for part in ex.map(run, jobs) for r in part]
    pd.DataFrame(rows).to_csv(HERE / "trades.csv", index=False)
    print(len(rows) // 6, "entries")
