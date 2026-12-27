"""Trading rules of the long-term portfolio bots, on finished daily bars.

Pure functions over a plain-dict account state; no I/O. The rules are a copy of the
paper accounts that ran outside the app since October / November 2026; only the cost
of a trade differs (see below).

Two kinds of bot:

* **Rebound Select 50** (``kind="rebound"``): a stock that gaps up 2%+ over its prior
  close, closes above its open and is still under its 200-day average, with all three
  grade points (20%+ under the 200d average, volume at most its prior 20-day average,
  SPY up less than 7.85% in 20 days). Bought at the next open with the free cash split
  over that day's picks, max 50% of the account and ``MAX_ENTRY_USD`` each. Stop 2 ATR under the entry,
  trailing 3 ATR under the highest close, sold after 20 days.
* **Momentum** (``kind="momentum"``): the 10 stocks with the biggest 9-month
  (189-day) gain, re-picked at each month's last close and traded at the next open;
  stayers kept, leavers sold, their cash split over the newcomers.
  **Momentum 3 Markets** does that in the S&P 500, the S&P 400 and Tel Aviv, a third
  of the account each, reset to thirds at each part's re-pick.

Costs: the broker fee of the whole app, ``costs.ORDER_FEE`` ($2.50) on every order: a buy,
a sale, a top-up or a trim, in every market; no other slippage. A buy's fee comes out of
the money set aside for it, so ``size`` is what the position cost and its P&L is net of
both fees. (The history from before the accounts were added here paid $0.02 a share on US
sales instead, and stays as it was.)

No order is so small that fees eat it: they may take at most ``MAX_FEE_SHARE`` (2%) of
the money. A new position pays two fees, so it is at least ``MIN_BUY`` ($250); a top-up
or a trim pays one, so it is at least ``MIN_ADJUST`` ($125). Smaller ones are not made and
the cash waits.

No position is too big either: a buy or a top-up never takes what was paid for a stock over
``costs.MAX_ENTRY_USD`` ($2,000); the cash that leaves over waits. A position that grew past
it is kept. Every account has ``costs.CAPITAL_USD`` ($10,000), like the day-trade bots; one
that started with more is scaled down once (``resize``), its returns unchanged.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from stockanalyzer.costs import MAX_ENTRY_USD, ORDER_FEE

STOP_ATR, TRAIL_ATR, MAX_DAYS = 2.0, 3.0, 20
MAX_FEE_SHARE = 0.02           # fees may take at most this share of an order's money
MIN_BUY = 2 * ORDER_FEE / MAX_FEE_SHARE      # $250: a new position pays to buy and to sell
MIN_ADJUST = ORDER_FEE / MAX_FEE_SHARE       # $125: a top-up or a trim is one order
GAP = 1.02                     # rebound: open at least 2% over the prior close
MOM_CASH = 0.01                # momentum: idle cash above 1% of the account is reinvested
TOP, LOOK = 10, 189            # momentum: top 10 by the 189-day (9-month) gain
JUMP = 0.6                     # Tel Aviv: a one-day move this big = broken data (unit change)
MARKETS = ("ta", "us", "sp400")   # Momentum 3 Markets parts, in processing order on a shared date


# ----------------------------------------------------------------------------- indicators
def indicators(df: pd.DataFrame, spy_r20: pd.Series) -> pd.DataFrame:
    """Adds the rebound columns to a daily frame (open, high, low, close, volume)."""
    c, o = df["close"], df["open"]
    tr = pd.concat([df["high"] - df["low"], (df["high"] - c.shift()).abs(),
                    (df["low"] - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    s200 = c.rolling(200).mean()
    df["sma200"] = s200
    df["B"] = ((o > c.shift(1) * GAP) & (c > o) & (c < s200)).fillna(False)
    df["below200"] = c / s200 - 1
    df["vol_ratio"] = df["volume"] / df["volume"].rolling(20).mean().shift(1)
    r20 = spy_r20.reindex(df.index).fillna(0)
    df["spy_r20"] = r20
    df["grade"] = ((df["below200"] <= -0.20).astype(int) + (df["vol_ratio"] <= 1.0).astype(int)
                   + (r20 < 0.0785).astype(int))
    df["B_g3"] = df["B"] & (df["grade"] >= 3)
    df["calm"] = -(df["atr"] / c).fillna(1)
    return df


def spy_r20(spy: pd.DataFrame) -> pd.Series:
    return spy["close"] / spy["close"].shift(20) - 1


# ----------------------------------------------------------------------------- shared
def _sell(st: dict, p: dict, day: str, px: float, why: str, ev: list) -> None:
    got = p["shares"] * px - ORDER_FEE
    st["cash"] += got
    t = dict(tk=p["tk"], signal_day=p.get("signal_day", ""), buy_day=p["buy_day"], buy_px=p["entry"],
             sell_day=day, sell_px=px, size=p["size"], why=why,
             pct=(px / p["entry"] - 1) * 100, pnl=got - p["size"])
    st.setdefault("closed", []).append(t)
    ev.append(dict(kind="sell", **t))


def equity(st: dict) -> float:
    """Cash + money set aside for tomorrow's buys + holdings at the last close."""
    if "parts" in st:
        return st["cash"] + sum(part_value(pt) for pt in st["parts"].values())
    return st["cash"] + sum(q["size"] for q in st.get("plan", [])) + sum(
        p["shares"] * p.get("last", p["entry"]) for p in st["positions"])


def resize(st: dict, capital: float) -> None:
    """Scale an account to ``capital`` of starting cash, history included: every dollar
    amount and share count by the same factor, so all its returns stay as they were."""
    k = capital / st["start_cash"]
    parts = st.get("parts", {}).values()
    rows = [(st, ("cash",))]
    rows += [(p, ("shares", "size")) for p in st.get("positions", [])]
    rows += [(p, ("shares", "size")) for pt in parts for p in pt["positions"]]
    rows += [(q, ("size",)) for q in st.get("plan", [])]
    rows += [(t, ("size", "pnl")) for t in st.get("closed", [])]
    rows += [(e, ("size", "pnl", "amount")) for day in st.get("events", {}).values() for e in day]
    rows += [(r, ("equity", "cash", *MARKETS)) for r in st.get("equity", [])]
    for row, keys in rows:
        for key in keys:
            if row.get(key) is not None:
                row[key] *= k
    st["start_cash"] = capital


def is_month_end(day: pd.Timestamp) -> bool:
    return (day + pd.offsets.BDay(1)).month != day.month


def _pay_dividends(st: dict, positions: list, div, ev: list, usd=lambda x: x, mkt: str | None = None) -> None:
    for p in positions:
        d = div(p["tk"])
        if d:
            st["cash"] += p["shares"] * usd(d)
            ev.append(dict(kind="dividend", tk=p["tk"], amount=p["shares"] * usd(d),
                           **({"mkt": mkt} if mkt else {})))


# ----------------------------------------------------------------------------- rebound
def step_rebound(st: dict, day: str, bar, div) -> list[dict]:
    """One finished day: dividends, yesterday's planned buys at today's open, then stops,
    the trailing stop and the time limit. bar(tk) -> dict(open, high, low, close, atr);
    div(tk) -> cash dividend per share going ex today. Returns the day's events."""
    ev: list[dict] = []
    _pay_dividends(st, st["positions"], div, ev)
    for q in st["plan"]:
        b = bar(q["tk"])
        entry = b["open"] if b else float("nan")
        if not entry > 0:                             # no price today: give the cash back
            st["cash"] += q["size"]
            ev.append(dict(kind="skip", tk=q["tk"], why="no opening price"))
            continue
        size = q["size"]
        stop = entry - STOP_ATR * q["atr"]
        st["positions"].append(dict(tk=q["tk"], signal_day=q["signal_day"], buy_day=day,
                                    entry=entry, shares=(size - ORDER_FEE) / entry, size=size,
                                    stop=stop, init_stop=stop, hi_close=entry, days=-1,
                                    score=q.get("rank"), why_in=q.get("why", ""),
                                    trail=TRAIL_ATR, max_days=MAX_DAYS))
        ev.append(dict(kind="buy", tk=q["tk"], price=entry, size=size, stop=stop))
    st["plan"] = []
    keep = []
    for p in st["positions"]:
        b = bar(p["tk"])
        p["days"] += 1
        px = why = None
        if b["low"] <= p["stop"]:
            px = min(b["open"], p["stop"])
            why = ("opened below the stop" if b["open"] < p["stop"] else
                   "initial stop hit" if p["stop"] <= p["init_stop"] else "trailing stop hit")
        else:
            p["hi_close"] = max(p["hi_close"], b["close"])
            new = max(p["stop"], p["hi_close"] - p.get("trail", TRAIL_ATR) * b["atr"])
            if new > p["stop"] + 1e-9:
                ev.append(dict(kind="stop_up", tk=p["tk"], old=p["stop"], new=new))
            p["stop"] = new
            if p["days"] >= p.get("max_days", MAX_DAYS):
                px, why = b["close"], f"{p.get('max_days', MAX_DAYS)}-day limit (sold at the close)"
        p["last"] = b["close"]
        if px is None:
            keep.append(p)
            continue
        _sell(st, p, day, px, why, ev)
    st["positions"] = keep
    return ev


def plan_rebound(st: dict, day: str, cands: list[dict], conc: float) -> None:
    """cands: today's signals (tk, rank, atr). The free cash is split evenly over them, max
    equity x conc and MAX_ENTRY_USD each, best rank first; fills st['plan'] for the next open."""
    eq = equity(st)
    held = {p["tk"] for p in st["positions"]}
    cands = sorted((c for c in cands if c["tk"] not in held), key=lambda c: c["rank"], reverse=True)
    each = min(eq * conc, st["cash"] / len(cands), MAX_ENTRY_USD) if cands else 0.0
    st["plan"], st["skipped"] = [], []
    for j, c in enumerate(cands):
        size = min(each, st["cash"])
        if size < MIN_BUY:
            st["skipped"] = [x["tk"] for x in cands[j:]]
            break
        st["cash"] -= size
        st["plan"].append(dict(c, signal_day=day, size=size))


def rebound_candidates(frames: dict, day, sig: str = "B_g3") -> list[dict]:
    out = []
    for tk, df in frames.items():
        if tk == "SPY" or day not in df.index:
            continue
        r = df.loc[day]
        if not r[sig]:
            continue
        prev = df["close"].iloc[df.index.get_loc(day) - 1]
        why = (f"rebound: opened {(r['open'] / prev - 1) * 100:+.1f}% over the prior close, closed "
               f"{(r['close'] / r['open'] - 1) * 100:+.1f}% above the open, "
               f"{abs(r['close'] / r['sma200'] - 1) * 100:.0f}% under its 200d avg; grade 3: volume "
               f"{r['vol_ratio']:.1f}x normal, SPY {r['spy_r20'] * 100:+.1f}% in 20 days")
        out.append(dict(tk=tk, rank=float(r["calm"]), atr=float(r["atr"]), close=float(r["close"]), why=why))
    return out


# ----------------------------------------------------------------------------- momentum
def step_momentum(st: dict, day: str, bar, div) -> list[dict]:
    """One finished day: dividends, then at the open the planned sales (leavers), the cash
    split evenly over the newcomers (or, on any day, idle cash above 1% of the account
    spread over all holdings), then the closes."""
    ev: list[dict] = []
    _pay_dividends(st, st["positions"], div, ev)
    mp = st.get("mom_plan")
    new = []
    if mp:
        keep = []
        for p in st["positions"]:
            if p["tk"] in mp["sell"]:
                _sell(st, p, day, bar(p["tk"])["open"], "dropped out of the top list (sold at the open)", ev)
            else:
                keep.append(p)
        st["positions"] = keep
        held = {p["tk"] for p in st["positions"]}
        new = [tk for tk in mp["buy"] if tk not in held and bar(tk)["open"] > 0]
        st["mom_plan"] = None
    eq0 = st["cash"] + sum(p["shares"] * bar(p["tk"])["open"] for p in st["positions"])
    if new or (st["positions"] and st["cash"] > MOM_CASH * eq0):
        got = new or [p["tk"] for p in st["positions"]]
        each = st["cash"] / len(got)
        if each < (MIN_BUY if new else MIN_ADJUST):   # too small for its fees: the cash waits
            got = []
        for tk in got:
            px = bar(tk)["open"]
            p = next((p for p in st["positions"] if p["tk"] == tk), None)
            size = min(each, MAX_ENTRY_USD - (p["size"] if p else 0.0))
            if p is not None and size < MIN_ADJUST:   # already as big as an entry may be
                continue
            st["cash"] -= size
            if p is None:
                info = (mp or {}).get("why", {}).get(tk, "")
                st["positions"].append(dict(tk=tk, signal_day=(mp or {}).get("day", ""), buy_day=day, entry=px,
                                            shares=(size - ORDER_FEE) / px, size=size, last=px, days=0, why_in=info))
                ev.append(dict(kind="buy", tk=tk, price=px, size=size, why=info))
            else:                                     # top-up: average the entry price
                more = (size - ORDER_FEE) / px
                p["entry"] = (p["shares"] * p["entry"] + more * px) / (p["shares"] + more)
                p["shares"] += more
                p["size"] += size
                ev.append(dict(kind="topup", tk=tk, price=px, size=size))
    for p in st["positions"]:
        p["last"] = bar(p["tk"])["close"]
        p["days"] = p.get("days", 0) + (p["buy_day"] != day)
    return ev


def momentum_scores(frames: dict, day, look: int = LOOK) -> list[tuple[float, str]]:
    """(gain over `look` trading days, ticker), biggest first; only stocks that traded in
    the last 5 days and have the full look-back."""
    out = []
    for tk, df in frames.items():
        if tk == "SPY" or day not in df.index:
            continue
        j = df.index.get_loc(day)
        c = df["close"].to_numpy(float)
        if j < look or not (c[j] > 0 and c[j - look] > 0):
            continue
        h, lo_ = df["high"].to_numpy(float), df["low"].to_numpy(float)
        lo = max(j - 4, 1)
        if not ((h[lo:j + 1] != lo_[lo:j + 1]) | (c[lo:j + 1] != c[lo - 1:j])).any():
            continue
        out.append((c[j] / c[j - look] - 1, tk))
    return sorted(out, reverse=True)


def plan_momentum(st: dict, day: str, ranked: list[tuple[float, str]], top: int = TOP) -> None:
    """At a re-pick close: tomorrow's sales (holdings out of the top list) and buys (newcomers)."""
    pick = [tk for _x, tk in ranked[:top]]
    held = [p["tk"] for p in st["positions"]]
    gain = {tk: x for x, tk in ranked}
    st["mom_plan"] = dict(day=day, sell=[tk for tk in held if tk not in pick],
                          buy=[tk for tk in pick if tk not in held],
                          why={tk: f"#{k + 1}: {gain[tk] * 100:+.0f}% in 9 months" for k, tk in enumerate(pick)})
    st["last_pick"] = day
    st["ranking"] = [dict(tk=tk, gain=x * 100) for x, tk in ranked[:top + 10]]


def momentum_repick(st: dict, day: pd.Timestamp, ranked: list[tuple[float, str]], top: int = TOP) -> None:
    """Re-pick at the last close of each month, or the first close after a missed month end."""
    month = day.to_period("M")
    missed = pd.Period(st["pick_for"], "M") < month - 1
    end = is_month_end(day)
    if st.get("need_pick") or end or missed:
        plan_momentum(st, day.strftime("%Y-%m-%d"), ranked, top)
        st["pick_for"] = str(month if end else month - 1)
        st["need_pick"] = False
    else:                                             # today's ranking, for the page
        st["ranking"] = [dict(tk=tk, gain=x * 100) for x, tk in ranked[:top + 10]]


# ----------------------------------------------------------------------------- 3 markets
def fix_units(df: pd.DataFrame) -> pd.DataFrame:
    """Yahoo sometimes switches a Tel Aviv stock between agorot and shekels (a one-day x100
    or /100 jump). Rescale everything before the switch to the newer unit."""
    df = df.copy()
    c = df["close"].where(df["close"] > 0)
    r = c / c.shift(1)
    cols = [k for k in ("open", "high", "low", "close", "dividend") if k in df]
    for d in r.index[(r > 50) | (r < 0.02)]:
        df.loc[df.index < d, cols] *= 100.0 if r[d] > 50 else 0.01
    return df


def market_scores(fr: dict, day, guard: bool) -> list[tuple[float, str]]:
    """momentum_scores; with guard (Tel Aviv) without stocks whose last 9 months hold a
    one-day close move over 60% (broken units)."""
    out = []
    for x, tk in momentum_scores(fr, day, LOOK):
        if guard:
            c = fr[tk]["close"].loc[:day].to_numpy(float)[-LOOK - 1:]
            c = c[c > 0]
            if len(c) > 1 and np.abs(c[1:] / c[:-1] - 1).max() > JUMP:
                continue
        out.append((x, tk))
    return out


def part_value(part: dict) -> float:
    return sum(p["shares"] * p["last_usd"] for p in part["positions"])


def step_part(st: dict, mkt: str, day: str, bar, div, usd) -> list[dict]:
    """One market of Momentum 3 Markets, one day: dividends; at the open after a re-pick
    sell the leavers and reset the part to a third of the account (stayers scaled,
    newcomers split the rest); then the closes. usd(local price) -> account dollars."""
    part, ev = st["parts"][mkt], []
    _pay_dividends(st, part["positions"], div, ev, usd, mkt)
    mp = part.get("mom_plan")
    if mp:
        keep, proceeds = [], 0.0
        for p in part["positions"]:
            if p["tk"] in mp["sell"]:
                px = bar(p["tk"])["open"]
                got = p["shares"] * usd(px) - ORDER_FEE
                st["cash"] += got
                proceeds += got
                t = dict(mkt=mkt, tk=p["tk"], buy_day=p["buy_day"], buy_px=p["entry"], sell_day=day, sell_px=px,
                         size=p["size"], why="dropped out of the top 10 (sold at the open)",
                         pct=(px / p["entry"] - 1) * 100, pnl=got - p["size"])
                st.setdefault("closed", []).append(t)
                ev.append(dict(kind="sell", **t))
            else:
                keep.append(p)
        part["positions"] = keep
        held = {p["tk"] for p in keep}
        new = [tk for tk in mp["buy"] if tk not in held and bar(tk)["open"] > 0]
        val = {p["tk"]: p["shares"] * usd(bar(p["tk"])["open"]) for p in keep}
        stay = sum(val.values())
        others = sum(part_value(pt) for m, pt in st["parts"].items() if m != mkt)
        # never more than the cash can pay, the stayers' own fees included
        target = min((st["cash"] + stay + others) / 3, stay + st["cash"] - ORDER_FEE * len(keep))
        f = target / (stay + proceeds) if new and stay + proceeds > 0 else (target / stay if stay > 0 else 0.0)
        stay_now = stay
        for p in keep:                                   # stayers to f x their value
            px = bar(p["tk"])["open"]
            delta = min(val[p["tk"]] * (f - 1), max(0.0, MAX_ENTRY_USD - p["size"]))
            if abs(delta) < MIN_ADJUST:                  # too small for its fee
                continue
            stay_now += delta
            if delta > 0:
                more = (delta - ORDER_FEE) / usd(px)
                p["entry"] = (p["shares"] * p["entry"] + more * px) / (p["shares"] + more)
                p["shares"] += more
                p["size"] += delta
                st["cash"] -= delta
                ev.append(dict(kind="topup", mkt=mkt, tk=p["tk"], size=delta))
            else:
                cut = -delta / usd(px)
                p["size"] *= 1 - cut / p["shares"]
                p["shares"] -= cut
                st["cash"] += cut * usd(px) - ORDER_FEE
                ev.append(dict(kind="trim", mkt=mkt, tk=p["tk"], size=-delta))
        # what the stayers left for each newcomer; a skipped trim leaves less cash
        each = min(min(target - stay_now, st["cash"]) / len(new), MAX_ENTRY_USD) if new else 0.0
        if each >= MIN_BUY:
            for tk in new:
                px = bar(tk)["open"]
                info = mp.get("why", {}).get(tk, "")
                part["positions"].append(dict(tk=tk, buy_day=day, entry=px, shares=(each - ORDER_FEE) / usd(px),
                                              size=each,
                                              last=px, last_usd=usd(px), days=0, why_in=info))
                st["cash"] -= each
                ev.append(dict(kind="buy", mkt=mkt, tk=tk, price=px, size=each, why=info))
        part["mom_plan"] = None
    for p in part["positions"]:
        p["last"] = bar(p["tk"])["close"]
        p["last_usd"] = usd(p["last"])
        p["days"] = p.get("days", 0) + (p["buy_day"] != day)
    return ev
