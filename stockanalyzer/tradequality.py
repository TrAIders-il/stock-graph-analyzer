"""How good each closed trade's entry and exit were, measured after the close. Read-only
towards the book: it reads trades and 5-minute bars, and writes only ``trade_outcomes``.

For one trade: how far it went for and against us and when, how much of the best move was
kept, where the price went after we left, what a stop would really have filled at, and what
the stock and the market were doing. All in R (1R = entry minus the first stop).

Five-minute bars don't say whether the high or the low of a bar came first. So the best and
worst price use only what surely happened while the trade was open; the most they could have
been, counting the whole entry and exit bars, is kept next to them (``best_r_max``).

What can't be measured is stored with the reason, never as zero.
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from stockanalyzer import bar_archive, sectors
from stockanalyzer.data.market_session import regular_bars, regular_end
from stockanalyzer.db.repositories.trade_quality import TradeQualityRepository

log = logging.getLogger(__name__)

VERSION = 1                     # raise it to measure recent trades again
BAR = pd.Timedelta(minutes=5)
MARKET = "QQQ"
YAHOO_DAYS = 57                 # Yahoo serves 60 days of 5-minute bars; keep a margin
TICKERS_PER_LOOK = 15
RETRY_AFTER = timedelta(hours=6)
RETRY_DAYS = 5                  # a missing result of a trade this recent is tried again
PRICE_SLACK = 0.01              # the fill may be this far outside its bar (quotes differ)
RVOL_DAYS, RVOL_MIN_DAYS = 10, 5
_ET = ZoneInfo("America/New_York")
_REPOSITORY = TradeQualityRepository()

Bars = Callable[[str], pd.DataFrame]


class Unmeasurable(Exception):
    """Why a trade has no result, in words for the page."""


def _pct(now: float | None, base: float | None) -> float | None:
    return None if now is None or not base else round((now / base - 1) * 100, 2)


def _day(bars: pd.DataFrame, day) -> pd.DataFrame:
    return bars[bars.index.date == day]


def _price_at(bars: pd.DataFrame, moment: pd.Timestamp) -> float | None:
    """The last close known at ``moment`` on its own day."""
    done = bars[(bars.index.date == moment.date()) & (bars.index + BAR <= moment)]
    return float(done["close"].iloc[-1]) if len(done) else None


def _move(bars: pd.DataFrame, moment: pd.Timestamp) -> tuple[float | None, float | None]:
    """(% from that day's open to ``moment``, % of the whole day from the close before)."""
    day = _day(bars, moment.date())
    if day.empty:
        return None, None
    before = bars[bars.index.date < moment.date()]
    prev = float(before["close"].iloc[-1]) if len(before) else None
    return (_pct(_price_at(bars, moment), float(day["open"].iloc[0])),
            _pct(float(day["close"].iloc[-1]), prev))


def _rvol(bars: pd.DataFrame, moment: pd.Timestamp) -> float | None:
    """Volume up to ``moment`` against the same time on the sessions before."""
    clock = (moment - BAR).time()
    until = bars[[t <= clock for t in bars.index.time]]["volume"]
    by_day = until.groupby(until.index.date).sum()
    past = by_day[by_day.index < moment.date()].tail(RVOL_DAYS)
    today = by_day.get(moment.date())
    if today is None or len(past) < RVOL_MIN_DAYS or not past.mean():
        return None
    return round(float(today / past.mean()), 2)


def assess(trade: dict, bars: pd.DataFrame, market: pd.DataFrame | None = None,
           sector: list[pd.DataFrame] | None = None) -> dict:
    """Measure one closed trade. ``bars``: 5-minute bars on an Eastern index, from before its
    entry to at least the end of its exit day. Raises ``Unmeasurable``."""
    bars = regular_bars(bars)
    entry, exit_price = float(trade["entry"]), float(trade["exit_price"])
    risk = entry - float(trade["init_stop"] or 0)
    if not trade["init_stop"] or risk <= 0:
        raise Unmeasurable("no stop below the entry")
    bought, sold = (pd.Timestamp(trade[k], unit="s", tz="UTC").tz_convert(_ET)
                    for k in ("filled_ts", "closed_ts"))
    held = bars[(bars.index + BAR > bought) & (bars.index <= sold)]
    if held.empty or held.index[0] > bought:
        raise Unmeasurable("no 5-minute bar at the entry")
    first, last = held.iloc[0], held.iloc[-1]
    if not first["low"] * (1 - PRICE_SLACK) <= entry <= first["high"] * (1 + PRICE_SLACK):
        raise Unmeasurable("the entry price is not in that minute's bar (a split, or other data)")
    exit_bar = held.index[-1]
    if sold.date() != exit_bar.date():
        raise Unmeasurable("no 5-minute bars on the exit day")
    sold_in_bar = sold < exit_bar + BAR             # else sold after the last bar had ended

    # points the price surely touched while we were in: (when, high, low)
    sure = [(bought, entry, entry), (sold, exit_price, exit_price)]
    inner = held.iloc[1:-1] if sold_in_bar else held.iloc[1:]
    sure += [(t + BAR, h, lo) for t, h, lo in zip(inner.index, inner["high"], inner["low"])]
    if len(held) > 1:
        sure.append((held.index[0] + BAR, first["close"], first["close"]))
        if sold_in_bar:
            sure.append((exit_bar, last["open"], last["open"]))
    best_at, best = max(((t, h) for t, h, _ in sure), key=lambda p: p[1])
    worst = min(lo for _, _, lo in sure)

    def r(price: float | None) -> float | None:
        return None if price is None else round((price - entry) / risk, 2)

    out = {
        "best_r": r(best), "worst_r": r(worst),
        "best_r_max": r(max(best, float(held["high"].max()))),
        "worst_r_max": r(min(worst, float(held["low"].min()))),
        "best_after_min": round((best_at - bought).total_seconds() / 60),
        "held_min": round((sold - bought).total_seconds() / 60),
        "kept_pct": round((exit_price - entry) / (best - entry) * 100) if best > entry else None,
    }

    # after we left: 1R here is the same 1R, counted from the exit
    after = bars[(bars.index.date == sold.date()) & (bars.index >= sold)]
    day_end = pd.Timestamp.combine(sold.date(), regular_end(sold.date())).tz_localize(_ET)
    for minutes in (30, 60):
        moment = sold + pd.Timedelta(minutes=minutes)
        price = _price_at(bars, moment) if moment <= day_end else None
        out[f"after_{minutes}_r"] = None if price is None else round((price - exit_price) / risk, 2)
    if len(after):
        out["after_close_r"] = round((float(after["close"].iloc[-1]) - exit_price) / risk, 2)
        out["after_best_r"] = round((float(after["high"].max()) - exit_price) / risk, 2)
    else:
        out["after_close_r"] = out["after_best_r"] = None

    # the book fills a stop at the stop; the market may have opened the bar below it
    fill = exit_price
    if trade["close_reason"] == "stop_hit" and sold_in_bar and len(held) > 1:
        fill = min(exit_price, float(last["open"]))
    out["real_exit"] = round(fill, 4)
    out["stop_slip_usd"] = round((fill - exit_price) * float(trade["shares"]), 2)

    today, before = _day(bars, bought.date()), bars[bars.index.date < bought.date()]
    out["gap_pct"] = (_pct(float(today["open"].iloc[0]), float(before["close"].iloc[-1]))
                      if len(before) else None)
    out["rvol"] = _rvol(bars, bought)
    out["stock_to_entry_pct"], out["stock_day_pct"] = _move(bars, bought)
    out["market_to_entry_pct"] = out["market_day_pct"] = None
    if market is not None and len(market):
        out["market_to_entry_pct"], out["market_day_pct"] = _move(regular_bars(market), bought)
    legs = [_move(regular_bars(s), bought) for s in sector or [] if len(s)]
    for key, values in zip(("sector_to_entry_pct", "sector_day_pct"), zip(*legs) if legs else ((), ())):
        known = [v for v in values if v is not None]
        out[key] = round(sum(known) / len(known), 2) if known else None
    return out


# ----------------------------------------------------------------------------- the worker's part
def _yahoo(ticker: str) -> pd.DataFrame:
    from stockanalyzer.replay import yf_intraday
    return yf_intraday(ticker, "5m", "60d")


def _archive(ticker: str) -> pd.DataFrame:
    return bar_archive.load(ticker)


class _Cache:
    """Each ticker's bars once per look; None when they can't be loaded."""

    def __init__(self, recent: Bars, old: Bars):
        self.load, self.seen = {False: recent, True: old}, {}

    def get(self, ticker: str, old: bool) -> pd.DataFrame | None:
        if (ticker, old) not in self.seen:
            try:
                bars = self.load[old](ticker)
            except Exception as exc:
                log.warning("trade quality: no bars for %s (%s)", ticker, exc)
                bars = None
            self.seen[ticker, old] = bars if bars is not None and len(bars) else None
        return self.seen[ticker, old]


def update(now: datetime | None = None, recent: Bars = _yahoo, old: Bars = _archive) -> int:
    """Measure closed trades of finished sessions that have no result yet, newest first and
    ``TICKERS_PER_LOOK`` tickers at a time. Returns how many were written."""
    now = now or datetime.now(timezone.utc)
    done_until = pd.Timestamp.combine(bar_archive.last_finished_session(now) + timedelta(days=1),
                                      time()).tz_localize(_ET).timestamp()
    pending = _REPOSITORY.pending(done_until, VERSION, retry_before=now - RETRY_AFTER,
                                  retry_from=now.timestamp() - RETRY_DAYS * 86400)
    tickers = list(dict.fromkeys(t["ticker"] for t in pending))[:TICKERS_PER_LOOK]
    cache, written = _Cache(recent, old), 0
    for trade in pending:
        if trade["ticker"] not in tickers:
            continue
        is_old = now.timestamp() - trade["filled_ts"] > YAHOO_DAYS * 86400
        bars = cache.get(trade["ticker"], is_old)
        try:
            if bars is None:
                raise Unmeasurable("older than the 60 days Yahoo keeps, and not in the archive"
                                   if is_old else "the price bars could not be loaded")
            name, _ = sectors.underlying_of(trade["ticker"], trade["user_id"])
            legs = [cache.get(n, is_old) for n in sectors.BENCHMARKS.get(name, ())]
            result = assess(trade, bars, cache.get(MARKET, is_old),
                            [leg for leg in legs if leg is not None])
        except Unmeasurable as exc:
            result = {"missing": str(exc)}
        except Exception:                   # one odd trade must not stop the others
            log.exception("trade quality failed for %s", trade["id"])
            result = {"missing": "the calculation failed"}
        _REPOSITORY.save(trade["id"], VERSION, result, now)
        written += 1
    if written:
        log.info("trade quality: %s trades measured", written)
    return written
