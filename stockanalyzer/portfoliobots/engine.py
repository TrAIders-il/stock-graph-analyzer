"""Brings each portfolio bot up to date: prices in, finished days replayed, state out.

``Prices`` holds the daily bars every bot reads, already aligned to its market's
calendar. ``catch_up`` replays every finished day after the account's ``last_day``
with ``rules``; it never looks at a day that is not finished in its market yet.

**A held or planned stock without a usable bar** (no bar, no volume, impossible prices): on
the newest finished day the account waits, because the bar may still arrive. Once a later
session has finished it will not, so the stock did not trade that day: it keeps its last
price and its orders wait, and the rest of the account goes on. The result is the same
whenever the run happens. A stock without any prices still stops the account
(``missing_prices``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import time as dtime
from importlib import resources

import pandas as pd

from . import rules
from ..data.schedule import calendar as exchange

logger = logging.getLogger(__name__)

ET, IL = "America/New_York", "Asia/Jerusalem"
US_DONE = dtime(16, 20)        # a US daily bar counts as final 20 minutes after the close
TA_DONE = dtime(18, 0)         # Tel Aviv closes 17:25 Israel time
SPLIT_JUMP = 0.02              # held stock whose stored last close differs this much: split
TA_INDEX = "^TA125.TA"
FX = "ILS=X"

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


# ----------------------------------------------------------------------------- universes
def universe(name: str) -> pd.DataFrame:
    """The stock lists frozen when the accounts started (sp500, sp400, ta125)."""
    with resources.files(__package__).joinpath("universe", f"{name}.csv").open(encoding="utf-8") as f:
        u = pd.read_csv(f)
    if name == "sp400":                               # a stock that moved up to the S&P 500 counts there
        u = u[~u["ticker"].isin(universe("sp500")["ticker"])]
    return u


def all_tickers() -> list[str]:
    return (["SPY", TA_INDEX, FX] + universe("sp500")["ticker"].tolist() + universe("sp400")["ticker"].tolist()
            + universe("ta125")["ticker"].tolist())


# ----------------------------------------------------------------------------- prices
@dataclass
class Prices:
    """raw: {ticker: daily frame (open, high, low, close, volume, dividend)}, dates naive."""
    raw: dict[str, pd.DataFrame]
    _cache: dict = field(default_factory=dict)

    def calendar(self, mkt: str) -> pd.DatetimeIndex:
        idx = self.raw[TA_INDEX if mkt == "ta" else "SPY"].index
        if not len(idx) or not idx.is_unique or not idx.is_monotonic_increasing:
            raise ValueError("unusable benchmark dates")
        return exchange(mkt).sessions_in_range(idx[0], idx[-1])

    def frames(self, mkt: str) -> dict[str, pd.DataFrame]:
        """Frames of one market on its calendar (missing bars stay unavailable).
        'us' frames carry the rebound indicators and SPY."""
        if mkt in self._cache:
            return self._cache[mkt]
        cal = self.calendar(mkt)
        names = {"us": "sp500", "sp400": "sp400", "ta": "ta125"}[mkt]
        out = {}
        r20 = rules.spy_r20(self.raw["SPY"]) if mkt == "us" else None
        if mkt == "us":
            out["SPY"] = self.raw["SPY"].reindex(cal)
        for tk in universe(names)["ticker"]:
            df = self.raw.get(tk)
            if df is None or df.empty:
                continue
            if not df.index.is_unique:                # which of two bars is true? neither is used
                df = df.drop_duplicates()
                df = df[~df.index.duplicated(keep=False)]
            if mkt == "ta":
                df = rules.fix_units(df)
            div = df["dividend"].reindex(cal).fillna(0.0) if "dividend" in df else 0.0
            df = df[["open", "high", "low", "close", "volume"]]
            if mkt == "us":                           # averages over the bars it has, not the holes
                df = rules.indicators(df[df["close"] > 0].copy(), r20)
            df = df.reindex(cal)
            df["dividend"] = div
            df["traded"] = rules.traded(df)
            if mkt == "us":
                for signal in ("B", "B_g3"):
                    df[signal] = df[signal].eq(True) & df["traded"]
            out[tk] = df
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
                                  "Volume": "volume", "Dividends": "dividend", "Stock Splits": "split"})
            d = d[[c for c in ("open", "high", "low", "close", "volume", "dividend", "split") if c in d]]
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
    schedule = exchange(mkt)
    lag = pd.Timedelta(minutes=45 if mkt == "ta" else 20)
    return [d for d in cal if schedule.is_session(d) and schedule.session_close(d) + lag <= now]


def _bar(frames, day, full: bool):
    """bar(tk) -> that day's prices, or None when the stock has no usable bar."""
    def bar(tk):
        r = frames[tk].loc[day]
        if not r["traded"]:
            return None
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


def _awaited(account: dict, frames, day) -> list[str]:
    """Stocks the day needs (held or about to be bought) that have no usable bar."""
    need = ({p["tk"] for p in account["positions"]} | {q["tk"] for q in account.get("plan") or []}
            | set((account.get("mom_plan") or {}).get("buy", [])))
    return sorted(tk for tk in need if not frames[tk].at[day, "traded"])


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
    """Rebase only when a published corporate action explains the revision."""
    def confirm(symbol, day, ratio):
        frame = prices.raw[symbol]
        if "split" not in frame:
            raise ValueError(f"{symbol}: unexplained price revision")
        actions = frame.loc[frame.index > pd.Timestamp(day), "split"].dropna()
        actions = actions[actions > 0]
        if actions.empty or abs(ratio / actions.prod() - 1) > 0.001:
            raise ValueError(f"{symbol}: split ledger does not match price revision")
        ledger = st.setdefault("actions", {})
        for date, factor in actions.items():
            ledger[f"{symbol}@{date.date()}"] = float(factor)
        return float(actions.prod())

    done = []
    for mkt, p in _held(st):
        last_day = st["parts"][mkt]["last_day"] if "parts" in st else st["last_day"]
        fr = prices.frames(mkt).get(p["tk"])
        last_day = p.get("priced", last_day)            # the day its last price is from
        if fr is None or pd.Timestamp(last_day) not in fr.index or "last" not in p:
            continue
        now_close = float(fr.loc[pd.Timestamp(last_day), "close"])
        if not now_close > 0:
            continue
        r = p["last"] / now_close                       # new shares per old share
        if abs(r - 1) <= SPLIT_JUMP:
            continue
        r = confirm(p["tk"], last_day, r)
        p["shares"] *= r
        for k in ("entry", "stop", "init_stop", "hi_close", "last", "last_usd", "target"):
            if k in p:
                p[k] /= r
        done.append(f"{p['tk']} x{r:.4g}")
    for q in st.get("plan", []):                        # a planned buy's ATR is in price units
        fr = prices.frames("us").get(q["tk"])
        day = pd.Timestamp(st["last_day"])
        if fr is not None and day in fr.index and q.get("close"):
            r = q["close"] / float(fr.loc[day, "close"])
            if abs(r - 1) > SPLIT_JUMP:
                r = confirm(q["tk"], day, r)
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
    days = finished_days("us", prices.calendar("us"), now)
    for day in days:
        if day <= pd.Timestamp(st["last_day"]):
            continue
        ds = day.strftime("%Y-%m-%d")
        spy_close = float(spy.at[day, "close"])
        awaited = _awaited(st, fr, day) + ([] if spy_close > 0 else ["SPY"])
        if awaited and day == days[-1]:
            logger.warning("%s waits for the %s bar of %s", bot, ds, ", ".join(awaited))
            break
        before = rules.money(st)
        if kind == "rebound":
            ev = rules.step_rebound(st, ds, _bar(fr, day, True), _div(fr, day))
            # the signal reads SPY's 20-day move: without SPY there is no signal
            cands = rules.rebound_candidates(fr, day) if spy_close > 0 else []
            rules.plan_rebound(st, ds, cands, BOTS[bot]["conc"])
        else:
            ev = rules.step_momentum(st, ds, _bar(fr, day, False), _div(fr, day))
            rules.momentum_repick(st, day, rules.momentum_scores(fr, day), BOTS[bot]["top"],
                                  month_end=exchange().next_session(day).month != day.month)
        rules.reconcile(st, before, ev)
        st.setdefault("events", {})[ds] = ev
        _record(st, ds, spy_close if spy_close > 0 else None, positions=len(st["positions"]))
        done.append(ds)
    return done


def _fx_step(st: dict, day: str, rate: float, usd) -> list[dict]:
    """Once per account: Tel Aviv was counted at the fixed starting rate ``fx0`` and is now
    counted at the day's own rate. What that alone does to the account's value is written down
    (``st["fx_step"]`` and the day's events), so it is never read as a trading result."""
    held = st["parts"]["ta"]["positions"]
    if "last_fx" in st or not held:
        return []
    old = rules.part_value(st["parts"]["ta"])
    for p in held:
        p["last_usd"] = usd(p["last"])
    step = dict(day=day, old=st.get("fx0"), new=rate, amount=rules.part_value(st["parts"]["ta"]) - old)
    st["fx_step"] = step
    return [dict(kind="fx", mkt="ta", **step)]


def _catch_up_3m(st: dict, prices: Prices, now: pd.Timestamp) -> list[str]:
    """Order markets by their opening times. Defer all closing marks until all
    opens on that date have been processed. Publish one NAV per completed date."""
    days = {m: set(finished_days(m, prices.calendar(m), now)) for m in rules.MARKETS}
    todo = sorted({d for m in rules.MARKETS for d in days[m]
                   if d > pd.Timestamp(st["parts"][m]["last_day"])})
    spy = prices.raw["SPY"]["close"]
    done = []
    for day in todo:
        ds = day.strftime("%Y-%m-%d")
        markets = [m for m in rules.MARKETS if exchange(m).is_session(day)]
        if any(day not in days[m] for m in markets):
            break
        due = [m for m in markets if day > pd.Timestamp(st["parts"][m]["last_day"])]
        awaited = [tk for m in due if day == max(days[m])
                   for tk in _awaited(st["parts"][m], prices.frames(m), day)]
        if awaited:
            logger.warning("momentum_3m waits for the %s bar of %s", ds, ", ".join(awaited))
            break
        before = rules.money(st)
        ev_day = []
        updates = []
        for mkt in sorted(markets, key=lambda m: exchange(m).session_open(day)):
            part = st["parts"][mkt]
            if day not in days[mkt] or day <= pd.Timestamp(part["last_day"]):
                continue
            fr = prices.frames(mkt)
            if mkt == "ta":
                fx = prices.raw[FX]["close"]
                prior = fx[fx.index < day].dropna()
                if prior.empty or (day - prior.index[-1]).days > 5 or not 0 < prior.iloc[-1] < float("inf"):
                    raise ValueError("no fresh prior USD/ILS mark")
                rate = float(prior.iloc[-1])
                def usd(x, rate=rate):
                    return x / 100.0 / rate
                ev_day += _fx_step(st, ds, rate, usd)
                st["last_fx"] = dict(day=str(prior.index[-1].date()), rate=rate)
            else:
                def usd(x):
                    return x
            ev_day += rules.step_part(st, mkt, ds, _bar(fr, day, False), _div(fr, day), usd,
                                      defer_marks=True)
            updates.append((mkt, fr, usd))
        for mkt, fr, usd in updates:
            part = st["parts"][mkt]
            ev_day += rules.mark_part(part, ds, _bar(fr, day, False), usd, mkt=mkt)
            rules.momentum_repick(part, day, rules.market_scores(fr, day, mkt == "ta"), rules.TOP,
                                  month_end=exchange(mkt).next_session(day).month != day.month)
            part["last_day"] = ds
        rules.reconcile(st, before, ev_day)
        st["last_day"] = ds
        row = dict(day=ds, equity=rules.equity(st), cash=st["cash"],
                   **{m: rules.part_value(st["parts"][m]) for m in rules.MARKETS})
        spy_now = spy.asof(day)
        if pd.notna(spy_now):
            row["spy"] = float(spy_now)
        if st.get("equity") and st["equity"][-1]["day"] == ds:
            st["equity"][-1] = row
        else:
            st.setdefault("equity", []).append(row)
        if ev_day:
            st.setdefault("events", {})[ds] = ev_day
        done.append(ds)
    return done
