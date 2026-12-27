"""Gap & Go, second try: give the stop room until a resistance break has HELD.

PRE-REGISTERED 2026-12-27, after lock_screen.py and before any result here. The owner:
"not immediately below resistance, take more space; start with risk as every trade; once a
resistance break is secured and keeps up, move the stop". Practice it is built from: trail under
the latest higher low, not the broken level (Brian Shannon); chandelier, highest high minus
3 ATR (LeBeau); trail on VWAP, read every 30 minutes (Zarattini, Aziz, Barbon, SPY paper).

Every rule: the opening-range stop holds until the break is SECURED = two completed closes
in a row above a confirmed swing high that lies over the entry. Then, ratchet only, 2R target:
- hl       stop = latest confirmed swing low made after the entry, minus 0.5 ATR.
- hl-cost  hl, and once the high has reached +1R the stop is at least the trade's cost.
- chand    stop = highest high since the entry minus 3 ATR.
- vwap     stop = session VWAP, updated only at the :00 and :30 marks.
ATR = 14 bars of 5-min regular bars, previous session included. A stop is only moved to a
price under the last close. Controls: fixed, mgd, lock on the same entries (lock_screen.py).

Data: the 364 seen entries (A before 2024, B from 2024, C 13 tickers) and D = 26 UNSEEN tickers,
last 60 days. RULE: a variant replaces `lock` only if its mean net R beats `lock` in A, B and D,
and beats `mgd` in D. If several do, the highest paired delta vs mgd over A+B. If none
does, nothing ships.
"""
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path[:0] = [".", str(Path(__file__).parent)]
import lock_screen as L                                                   # noqa: E402
from stockanalyzer import costs                                           # noqa: E402
from stockanalyzer.analysis.indicators import atr                         # noqa: E402

HERE = Path(__file__).parent
UNSEEN = ("AVGO", "ARM", "MRVL", "ORCL", "APP", "COIN", "MSTR", "HOOD", "CRWV", "IREN", "RKLB",
          "IONQ", "OKLO", "HIMS", "SOFI", "RIVN", "SHOP", "NFLX", "META", "GOOGL", "DELL",
          "VRT", "ASTS", "RDDT", "UPST", "AFRM")
NAMES = ("hl", "hl-cost", "chand", "vwap")


def paths(s, a, vwap, j, e, init):
    h, low, c = (s[x].to_numpy(float) for x in ("high", "low", "close"))
    n, risk = len(s), e - init
    floor = e + costs.PER_SHARE + e * costs.ACCOUNT_FEE / costs.STAKE_USD
    out = {x: np.full(n, init) for x in NAMES}
    cur, secured = dict.fromkeys(NAMES, init), False
    for k in range(j + 1, n - 1):
        if not secured and k - 1 > j:
            piv = [p for p in L.level_fade.pivot_highs(h[:k]) if p > e]
            secured = any(c[k - 1] > p and c[k] > p for p in piv)
        if secured:
            lows = [low[i] for i in range(j + 1, k - 1)
                    if i - 2 >= j and low[i] <= low[i - 2:i].min() and low[i] < low[i + 1:i + 3].min()]
            want = {x: init for x in NAMES}
            if lows:
                want["hl"] = want["hl-cost"] = lows[-1] - 0.5 * a[k]
            if h[j + 1:k + 1].max() >= e + risk:
                want["hl-cost"] = max(want["hl-cost"], floor)
            want["chand"] = h[j + 1:k + 1].max() - 3 * a[k]
            if s.index[k].minute in (25, 55):
                want["vwap"] = vwap[k]
            for x in NAMES:
                if cur[x] < want[x] < c[k]:
                    cur[x] = want[x]
        for x in NAMES:
            out[x][k + 1] = cur[x]
    return out


def judge_ticker(job):
    ticker, src, rows = job
    if rows is None:
        rows = [r for k in range(4) for r in L.run((ticker, src, k))]
    if not rows:
        return []
    out = [dict(r, src=src) for r in rows if r["exit"] in ("fixed", "mgd", "lock")]
    reg = L.regular_bars(L.load(ticker, src))
    a = atr(reg["high"], reg["low"], reg["close"], 14)
    for r in [r for r in rows if r["exit"] == "fixed"]:
        s = reg.loc[r["day"]]
        j = list(s.index.strftime("%H:%M")).index(r["t"])
        tp = (s["high"] + s["low"] + s["close"]) / 3
        vwap = ((tp * s["volume"]).cumsum() / s["volume"].cumsum()).to_numpy(float)
        e, init = r["entry"], r["stop"]
        o, h, low, c = (s[x].to_numpy(float) for x in ("open", "high", "low", "close"))
        for name, p in paths(s, a.loc[s.index].to_numpy(float), vwap, j, e, init).items():
            why, px, k = L.judge(o, h, low, c, j, e, init, e + 2 * (e - init), p)
            out.append(dict(r, src=src, exit=name, why=why, px=round(px, 4),
                            out=s.index[k].strftime("%H:%M"),
                            r=(px - e - costs.round_trip_cost(e)) / (e - init),
                            usd=costs.STAKE_USD * (px / e - 1) - costs.ACCOUNT_FEE))
    return out


def table(T):
    T["set"] = np.where(T.src == "unseen", "D unseen 60d", np.where(T.src == "new", "C seen 60d",
                        np.where(T.day < "2024", "A <2024", "B 2024+")))
    for name, g in [*T.groupby("set"), ("A+B+C+D", T)]:
        w = g.pivot_table(index=["ticker", "day"], columns="exit", values="r")
        print(f"\n== {name}: {len(w)} entries, {w.index.get_level_values(1).nunique()} dates")
        for x in ("fixed", "mgd", "lock", *NAMES):
            q, txt = g[g.exit == x], ""
            for ref in ("mgd", "lock", "fixed"):
                d = (w[x] - w[ref]).groupby("day").mean()
                t = d.mean() / (d.std() / len(d) ** .5) if d.std() else 0
                txt += f"  vs {ref} {d.mean():+.3f} (t {t:+.1f})"
            print(f"{x:8} win {100 * (q.usd > 0).mean():3.0f}%  avgR {q.r.mean():+.3f}  "
                  f"$/trade {q.usd.mean():+6.2f}{txt}")


if __name__ == "__main__":
    seen = pd.read_csv(HERE / "trades.csv")
    jobs = [(t, s, g.to_dict("records")) for (t, s), g in seen.groupby(["ticker", "src"])]
    jobs += [(t, "unseen", None) for t in UNSEEN]
    with ProcessPoolExecutor(8) as ex:
        T = pd.DataFrame([r for part in ex.map(judge_ticker, jobs) for r in part])
    T.to_csv(HERE / "room_trades.csv", index=False)
    table(T)
    print(T[(T.ticker == "ANTC") & (T.day == "2026-12-24")][["exit", "why", "px", "out", "usd"]].to_string())
