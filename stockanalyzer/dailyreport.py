"""What every bot and ticker did on a trading day, and how it came out.

``summarize`` turns book rows into a report for any period ``[start, end)``; a day is
one such period, so a week or a month is the same call with a longer one. The book
(``trades``) stays the source of truth. The worker freezes each finished day in
``daily_reports`` because one thing cannot be recomputed later: the closing price, and
so the open P&L, of the positions still held that evening.

Days are New York days. A position counts as *opened* on the day it filled (an armed
order that never filled is not a trade) and as *closed* on the day it was sold, whatever
day it was opened: a swing bought on Monday and sold on Thursday is in Thursday's closed
list, marked ``carried``.

The report thread runs in the radar worker beside the radar loop. It only reads the
book, and it never raises into the worker.

    python -m stockanalyzer.dailyreport --user NAME [--day 2026-12-23] [--csv]
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Iterable, Iterator

import pandas as pd

from stockanalyzer import traders
from stockanalyzer.bar_archive import is_trading_day, last_finished_session
from stockanalyzer.db.repositories.daily_reports import DailyReportRepository
from stockanalyzer.version import release

log = logging.getLogger(__name__)

ET = "America/New_York"
TICK_S = 300.0                  # how often the worker looks for a day to report
CATCH_UP_SESSIONS = 5           # a worker that was down fills in this many past sessions
AFTER_HOURS_END = time(20, 0)   # manual trades can still close until then

_REPOSITORY = DailyReportRepository()


def day_bounds(day: date) -> tuple[float, float]:
    """Epoch seconds of ``[00:00, next 00:00)`` New York time."""
    return tuple(pd.Timestamp(d).tz_localize(ET).timestamp()
                 for d in (day, day + timedelta(days=1)))


def _et(ts: float) -> pd.Timestamp:
    return pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(ET)


def _row(trade: dict, start: float, end: float, close: float | None) -> dict:
    closed = trade["closed_ts"] is not None and trade["closed_ts"] < end
    filled = _et(trade["filled_ts"])
    until = _et(trade["closed_ts"] if closed else end - 1)
    if closed:
        price, pnl, pct = trade["exit_price"], trade["pnl_usd"], trade["pnl_pct"]
    elif close is None:
        price = pnl = pct = None
    else:                           # same rule as a close: net of the round-trip fee
        price = round(close, 4)
        pnl = round((close - trade["entry"]) * trade["shares"] - (trade["fee_usd"] or 0), 2)
        pct = round(pnl / trade["stake"] * 100, 2) if trade["stake"] else None
    risk = (trade["entry"] - trade["init_stop"]) * trade["shares"]
    return {
        "id": trade["id"], "ticker": trade["ticker"], "bot": trade["trader"],
        "category": traders.category_of(trade["trader"]), "setup": trade["setup"] or "?",
        "idea": trade["cohort_id"] or trade["id"],
        "opened": filled.strftime("%Y-%m-%d %H:%M"),
        "closed": until.strftime("%Y-%m-%d %H:%M") if closed else None,
        "days_held": (until.date() - filled.date()).days,
        "carried": trade["filled_ts"] < start,
        "entry": trade["entry"], "stop": trade["stop"], "target": trade["target"],
        "price": price, "stake": trade["stake"], "fee_usd": trade["fee_usd"] or 0.0,
        "pnl_usd": pnl, "pnl_pct": pct,
        "r": round(pnl / risk, 2) if pnl is not None and risk > 0 else None,
        "reason": trade["close_reason"] if closed else None,
    }


def _totals(rows: list[dict], opened: int) -> dict:
    closed = [r for r in rows if r["closed"]]
    held = [r for r in rows if not r["closed"]]
    priced = [r["pnl_usd"] for r in held if r["pnl_usd"] is not None]
    wins = sum(r["pnl_usd"] > 0 for r in closed)
    return {
        "opened": opened, "closed": len(closed), "wins": wins, "losses": len(closed) - wins,
        "win_rate": round(wins / len(closed) * 100) if closed else None,
        "realized_usd": round(sum(r["pnl_usd"] for r in closed), 2),
        "realized_r": round(sum(r["r"] or 0 for r in closed), 2),
        "fees_usd": round(sum(r["fee_usd"] for r in closed), 2),
        # several bots can trade one plan: how many separate ideas were closed
        "ideas_closed": len({r["idea"] for r in closed}),
        "held": len(held), "unpriced": len(held) - len(priced),
        "unrealized_usd": round(sum(priced), 2),
    }


def summarize(trades: Iterable[dict], start: float, end: float,
              closes: dict[str, float] | None = None) -> dict:
    """The report of ``[start, end)``: totals, the same per bot, ticker and kind of
    trading, and the closed and still-held positions behind them. ``closes`` prices the
    held positions; one without a price is counted in ``unpriced``, never as zero."""
    closes = closes or {}
    rows = [_row(t, start, end, closes.get(t["ticker"])) for t in trades]

    def totals(items: list[dict]) -> dict:
        return _totals(items, opened=sum(not r["carried"] for r in items))

    def by(key: str) -> dict[str, dict]:
        groups: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            groups[row[key]].append(row)
        return {name: totals(items) for name, items in sorted(groups.items())}

    return {
        "totals": totals(rows), "bots": by("bot"), "tickers": by("ticker"),
        "categories": by("category"),
        "closed": [r for r in rows if r["closed"]],
        "held": [r for r in rows if not r["closed"]],
    }


def report(day: date, *, user_id: str) -> dict:
    """The frozen report of ``day``; before it exists (today, or a day from before
    reports were kept) the same report from the book, with held positions unpriced and
    ``updated_at`` None."""
    saved = _REPOSITORY.get(user_id, day)
    if saved is not None:
        return saved
    bounds = day_bounds(day)
    return {"day": day.isoformat(), "updated_at": None,
            **summarize(_REPOSITORY.positions(user_id, *bounds), *bounds)}


def daily_closes(tickers: list[str]) -> dict[date, dict[str, float]]:
    """Regular-session closes of the last sessions, ``{day: {ticker: close}}``."""
    import yfinance as yf

    frame = yf.download(tickers, period="10d", interval="1d", auto_adjust=False,
                        progress=False, threads=False)
    if frame is None or frame.empty:
        return {}
    close = frame["Close"]
    if isinstance(close, pd.Series):
        close = close.to_frame(tickers[0])
    return {pd.Timestamp(ts).date(): {str(t): float(v) for t, v in row.dropna().items()}
            for ts, row in close.iterrows()}


def _due(now: datetime, saved_at: Callable[[date], datetime | None]) -> list[date]:
    """Finished sessions to write: those without a report, and those last written
    before after-hours trading ended, once it has."""
    due, day = [], last_finished_session(now)
    for _ in range(CATCH_UP_SESSIONS):
        final = pd.Timestamp(datetime.combine(day, AFTER_HOURS_END)).tz_localize(ET)
        at = saved_at(day)
        if at is None or at < final <= now:
            due.append(day)
        day -= timedelta(days=1)
        while not is_trading_day(day):
            day -= timedelta(days=1)
    return due[::-1]


def write_due(now: datetime | None = None,
              load_closes: Callable[[list[str]], dict] = daily_closes) -> int:
    """Write every report that is due, for every user with trades. Returns how many."""
    now = now or datetime.now(timezone.utc)
    pending = []
    for user_id in _REPOSITORY.owners():
        saved: dict[date, dict | None] = {}

        def saved_at(day: date) -> datetime | None:
            saved[day] = _REPOSITORY.get(user_id, day)
            return saved[day]["updated_at"] if saved[day] else None

        for day in _due(now, saved_at):
            bounds = day_bounds(day)
            pending.append((user_id, day, bounds, saved[day],
                            _REPOSITORY.positions(user_id, *bounds)))
    if not pending:
        return 0
    held = sorted({t["ticker"] for _, _, (_, end), _, rows in pending for t in rows
                   if t["closed_ts"] is None or t["closed_ts"] >= end})
    closes: dict = {}
    if held:
        try:
            closes = load_closes(held)
        except Exception:           # the trades still get their report, unpriced
            log.warning("daily report: no closing prices", exc_info=True)
    for user_id, day, bounds, saved, rows in pending:
        known = {r["ticker"]: r["price"] for r in (saved or {}).get("held", [])
                 if r["price"] is not None}
        payload = {"day": day.isoformat(), "release": release(),
                   **summarize(rows, *bounds, {**known, **closes.get(day, {})})}
        _REPOSITORY.save(user_id, day, payload, now)
        log.info("daily report saved user=%s day=%s opened=%s closed=%s realized=%s",
                 user_id, day, payload["totals"]["opened"], payload["totals"]["closed"],
                 payload["totals"]["realized_usd"])
    return len(pending)


@contextmanager
def report_thread(stop: threading.Event, tick_s: float = TICK_S,
                  write: Callable[[], int] = write_due) -> Iterator[threading.Thread]:
    """Write due reports on a daemon thread until ``stop`` is set."""
    def run() -> None:
        while not stop.wait(tick_s):
            try:
                write()
            except Exception:
                log.warning("daily report failed", exc_info=True)

    thread = threading.Thread(target=run, name="daily-report", daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        stop.set()
        thread.join(timeout=15)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    from sqlalchemy import select

    from stockanalyzer.config import Settings
    from stockanalyzer.db.models import User
    from stockanalyzer.db.session import configure_engine, session_scope

    parser = argparse.ArgumentParser(description="Print one day's report")
    parser.add_argument("--user", required=True)
    parser.add_argument("--day", type=date.fromisoformat, default=None,
                        help="YYYY-MM-DD; default: the last finished session")
    parser.add_argument("--csv", action="store_true", help="closed and held positions as CSV")
    args = parser.parse_args(argv)
    configure_engine(Settings.from_env().database_url)
    with session_scope() as s:
        user_id = s.scalar(select(User.id).where(User.username == args.user))
    if user_id is None:
        parser.error(f"no user {args.user!r}")
    out = report(args.day or last_finished_session(), user_id=user_id)
    if args.csv:
        print(pd.DataFrame(out["closed"] + out["held"]).to_csv(index=False), end="")
    else:
        print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
