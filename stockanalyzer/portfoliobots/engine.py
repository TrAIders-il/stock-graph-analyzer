"""Brings each portfolio bot up to date: prices in, finished days replayed, state out.

``Prices`` holds the daily bars every bot reads, already aligned to its market's
calendar. ``catch_up`` replays every finished day after the account's ``last_day``
with ``rules``; it never looks at a day that is not finished in its market yet.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import time as dtime
from importlib import resources

import pandas as pd

from . import rules

logger = logging.getLogger(__name__)

ET, IL = "America/New_York", "Asia/Jerusalem"
US_DONE = dtime(16, 20)        # a US daily bar counts as final 20 minutes after the close
TA_DONE = dtime(18, 0)         # Tel Aviv closes 17:25 Israel time
SPLIT_JUMP = 0.02              # held stock whose stored last close differs this much: split
TA_INDEX = "^TA125.TA"

BOTS = {
    "rebound_select_50": dict(
        name="Rebound Select 50", kind="rebound", conc=0.5,
        about="S&P 500 stocks that gap up 2%+ and close up while still 20%+ under their 200-day "
              "average on quiet volume; the day's cash split over the picks, max 50% each; "
              "2 ATR stop, 3 ATR trailing stop, 20 days max"),
    "momentum_10": dict(
        name="Momentum 10", kind="momentum", top=rules.TOP,
        about="the 10 S&P 500 stocks with the biggest 9-month gain, re-picked at each month's last "
              "close; stayers kept, leavers sold"),
    "momentum_3m": dict(
        name="Momentum 3 Markets", kind="three_markets",
        about="the top 10 by 9-month gain in each of the S&P 500, the S&P 400 and Tel Aviv, a third "
              "of the account each, reset to thirds at each monthly re-pick"),
}
MARKET_NAMES = {"us": "S&P 500", "sp400": "S&P 400 (US mid caps)", "ta": "Tel Aviv (TA-125)"}
SPREAD = {"us": rules.SPREAD, "sp400": rules.SPREAD, "ta": 0.0}


# ----------------------------------------------------------------------------- universes
def universe(name: str) -> pd.DataFrame:
    """The stock lists frozen when the accounts started (sp500, sp400, ta125)."""
    with resources.files(__package__).joinpath("universe", f"{name}.csv").open(encoding="utf-8") as f:
        u = pd.read_csv(f)
    if name == "sp400":                               # a stock that moved up to the S&P 500 counts there
        u = u[~u["ticker"].isin(universe("sp500")["ticker"])]
    return u


def all_tickers() -> list[str]:
    return (["SPY", TA_INDEX] + universe("sp500")["ticker"].tolist() + universe("sp400")["ticker"].tolist()
            + universe("ta125")["ticker"].tolist())


# ----------------------------------------------------------------------------- prices
@dataclass
class Prices:
    """raw: {ticker: daily frame (open, high, low, close, volume, dividend)}, dates naive."""
    raw: dict[str, pd.DataFrame]
    _cache: dict = field(default_factory=dict)

    def calendar(self, mkt: str) -> pd.DatetimeIndex:
        return self.raw[TA_INDEX if mkt == "ta" else "SPY"].index

    def frames(self, mkt: str) -> dict[str, pd.DataFrame]:
        """Frames of one market on its calendar (forward-filled, dividends 0 on missing days).
        'us' frames carry the rebound indicators and SPY."""
        if mkt in self._cache:
            return self._cache[mkt]
        cal = self.calendar(mkt)
        names = {"us": "sp500", "sp400": "sp400", "ta": "ta125"}[mkt]
        out = {}
        r20 = rules.spy_r20(self.raw["SPY"]) if mkt == "us" else None
        if mkt == "us":
            out["SPY"] = self.raw["SPY"]
        for tk in universe(names)["ticker"]:
            df = self.raw.get(tk)
            if df is None or df.empty:
                continue
            df = df[~df.index.duplicated(keep="last")]
            if mkt == "ta":
                df = rules.fix_units(df)
            div = df["dividend"].reindex(cal).fillna(0.0) if "dividend" in df else 0.0
            df = df[["open", "high", "low", "close", "volume"]].reindex(cal).ffill()
            df["dividend"] = div
            out[tk] = rules.indicators(df, r20) if mkt == "us" else df
        self._cache[mkt] = out
        return out


def download(tickers: list[str], period: str = "2y") -> dict[str, pd.DataFrame]:
    """Daily bars from Yahoo in chunks of 100 (split-adjusted, dividends as cash)."""
    import yfinance as yf
    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 100):
        chunk = tickers[i:i + 100]
        raw = yf.download(chunk, period=period, interval="1d", auto_adjust=False, actions=True,
                          group_by="ticker", progress=False, threads=True)
        for tk in chunk:
            try:
                d = raw[tk] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                continue
            d = d.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close",
                                  "Volume": "volume", "Dividends": "dividend"})
            d = d[[c for c in ("open", "high", "low", "close", "volume", "dividend") if c in d]]
            d = d.dropna(subset=["close"])
            if "dividend" not in d:
                d["dividend"] = 0.0
            d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
            if len(d):
                out[tk] = d
    return out


# ----------------------------------------------------------------------------- days
def finished_days(mkt: str, cal: pd.DatetimeIndex, now: pd.Timestamp) -> list[pd.Timestamp]:
    """Days of `cal` whose daily bar is final at `now` (a tz-aware timestamp)."""
    tz, done = (IL, TA_DONE) if mkt == "ta" else (ET, US_DONE)
    local = now.tz_convert(tz)
    today = pd.Timestamp(local.date())
    return [d for d in cal if d < today or (d == today and local.time() >= done)]


def _bar(frames, day, full: bool):
    def bar(tk):
        r = frames[tk].loc[day]
        b = dict(open=float(r["open"]), close=float(r["close"]))
        if full:
            b.update(high=float(r["high"]), low=float(r["low"]), atr=float(r["atr"]))
        return b
    return bar


def _div(frames, day):
    return lambda tk: float(frames[tk].loc[day, "dividend"]) if tk in frames else 0.0


def _held(st: dict) -> list[tuple[str, dict]]:
    if "parts" in st:
        return [(m, p) for m, pt in st["parts"].items() for p in pt["positions"]]
    return [("us", p) for p in st["positions"]]


def missing_prices(st: dict, prices: Prices) -> list[str]:
    """Held or planned stocks without prices: the run must wait rather than guess."""
    out = [p["tk"] for m, p in _held(st) if p["tk"] not in prices.frames(m)]
    if "parts" in st:
        out += [tk for m, pt in st["parts"].items() for tk in (pt.get("mom_plan") or {}).get("buy", [])
                if tk not in prices.frames(m)]
    else:
        out += [q["tk"] for q in st.get("plan", []) if q["tk"] not in prices.frames("us")]
        out += [tk for tk in (st.get("mom_plan") or {}).get("buy", []) if tk not in prices.frames("us")]
    return sorted(set(out))


def apply_splits(st: dict, prices: Prices) -> list[str]:
    """A held stock whose close on the account's last day now reads differently by more
    than 2% was split (or re-based) since: scale its shares and prices to the new basis."""
    done = []
    for mkt, p in _held(st):
        last_day = st["parts"][mkt]["last_day"] if "parts" in st else st["last_day"]
        fr = prices.frames(mkt).get(p["tk"])
        if fr is None or pd.Timestamp(last_day) not in fr.index or "last" not in p:
            continue
        now_close = float(fr.loc[pd.Timestamp(last_day), "close"])
        if not now_close > 0:
            continue
        r = p["last"] / now_close                       # new shares per old share
        if abs(r - 1) <= SPLIT_JUMP:
            continue
        p["shares"] *= r
        for k in ("entry", "stop", "init_stop", "hi_close", "last", "target"):
            if k in p:
                p[k] /= r
        done.append(f"{p['tk']} x{r:.4g}")
    for q in st.get("plan", []):                        # a planned buy's ATR is in price units
        fr = prices.frames("us").get(q["tk"])
        day = pd.Timestamp(st["last_day"])
        if fr is not None and day in fr.index and q.get("close"):
            r = q["close"] / float(fr.loc[day, "close"])
            if abs(r - 1) > SPLIT_JUMP:
                q["atr"] /= r
                q["close"] /= r
    return done


def _record(st: dict, ds: str, spy: float | None, **extra) -> None:
    st["last_day"] = ds
    row = dict(day=ds, equity=rules.equity(st), cash=st["cash"], **extra)
    if spy is not None:
        row["spy"] = spy
    st.setdefault("equity", []).append(row)


def catch_up(bot: str, st: dict, prices: Prices, now: pd.Timestamp) -> list[str]:
    """Replay every finished day after the account's last day. Returns the days done."""
    kind = BOTS[bot]["kind"]
    if kind == "three_markets":
        return _catch_up_3m(st, prices, now)
    fr = prices.frames("us")
    spy = fr["SPY"]
    done = []
    for day in finished_days("us", prices.calendar("us"), now):
        if day <= pd.Timestamp(st["last_day"]):
            continue
        ds = day.strftime("%Y-%m-%d")
        if kind == "rebound":
            ev = rules.step_rebound(st, ds, _bar(fr, day, True), _div(fr, day))
            rules.plan_rebound(st, ds, rules.rebound_candidates(fr, day), BOTS[bot]["conc"])
        else:
            ev = rules.step_momentum(st, ds, _bar(fr, day, False), _div(fr, day))
            rules.momentum_repick(st, day, rules.momentum_scores(fr, day), BOTS[bot]["top"])
        st.setdefault("events", {})[ds] = ev
        _record(st, ds, float(spy.loc[day, "close"]), positions=len(st["positions"]))
        done.append(ds)
    return done


def _catch_up_3m(st: dict, prices: Prices, now: pd.Timestamp) -> list[str]:
    """Every finished day of any market, in date order (Tel Aviv first on a shared date).
    Tel Aviv prices are agorot; its third is counted at the fixed start rate st['fx0']."""
    days = {m: set(finished_days(m, prices.calendar(m), now)) for m in rules.MARKETS}
    todo = sorted({d for m in rules.MARKETS for d in days[m]
                   if d > pd.Timestamp(st["parts"][m]["last_day"])})
    spy = prices.raw["SPY"]["close"]
    done = []
    for day in todo:
        ds = day.strftime("%Y-%m-%d")
        ev_day = []
        for mkt in rules.MARKETS:
            part = st["parts"][mkt]
            if day not in days[mkt] or day <= pd.Timestamp(part["last_day"]):
                continue
            fr = prices.frames(mkt)
            usd = (lambda x: x / 100.0 / st["fx0"]) if mkt == "ta" else (lambda x: x)
            ev_day += rules.step_part(st, mkt, ds, _bar(fr, day, False), _div(fr, day), usd, SPREAD[mkt])
            rules.momentum_repick(part, day, rules.market_scores(fr, day, mkt == "ta"), rules.TOP)
            part["last_day"] = ds
        st["last_day"] = ds
        row = dict(day=ds, equity=rules.equity(st), cash=st["cash"],
                   **{m: rules.part_value(st["parts"][m]) for m in rules.MARKETS})
        spy_now = spy.asof(day)
        if pd.notna(spy_now):
            row["spy"] = float(spy_now)
        st.setdefault("equity", []).append(row)
        if ev_day:
            st.setdefault("events", {})[ds] = ev_day
        done.append(ds)
    return done
