"""Trading rules of the long-term portfolio bots, on finished daily bars.

Pure functions over a plain-dict account state; no I/O. The rules are a copy of the
paper accounts that ran outside the app since October / November 2026; only the cost
of a trade differs (see below).

Two kinds of bot:

* **Rebound Select 50** (``kind="rebound"``): a stock that gaps up 2%+ over its prior
  close, closes above its open and is still under its 200-day average, with all three
  grade points (20%+ under the 200d average, volume at most its prior 20-day average,
  SPY up less than 7.85% in 20 days). Bought at the next open with the free cash split
  over that day's picks, max 50% of the account each. Stop 2 ATR under the entry,
  trailing 3 ATR under the highest close, sold after 20 days.
* **Momentum** (``kind="momentum"``): the 10 stocks with the biggest 9-month
  (189-day) gain, re-picked at each month's last close and traded at the next open;
  stayers kept, leavers sold, their cash split over the newcomers.
  **Momentum 3 Markets** does that in the S&P 500, the S&P 400 and Tel Aviv, a third
  of the account each, reset to thirds at each part's re-pick.

Costs: $0.01 per unit, $2.50 minimum on every order: a buy,
a sale, a top-up or a trim, for US shares. Other markets retain their $2.50 assumption. A buy's fee comes out of
the money set aside for it, so ``size`` is what the position cost and its P&L is net of
both fees. (The history from before the accounts were added here paid $0.02 a share on US
sales instead, and stays as it was.)

No order is so small that fees eat it: they may take at most ``MAX_FEE_SHARE`` (2%) of
the money. A new position pays two fees, so it is at least ``MIN_BUY`` ($250); a top-up
or a trim pays one, so it is at least ``MIN_ADJUST`` ($125). Smaller ones are not made and
the cash waits.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from stockanalyzer.costs import ORDER_FEE, order_fee, shares_with_fee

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
    got = p["shares"] * px - order_fee(p["shares"])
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


def is_month_end(day: pd.Timestamp) -> bool:
    return (day + pd.offsets.BDay(1)).month != day.month


def traded(df: pd.DataFrame) -> pd.Series:
    """Days with a usable bar: every price there, some volume, and a range that holds the open
    and the close. Nothing can be bought or sold on any other day."""
    px, oc = df[["open", "high", "low", "close"]], df[["open", "close"]]
    return (((px > 0) & np.isfinite(px)).all(axis=1) & (df["volume"] > 0)
            & (df["low"] <= oc.min(axis=1) * (1 + 1e-6)) & (df["high"] >= oc.max(axis=1) * (1 - 1e-6)))


def _open(bar, tk: str) -> float | None:
    b = bar(tk)
    return b["open"] if b and b["open"] > 0 else None


def _hold(p: dict, last_day: str, ev: list, **extra) -> None:
    """The stock did not trade: keep its last price, and remember which day that is."""
    p.setdefault("priced", last_day)
    ev.append(dict(kind="unpriced", tk=p["tk"], since=p["priced"], last=p.get("last", p["entry"]), **extra))


_FLOWS = {"buy": lambda e: -e["size"], "topup": lambda e: -e["size"],
          "sell": lambda e: e["size"] + e["pnl"], "trim": lambda e: e["size"] - e.get("fee", ORDER_FEE),
          "dividend": lambda e: e["amount"]}


def money(st: dict) -> float:
    """Cash, with what is set aside for tomorrow's buys."""
    return st["cash"] + sum(q["size"] for q in st.get("plan", []))


def reconcile(st: dict, before: float, events: list) -> None:
    """The day's own events must explain every dollar that moved. Raises, so the day is not
    stored and the account stays where it was, when they do not."""
    moved = sum(_FLOWS[e["kind"]](e) for e in events if e["kind"] in _FLOWS)
    after = money(st)
    held = [p for pt in st["parts"].values() for p in pt["positions"]] if "parts" in st else st["positions"]
    if not abs(before + moved - after) < 0.01:
        raise ValueError(f"cash does not reconcile: {before:.2f} {moved:+.2f} is not {after:.2f}")
    if st["cash"] < -0.01 or any(not 0 < p["shares"] < float("inf") for p in held):
        raise ValueError("overdrawn account or impossible holding")
    if not 0 < equity(st) < float("inf"):
        raise ValueError("account value is not a number")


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
    the trailing stop and the time limit. bar(tk) -> dict(open, high, low, close, atr), or
    None when the stock did not trade; div(tk) -> cash dividend per share going ex today.
    Returns the day's events."""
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
                                    entry=entry, shares=shares_with_fee(size, entry), size=size,
                                    stop=stop, init_stop=stop, hi_close=entry, days=-1,
                                    score=q.get("rank"), why_in=q.get("why", ""),
                                    trail=TRAIL_ATR, max_days=MAX_DAYS))
        ev.append(dict(kind="buy", tk=q["tk"], price=entry, size=size, stop=stop))
    st["plan"] = []
    keep = []
    for p in st["positions"]:
        b = bar(p["tk"])
        p["days"] += 1
        if b is None:                                 # nothing traded: no stop, no sale
            _hold(p, st["last_day"], ev)
            keep.append(p)
            continue
        p.pop("priced", None)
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
    equity x conc each, best rank first; fills st['plan'] for the next open."""
    eq = equity(st)
    held = {p["tk"] for p in st["positions"]}
    cands = sorted((c for c in cands if c["tk"] not in held), key=lambda c: c["rank"], reverse=True)
    each = min(eq * conc, st["cash"] / len(cands)) if cands else 0.0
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
    spread over all holdings), then the closes. A stock that did not trade (bar -> None) is
    left alone: a planned sale waits for its next bar, a planned buy is dropped."""
    ev: list[dict] = []
    _pay_dividends(st, st["positions"], div, ev)
    mp = st.get("mom_plan")
    new, wait = [], []
    if mp:
        keep = []
        for p in st["positions"]:
            if p["tk"] in mp["sell"] and _open(bar, p["tk"]):
                _sell(st, p, day, _open(bar, p["tk"]), "dropped out of the top list (sold at the open)", ev)
                continue
            if p["tk"] in mp["sell"]:
                wait.append(p["tk"])
            keep.append(p)
        st["positions"] = keep
        new = _newcomers(mp, {p["tk"] for p in keep}, bar, ev)
        st["mom_plan"] = dict(mp, sell=wait, buy=[]) if wait else None
    opens = {p["tk"]: _open(bar, p["tk"]) for p in st["positions"]}
    eq0 = st["cash"] + sum(p["shares"] * (opens[p["tk"]] or p.get("last", p["entry"])) for p in st["positions"])
    if new or (st["positions"] and st["cash"] > MOM_CASH * eq0):
        got = new or [tk for tk, px in opens.items() if px and tk not in wait]
        each = st["cash"] / len(got) if got else 0.0
        if each < (MIN_BUY if new else MIN_ADJUST):   # too small for its fees: the cash waits
            got = []
        for tk in got:
            px = bar(tk)["open"]
            p = next((p for p in st["positions"] if p["tk"] == tk), None)
            if p is None:
                info = (mp or {}).get("why", {}).get(tk, "")
                st["positions"].append(dict(tk=tk, signal_day=(mp or {}).get("day", ""), buy_day=day, entry=px,
                                            shares=shares_with_fee(each, px), size=each, last=px, days=0, why_in=info))
                ev.append(dict(kind="buy", tk=tk, price=px, size=each, why=info))
            else:                                     # top-up: average the entry price
                more = shares_with_fee(each, px)
                p["entry"] = (p["shares"] * p["entry"] + more * px) / (p["shares"] + more)
                p["shares"] += more
                p["size"] += each
                ev.append(dict(kind="topup", tk=tk, price=px, size=each))
        st["cash"] -= each * len(got)
    for p in st["positions"]:
        p["days"] = p.get("days", 0) + (p["buy_day"] != day)
        b = bar(p["tk"])
        if b is None:
            _hold(p, st["last_day"], ev)
            continue
        p.pop("priced", None)
        p["last"] = b["close"]
    return ev


def _newcomers(mp: dict, held: set, bar, ev: list, **extra) -> list[str]:
    """The planned buys that can be bought at today's open."""
    new = [tk for tk in mp["buy"] if tk not in held]
    ev += [dict(kind="skip", tk=tk, why="no opening price", **extra) for tk in new if not _open(bar, tk)]
    return [tk for tk in new if _open(bar, tk)]


def momentum_scores(frames: dict, day, look: int = LOOK) -> list[tuple[float, str]]:
    """(gain over `look` trading days, ticker), biggest first; only stocks that traded in
    the last 5 days and have the full look-back. On a day without a bar the last close
    before it counts: one hole must not throw a stock out of the ranking."""
    out = []
    for tk, df in frames.items():
        if tk == "SPY" or day not in df.index:
            continue
        j = df.index.get_loc(day)
        real = df["close"].notna().to_numpy()
        c = df["close"].ffill().to_numpy(float)
        if j < look or not (c[j] > 0 and c[j - look] > 0):
            continue
        h, lo_ = df["high"].to_numpy(float), df["low"].to_numpy(float)
        lo = max(j - 4, 1)
        if not (real[lo:j + 1] & ((h[lo:j + 1] != lo_[lo:j + 1]) | (c[lo:j + 1] != c[lo - 1:j]))).any():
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


def momentum_repick(st: dict, day: pd.Timestamp, ranked: list[tuple[float, str]], top: int = TOP,
                    *, month_end=None) -> None:
    """Re-pick at the last close of each month, or the first close after a missed month end."""
    month = day.to_period("M")
    missed = pd.Period(st["pick_for"], "M") < month - 1
    end = is_month_end(day) if month_end is None else month_end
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


def step_part(st: dict, mkt: str, day: str, bar, div, usd, *, defer_marks=False) -> list[dict]:
    """One market of Momentum 3 Markets, one day: dividends; at the open after a re-pick
    sell the leavers and reset the part to a third of the account (stayers scaled,
    newcomers split the rest); then the closes. usd(local price) -> account dollars.
    A stock that did not trade (bar -> None) is left alone: a planned sale waits for its next
    bar and the reset is done again then, a planned buy is dropped."""
    part, ev = st["parts"][mkt], []

    def commission(qty):
        return ORDER_FEE if mkt == "ta" else order_fee(qty)

    def units(budget, price):
        return (budget - ORDER_FEE) / price if mkt == "ta" else shares_with_fee(budget, price)

    _pay_dividends(st, part["positions"], div, ev, usd, mkt)
    mp = part.get("mom_plan")
    if mp and mp.get("waiting") and not any(_open(bar, tk) for tk in mp["sell"]):
        mp = None                                        # the plan is done but for these sales
    if mp:
        keep, stuck, proceeds = [], [], 0.0
        for p in part["positions"]:
            if p["tk"] in mp["sell"]:
                px = _open(bar, p["tk"])
                if px is None:
                    stuck.append(p)
                    continue
                got = p["shares"] * usd(px) - commission(p["shares"])
                st["cash"] += got
                proceeds += got
                t = dict(mkt=mkt, tk=p["tk"], buy_day=p["buy_day"], buy_px=p["entry"], sell_day=day, sell_px=px,
                         size=p["size"], why="dropped out of the top 10 (sold at the open)",
                         pct=(px / p["entry"] - 1) * 100, pnl=got - p["size"])
                st.setdefault("closed", []).append(t)
                ev.append(dict(kind="sell", **t))
            else:
                keep.append(p)
        part["positions"] = keep + stuck
        new = _newcomers(mp, {p["tk"] for p in keep + stuck}, bar, ev, mkt=mkt)
        val = {p["tk"]: p["shares"] * (usd(_open(bar, p["tk"])) if _open(bar, p["tk"]) else p["last_usd"])
               for p in keep}
        stay = sum(val.values())
        left = sum(p["shares"] * p["last_usd"] for p in stuck)     # still part of this third
        others = sum(part_value(pt) for m, pt in st["parts"].items() if m != mkt)
        # never more than the cash can pay, the stayers' own fees included
        target = max(0.0, min((st["cash"] + stay + left + others) / 3 - left,
                              stay + st["cash"] - sum(commission(p["shares"]) for p in keep)))
        f = target / (stay + proceeds) if new and stay + proceeds > 0 else (target / stay if stay > 0 else 0.0)
        stay_now = stay
        for p in keep:                                   # stayers to f x their value
            px = _open(bar, p["tk"])
            delta = val[p["tk"]] * (f - 1)
            if px is None or abs(delta) < MIN_ADJUST:    # no trade today, or too small for its fee
                continue
            stay_now += delta
            if delta > 0:
                more = units(delta, usd(px))
                p["entry"] = (p["shares"] * p["entry"] + more * px) / (p["shares"] + more)
                p["shares"] += more
                p["size"] += delta
                st["cash"] -= delta
                ev.append(dict(kind="topup", mkt=mkt, tk=p["tk"], size=delta))
            else:
                cut = -delta / usd(px)
                p["size"] *= 1 - cut / p["shares"]
                p["shares"] -= cut
                st["cash"] += cut * usd(px) - commission(cut)
                ev.append(dict(kind="trim", mkt=mkt, tk=p["tk"], size=-delta, fee=commission(cut)))
        # what the stayers left for each newcomer; a skipped trim leaves less cash
        each = min(target - stay_now, st["cash"]) / len(new) if new else 0.0
        if each >= MIN_BUY:
            for tk in new:
                px = bar(tk)["open"]
                info = mp.get("why", {}).get(tk, "")
                part["positions"].append(dict(tk=tk, buy_day=day, entry=px, shares=units(each, usd(px)),
                                              size=each,
                                              last=px, last_usd=usd(px), days=0, why_in=info))
                st["cash"] -= each
                ev.append(dict(kind="buy", mkt=mkt, tk=tk, price=px, size=each, why=info))
        part["mom_plan"] = (dict(mp, sell=[p["tk"] for p in stuck], buy=[], waiting=True)
                            if stuck else None)
    if not defer_marks:
        ev += mark_part(part, day, bar, usd, mkt=mkt)
    return ev


def mark_part(part, day, bar, usd, **extra) -> list[dict]:
    """The closes. A stock that did not trade keeps its last local price at today's rate."""
    ev: list[dict] = []
    for p in part["positions"]:
        p["days"] = p.get("days", 0) + (p["buy_day"] != day)
        b = bar(p["tk"])
        if b is None:
            _hold(p, part["last_day"], ev, **extra)
        else:
            p.pop("priced", None)
            p["last"] = b["close"]
        p["last_usd"] = usd(p["last"])
    return ev
