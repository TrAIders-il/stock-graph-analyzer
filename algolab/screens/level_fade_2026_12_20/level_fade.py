"""Level fade: 52-week extreme + round number -> fade it, trail the pullback.

The user's idea (2026-12-20), written down before the first run:

- LEVELS (on the underlying stock, never the ETF): the 52-week high H / low L from
  daily bars strictly before today (a stock listed < 1 year ago, e.g. ANT since
  2026-11-19, uses its whole history = all-time). It must sit near a ROUND number:
  step $5 for a $10-1000 stock, $1 for $5-10, $0.50 for $1-5. Confluence = the
  nearest round number lies within ``PROX`` (1.5%) of the extreme. Zone =
  [min(extreme, round), max(extreme, round)].
- SIDE: fade the edge. Near the high -> SHORT (the repo trades that as a long in the
  inverse ETF); near the low -> LONG. No confirmation candle.
- ENTRY: a resting order ``NEAR`` (0.2%) before the zone: short at zone_low*(1-0.2%),
  long at zone_high*(1+0.2%). It fills when a bar trades through it; if the session
  OPENS between the entry and the far side of the zone, it fills at the open; opening
  beyond the zone = the edge is already broken, no trade (see ``OPEN_RULE``: the
  first run used "beyond the stop", corrected after it). New entries 09:30-15:00 only, one
  trade per side per ticker per day.
- STOP: ``STOP`` (1% or 2%) beyond the far side of the zone. Stop-first: a bar that
  reaches both the stop and a better price counts as the stop.
- EXIT (the trail): stage 1, the hard stop. Once the open profit reaches +1R the
  stop moves to the entry (breakeven). Stage 2 then tightens it only, at checkpoints:
    * ``be``     reference: breakeven only, rest at the close;
    * ``pivot``  beyond each confirmed 5-min pivot (2 bars each side) made after the
                 entry: a short's stop above the newest pivot HIGH + pad;
    * ``broken`` beyond the newest support the move has BROKEN: a short whose bar
                 closes below a session pivot LOW (made before or after entry)
                 moves its stop to that level + pad (a broken support is the new
                 resistance). Long mirrors both.
  pad = 0.3% of price. Anything left is closed at the 15:55 bar close (day trade).
- COST: $0.02/share round trip on the underlying (the harness's flat spread).
  R carries over to a 2x ETF, costs do not.

A secondary level set, pre-registered here too: the 20-session high/low instead of
52 weeks (``lvl=20d``), to see whether the 52-week part matters (and because SNDK
spent the whole month far from its 52-week extremes).

Pass rule (setup-lab default): >= 8 trades, avg net R > 0 in both halves, > 0 with
the best day removed, > 0 per ticker; and it should beat a random-entry null (same
day, same side, same stop %, same exit). With 3 tickers x 21 sessions, n will be far
below that: this is a look, not a verdict.

    .venv/Scripts/python.exe algolab/screens/level_fade_2026_12_20/level_fade.py ANT SNDK NVDA
        [--since 2026-11-19] [--trades] [--day 2026-12-17 --ticker ANT] [--null 200]
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from stockanalyzer import replay  # noqa: E402

SPREAD = 0.02
PROX = 0.015
NEAR = 0.002
PAD = 0.003
BE_AT = 1.0
LAST_ENTRY = "15:00"
# Which open counts as "the edge is already broken". Pre-registered: beyond the STOP.
# Fixed after the first run (2026-12-20): beyond the far side of the ZONE. The first
# rule filled gaps that had already gone through the level, with the stop cents away
# (NVDA 11-20: open 143.57 under the 145.00-145.71 zone, stop 143.55).
OPEN_RULE = "zone"
FLAT_AT = "15:55"
OUT = Path(__file__).with_name("trades.csv")


@dataclass(frozen=True)
class Variant:
    lvl: str        # "52w" | "20d"
    stop: float     # beyond the zone, fraction
    trail: str      # "be" | "pivot" | "broken"

    @property
    def name(self) -> str:
        return f"{self.lvl}-s{self.stop * 100:g}-{self.trail}"


VARIANTS = [Variant(l, s, t) for l in ("52w", "20d") for s in (0.01, 0.02)
            for t in ("be", "pivot", "broken")]


def round_step(price: float) -> float:
    if price >= 10:
        return 5.0
    if price >= 5:
        return 1.0
    return 0.5


def zone(extreme: float) -> tuple[float, float, float] | None:
    """(zone_low, zone_high, round) or None when no round number is near."""
    step = round_step(extreme)
    r = round(extreme / step) * step
    if abs(r - extreme) / extreme > PROX:
        return None
    return min(r, extreme), max(r, extreme), r


def load(ticker: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    import yfinance as yf
    i5 = replay.yf_intraday(ticker, "5m", "60d")
    reg = i5.between_time("09:30", "16:00", inclusive="left")
    d = yf.Ticker(ticker).history(period="2y", interval="1d", auto_adjust=False)
    d = d.rename(columns=str.lower)[["open", "high", "low", "close"]]
    d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
    return reg, d


def pivots(h: np.ndarray, l: np.ndarray, k: int, w: int = 2):
    """Confirmed pivots as of bar k's close: lists of (bar, price) for highs / lows."""
    ph, pl = [], []
    for i in range(w, k - w + 1):
        if h[i] >= h[i - w:i].max() and h[i] > h[i + 1:i + w + 1].max():
            ph.append((i, h[i]))
        if l[i] <= l[i - w:i].min() and l[i] < l[i + 1:i + w + 1].min():
            pl.append((i, l[i]))
    return ph, pl


def simulate(sess: pd.DataFrame, side: int, j: int, entry: float, stop: float, trail: str):
    """Side +1 long / -1 short, filled on bar j. Returns (gross R, exit time, why, log)."""
    o, h, l, c = (sess[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    t = sess.index.strftime("%H:%M")
    risk = abs(entry - stop)
    log = []

    def adverse(k):  # worst price of bar k for the position
        return l[k] if side > 0 else h[k]

    def favour(k):
        return h[k] if side > 0 else l[k]

    def hit(k, s):
        return (l[k] <= s) if side > 0 else (h[k] >= s)

    def r_of(px):
        return side * (px - entry) / risk

    cur, armed, used = stop, False, set()
    if hit(j, cur):
        return -1.0, t[j], "stop (fill bar)", log
    n = len(sess)
    for k in range(j, n):
        if k > j and hit(k, cur):
            px = min(cur, o[k]) if side > 0 else max(cur, o[k])   # gap through = open
            why = "trail" if armed and r_of(cur) > 1e-9 else ("breakeven" if armed else "stop")
            return r_of(px), t[k], why, log
        if t[k] >= FLAT_AT:
            return r_of(c[k]), t[k], "close", log
        # update at this bar's close, effective from the next bar
        if not armed and r_of(favour(k)) >= BE_AT:
            armed, cur = True, entry
            log.append(f"{t[k]} +{BE_AT:g}R touched -> stop to breakeven {entry:.2f}")
        if armed and trail != "be":
            ph, pl = pivots(h, l, k)
            new = None
            if trail == "pivot":
                pts = [p for i, p in (ph if side < 0 else pl) if i > j]
                if pts:
                    new = pts[-1] * (1 + PAD) if side < 0 else pts[-1] * (1 - PAD)
            else:  # broken support (short) / broken resistance (long)
                lv = [(i, p) for i, p in (pl if side < 0 else ph)]
                broken = [p for i, p in lv if (c[k] < p if side < 0 else c[k] > p) and (i, p) not in used]
                if broken:
                    p = min(broken) if side < 0 else max(broken)   # the deepest one broken
                    used.update((i, q) for i, q in lv if q == p)
                    new = p * (1 + PAD) if side < 0 else p * (1 - PAD)
            if new is not None and ((side < 0 and new < cur) or (side > 0 and new > cur)):
                log.append(f"{t[k]} checkpoint -> stop {new:.2f} ({r_of(new):+.2f}R)")
                cur = new
    return r_of(c[-1]), t[-1], "close", log


def day_setups(reg: pd.DataFrame, daily: pd.DataFrame, day: pd.Timestamp, lvl: str):
    """[(side, zone_low, zone_high, round, extreme)] for this session, from bars before it."""
    prior = daily[daily.index < day]
    if lvl == "52w":
        prior = prior.iloc[-252:]
    else:
        prior = prior.iloc[-20:]
    if len(prior) < (1 if lvl == "52w" else 20):
        return []
    out = []
    hi, lo = float(prior["high"].max()), float(prior["low"].min())
    z = zone(hi)
    if z:
        out.append((-1, *z, hi))
    z = zone(lo)
    if z:
        out.append((+1, *z, lo))
    return out


def run_day(sess: pd.DataFrame, setups, v: Variant, rng=None):
    """Trades of one session for one variant. rng -> random-entry null instead."""
    o, h, l = (sess[x].to_numpy(float) for x in ("open", "high", "low"))
    t = sess.index.strftime("%H:%M")
    res = []
    for side, zl, zh, rnd, ext in setups:
        if side < 0:
            entry, stop = zl * (1 - NEAR), zh * (1 + v.stop)
        else:
            entry, stop = zh * (1 + NEAR), zl * (1 - v.stop)
        edge = stop if OPEN_RULE == "stop" else (zh if side < 0 else zl)
        if (side < 0 and o[0] > edge) or (side > 0 and o[0] < edge):
            continue                                       # opened through the edge
        j = fill = None
        for k in range(len(sess)):
            if t[k] > LAST_ENTRY:
                break
            if k == 0 and ((side < 0 and o[0] >= entry) or (side > 0 and o[0] <= entry)):
                j, fill = 0, o[0]
                break
            if (side < 0 and h[k] >= entry) or (side > 0 and l[k] <= entry):
                j, fill = k, entry
                break
        if j is None:
            continue
        if rng is not None:                                 # null: same day/side/risk %, random bar
            last = int(np.searchsorted(t, LAST_ENTRY, side="right")) - 1
            j = int(rng.integers(0, max(last, 1)))
            fill2 = float(sess["close"].iloc[j])
            pct = abs(fill - stop) / fill
            stop = fill2 * (1 + pct) if side < 0 else fill2 * (1 - pct)
            fill = fill2
            j = j + 1 if j + 1 < len(sess) else j          # filled at bar j close -> manage from j+1
            gross, tx, why, log = simulate(sess, side, j, fill, stop, v.trail)
        else:
            gross, tx, why, log = simulate(sess, side, j, fill, stop, v.trail)
        risk = abs(fill - stop)
        net = gross - SPREAD / risk
        res.append(dict(variant=v.name, side="short" if side < 0 else "long", entry_t=t[j],
                        fill=round(fill, 2), stop=round(stop, 2), level=round(ext, 2),
                        round_no=rnd, exit_t=tx, why=why, gross_r=round(gross, 3),
                        net_r=round(net, 3), risk_pct=round(100 * risk / fill, 2), log=log))
    return res


def sessions(reg: pd.DataFrame, since: str | None, until: str | None = None):
    days = sorted(set(reg.index.tz_localize(None).normalize()))
    if since:
        days = [d for d in days if d >= pd.Timestamp(since)]
    if until:
        days = [d for d in days if d < pd.Timestamp(until)]
    for d in days:
        s = reg[reg.index.tz_localize(None).normalize() == d]
        if len(s) >= 60:
            yield d, s


def summarise(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for v, g in df.groupby("variant", sort=False):
        g = g.sort_values("date")
        n, days = len(g), g["date"].nunique()
        byday = g.groupby("date")["net_r"].sum()
        half = len(g) // 2
        rows.append(dict(variant=v, n=n, days=days, win=f"{(g.net_r > 0).mean():.0%}",
                         avg_net=round(g.net_r.mean(), 2), total=round(g.net_r.sum(), 2),
                         half1=round(g.net_r.iloc[:half].mean(), 2) if half else np.nan,
                         half2=round(g.net_r.iloc[half:].mean(), 2),
                         no_best_day=round((byday.sum() - byday.max()) / max(n - (g.date == byday.idxmax()).sum(), 1), 2),
                         per_ticker=" ".join(f"{k}:{x.net_r.mean():+.2f}({len(x)})"
                                             for k, x in g.groupby("ticker"))))
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tickers", nargs="+")
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None, help="exclusive")
    ap.add_argument("--trades", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--day", default=None)
    ap.add_argument("--ticker", default=None)
    ap.add_argument("--null", type=int, default=0)
    ap.add_argument("--open-rule", choices=("zone", "stop"), default="zone")
    a = ap.parse_args()
    global OPEN_RULE
    OPEN_RULE = a.open_rule
    pd.set_option("display.width", 220)
    pd.set_option("display.max_columns", 30)
    data = {tk: load(tk) for tk in a.tickers}

    if a.day:                                             # one day, verbose
        tk = a.ticker or a.tickers[0]
        reg, daily = data[tk]
        d = pd.Timestamp(a.day)
        sess = reg[reg.index.tz_localize(None).normalize() == d]
        for v in VARIANTS:
            st = day_setups(reg, daily, d, v.lvl)
            if v.stop == 0.01 and v.trail == "be":
                print(f"\n{tk} {a.day} {v.lvl} levels: " + "; ".join(
                    f"{'short' if s < 0 else 'long'} zone {zl:.2f}-{zh:.2f} (extreme {e:.2f}, round {r:g})"
                    for s, zl, zh, r, e in st) or "none near a round number")
            for r in run_day(sess, st, v):
                print(f"  {v.name:18s} {r['side']} {r['entry_t']} @ {r['fill']} stop {r['stop']} "
                      f"-> {r['exit_t']} {r['why']} {r['gross_r']:+.2f}R (net {r['net_r']:+.2f})")
                for line in r["log"]:
                    print(f"      {line}")
        return

    rows = []
    for tk, (reg, daily) in data.items():
        for d, sess in sessions(reg, a.since, a.until):
            for v in VARIANTS:
                for r in run_day(sess, day_setups(reg, daily, d, v.lvl), v):
                    r.update(ticker=tk, date=d.date())
                    rows.append(r)
    df = pd.DataFrame(rows)
    if df.empty:
        print("no trades")
        return
    df.drop(columns="log").to_csv(a.out or OUT, index=False)
    summ = summarise(df)

    if a.null:
        rng = np.random.default_rng(7)
        pvals, nullmean = {}, {}
        for v in VARIANTS:
            real = df[df.variant == v.name]
            if real.empty:
                continue
            means = []
            for _ in range(a.null):
                rs = []
                for (tk, dt), _g in real.groupby(["ticker", "date"]):
                    reg, daily = data[tk]
                    d = pd.Timestamp(dt)
                    sess = reg[reg.index.tz_localize(None).normalize() == d]
                    rs += [x["net_r"] for x in run_day(sess, day_setups(reg, daily, d, v.lvl), v, rng)]
                means.append(np.mean(rs) if rs else 0)
            pvals[v.name] = round(float(np.mean(np.array(means) >= real.net_r.mean())), 3)
            nullmean[v.name] = round(float(np.mean(means)), 2)
        summ["null_avg"] = summ["variant"].map(nullmean)
        summ["null_p"] = summ["variant"].map(pvals)

    print(summ.to_string(index=False))
    if a.trades:
        cols = ["variant", "ticker", "date", "side", "level", "round_no", "entry_t", "fill",
                "stop", "risk_pct", "exit_t", "why", "gross_r", "net_r"]
        print()
        print(df[cols].sort_values(["variant", "date", "ticker"]).to_string(index=False))


if __name__ == "__main__":
    main()
