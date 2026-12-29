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

Every bot is a portfolio of ``ACCOUNT_USD``. Its day result (``day_usd``) is what the day
itself added: a position held overnight counts from the previous close, not from its entry,
so a five-day swing does not put five days of profit on the day it is sold. It is shown as
a percentage of the account (``day_pct``: eight $1,000 trades that made $100 are +1%) and
of the money those trades used (``traded_pct``: $100 on $8,000 is +1.25%). The account is
never compounded, so daily percentages add up to the week's.

Costs are paid per order: half of a trade's round-trip fee, and half of its modeled execution
cost (spread and slippage, ``costs.round_trip_cost``), on the day it is bought and half on the
day it is sold. A position still held has only paid for its buy. Trades booked before the
execution cost was recorded keep the result they were booked with; theirs is None, not zero.

The long-term portfolio bots (``stockanalyzer.portfoliobots``) keep their own accounts,
with the value of every day in them, so their part (``portfolios``) is read from there
each time and never frozen. It is not in the totals: those accounts are $100,000 each.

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

from stockanalyzer import costs, portfoliobots, traders, tradequality
from stockanalyzer.bar_archive import is_trading_day, last_finished_session
from stockanalyzer.data.market_session import Session, classify
from stockanalyzer.db.repositories.daily_reports import DailyReportRepository
from stockanalyzer.version import release

log = logging.getLogger(__name__)

ET = "America/New_York"
ACCOUNT_USD = 10_000.0          # what each bot's portfolio is assumed to hold
TICK_S = 300.0                  # how often the worker looks for a day to report
CATCH_UP_SESSIONS = 5           # a worker that was down fills in this many past sessions
BACKFILL_SESSIONS = 20          # older sessions without a report, filled in per look
AFTER_HOURS_END = time(20, 0)   # manual trades can still close until then

_REPOSITORY = DailyReportRepository()


def day_bounds(day: date) -> tuple[float, float]:
    """Epoch seconds of ``[00:00, next 00:00)`` New York time."""
    return tuple(pd.Timestamp(d).tz_localize(ET).timestamp()
                 for d in (day, day + timedelta(days=1)))


def _et(ts: float) -> pd.Timestamp:
    return pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(ET)


def previous_session(day: date) -> date:
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def _open_pnl(trade: dict, price: float) -> float:
    """Of a position not sold yet: only the buy's half of the costs is paid."""
    return costs.open_pnl(trade, price, orders=1).net_usd


def order_costs(trade: dict) -> tuple[float, float | None]:
    """(fee, execution cost) of one order, in $; the latter None when never recorded."""
    per_share = costs.drag_per_share(trade)
    return ((trade["fee_usd"] or 0.0) / 2,
            None if per_share is None else per_share * trade["shares"] / 2)


def _row(trade: dict, start: float, end: float, close: float | None,
         prev_close: float | None) -> dict:
    closed = trade["closed_ts"] is not None and trade["closed_ts"] < end
    filled = _et(trade["filled_ts"])
    until = _et(trade["closed_ts"] if closed else end - 1)
    gross = None
    if closed:
        price, pnl, pct = trade["exit_price"], trade["pnl_usd"], trade["pnl_pct"]
        gross = round(costs.booked_pnl(trade).gross_usd, 2)
    elif close is None:
        price = pnl = pct = None
    else:
        price = round(close, 4)
        gross = round((close - trade["entry"]) * trade["shares"], 2)
        pnl = round(_open_pnl(trade, close), 2)
        pct = round(pnl / trade["stake"] * 100, 2) if trade["stake"] else None
    carried = trade["filled_ts"] < start
    if not carried:
        prev_close, day_usd = None, pnl
    elif pnl is None or prev_close is None:
        day_usd = None
    else:
        day_usd = round(pnl - _open_pnl(trade, prev_close), 2)
    risk = (trade["entry"] - trade["init_stop"]) * trade["shares"]
    fee, drag = order_costs(trade)
    paid, paid_today = (2 if closed else 1), (not carried) + closed
    return {
        "id": trade["id"], "ticker": trade["ticker"], "bot": trade["trader"],
        "category": traders.category_of(trade["trader"]), "setup": trade["setup"] or "?",
        "idea": trade["cohort_id"] or trade["id"],
        "opened": filled.strftime("%Y-%m-%d %H:%M"),
        "closed": until.strftime("%Y-%m-%d %H:%M") if closed else None,
        "days_held": (until.date() - filled.date()).days,
        "carried": carried,
        "entry": trade["entry"], "stop": trade["stop"], "target": trade["target"],
        "price": price, "stake": trade["stake"],
        # paid so far, and in this period; pnl_usd = gross_usd - fee_usd - drag_usd
        "fee_usd": fee * paid, "day_fee_usd": fee * paid_today,
        "drag_usd": None if drag is None else round(drag * paid, 4),
        "day_drag_usd": None if drag is None else round(drag * paid_today, 4),
        "cost_basis": costs.cost_basis(trade),
        "gross_usd": gross, "pnl_usd": pnl, "pnl_pct": pct,
        "prev_close": prev_close, "day_usd": day_usd,
        "day_pct_of_account": None if day_usd is None else round(day_usd / ACCOUNT_USD * 100, 3),
        "r": round(pnl / risk, 2) if pnl is not None and risk > 0 else None,
        "reason": trade["close_reason"] if closed else None,
    }


def _peak_usd(rows: list[dict]) -> float:
    """The most money in positions at one moment; money freed in a minute is reusable in it."""
    moves = [(r["opened"], 1, r["stake"]) for r in rows]
    moves += [(r["closed"], 0 if r["closed"] > r["opened"] else 2, -r["stake"])
              for r in rows if r["closed"]]
    now = peak = 0.0
    for *_, usd in sorted(moves):
        now += usd
        peak = max(peak, now)
    return round(peak, 2)


def _totals(rows: list[dict], opened: int) -> dict:
    closed = [r for r in rows if r["closed"]]
    held = [r for r in rows if not r["closed"]]
    priced = [r["pnl_usd"] for r in held if r["pnl_usd"] is not None]
    wins = sum(r["pnl_usd"] > 0 for r in closed)
    known = [r for r in rows if r["day_usd"] is not None]
    day_usd = round(sum(r["day_usd"] for r in known), 2) if known else None
    traded = sum(r["stake"] for r in known)
    account = ACCOUNT_USD * len({r["bot"] for r in rows})
    return {
        "account_usd": account, "day_usd": day_usd,
        "day_pct": round(day_usd / account * 100, 2) if known else None,
        "traded_usd": round(traded, 2),
        "traded_pct": round(day_usd / traded * 100, 2) if traded else None,
        "day_unknown": len(rows) - len(known), "peak_usd": _peak_usd(rows),
        "opened": opened, "closed": len(closed), "wins": wins, "losses": len(closed) - wins,
        "win_rate": round(wins / len(closed) * 100) if closed else None,
        "realized_usd": round(sum(r["pnl_usd"] for r in closed), 2),
        "realized_r": round(sum(r["r"] or 0 for r in closed), 2),
        "fees_usd": round(sum(r["day_fee_usd"] for r in rows), 2),
        "drag_usd": round(sum(r["day_drag_usd"] or 0.0 for r in rows), 2),
        # trades booked before their execution cost was recorded
        "drag_unknown": sum(r["drag_usd"] is None for r in rows),
        # several bots can trade one plan: how many separate ideas were closed
        "ideas_closed": len({r["idea"] for r in closed}),
        "held": len(held), "unpriced": len(held) - len(priced),
        "unrealized_usd": round(sum(priced), 2),
    }


def summarize(trades: Iterable[dict], start: float, end: float,
              closes: dict[str, float] | None = None,
              prev_closes: dict[str, float] | None = None) -> dict:
    """The report of ``[start, end)``: totals, the same per bot, ticker and kind of
    trading, and the closed and still-held positions behind them. ``closes`` prices the
    held positions; one without a price is counted in ``unpriced``, never as zero.
    ``prev_closes`` (the last session before ``start``) is where the result of positions
    carried into the period begins; without it they are counted in ``day_unknown``."""
    closes, prev_closes = closes or {}, prev_closes or {}
    rows = [_row(t, start, end, closes.get(t["ticker"]), prev_closes.get(t["ticker"]))
            for t in trades]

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


def portfolio_day(account: dict, day: date) -> dict | None:
    """What one long-term portfolio bot did on ``day``; None before it started.
    ``day_usd`` is the change of the whole account since its previous day, dividends and
    costs included, and ``day_pct`` is that out of the starting cash, as for the other
    bots. Both are None while the account has no prices of that day (``prices_of``)."""
    state, ds = account["state"], day.isoformat()
    if ds < state["start_day"]:
        return None
    # a day can be stored twice (Tel Aviv closes first): the last one is the full day
    value = {row["day"]: row["equity"] for row in state.get("equity", [])}
    before = [d for d in sorted(value) if d < ds]
    start = state["start_cash"]
    day_usd = None
    if ds in value:
        day_usd = round(value[ds] - (value[before[-1]] if before else start), 2)
    held = ([p for part in state["parts"].values() for p in part["positions"]]
            if "parts" in state else state["positions"])
    sold = state.get("closed", [])
    closed = [{
        "ticker": t["tk"], "bot": account["name"], "opened": t["buy_day"], "closed": t["sell_day"],
        "days_held": (date.fromisoformat(t["sell_day"]) - date.fromisoformat(t["buy_day"])).days,
        "stake": round(t["size"], 2), "pnl_usd": round(t["pnl"], 2), "pnl_pct": round(t["pct"], 2),
        "reason": t["why"]} for t in sold if t["sell_day"] == ds]
    return {
        "bot": account["name"], "prices_of": account["last_day"],
        "day_usd": day_usd, "day_pct": None if day_usd is None else round(day_usd / start * 100, 2),
        "value_usd": round(value[ds], 2) if ds in value else None,
        "total_pct": round((value[ds] / start - 1) * 100, 2) if ds in value else None,
        "opened": sum(p["buy_day"] == ds for p in held + sold), "closed": closed,
        "realized_usd": round(sum(t["pnl_usd"] for t in closed), 2),
        "held": (sum(p["buy_day"] <= ds for p in held)
                 + sum(t["buy_day"] <= ds < t["sell_day"] for t in sold)),
    }


def portfolios(day: date) -> list[dict]:
    rows = (portfolio_day(account, day) for account in portfoliobots.accounts())
    return [row for row in rows if row is not None]


def positions_frame(report: dict) -> pd.DataFrame:
    """Every closed and held position of a report, for the CSV."""
    return pd.DataFrame(report["closed"] + [t for p in report["portfolios"] for t in p["closed"]]
                        + report["held"])


def _saved_closes(user_id: str, day: date) -> dict[str, float]:
    """The closing prices kept in the saved report of ``day``."""
    saved = _REPOSITORY.get(user_id, day)
    return {r["ticker"]: r["price"] for r in (saved or {}).get("held", [])
            if r["price"] is not None}


def report(day: date, *, user_id: str) -> dict:
    """The frozen report of ``day``; before it exists (today, or a day from before
    reports were kept) the same report from the book, with held positions unpriced and
    ``updated_at`` None."""
    saved = _REPOSITORY.get(user_id, day)
    if saved is not None:
        return {**saved, "portfolios": portfolios(day)}
    bounds = day_bounds(day)
    return {"day": day.isoformat(), "updated_at": None, "portfolios": portfolios(day),
            **summarize(_REPOSITORY.positions(user_id, *bounds), *bounds,
                        prev_closes=_saved_closes(user_id, previous_session(day)))}


def as_traded(close: pd.DataFrame, splits: pd.DataFrame) -> pd.DataFrame:
    """Undo the provider's split adjustment: the prices the book saw on those days."""
    ratio = splits.reindex_like(close).fillna(0.0).replace(0.0, 1.0)
    later = ratio[::-1].cumprod()[::-1].shift(-1).fillna(1.0)       # splits after each day
    return close * later


def daily_closes(tickers: list[str], since: date | None = None) -> dict[date, dict[str, float]]:
    """Regular-session closes from ``since`` (default: the last sessions) to now,
    ``{day: {ticker: close}}``, as they traded that day."""
    import yfinance as yf

    span = {"period": "10d"} if since is None else {"start": since.isoformat()}
    frame = yf.download(tickers, interval="1d", auto_adjust=False, actions=True,
                        progress=False, threads=False, **span)
    if frame is None or frame.empty:
        return {}
    close, splits = frame["Close"], frame["Stock Splits"]
    if isinstance(close, pd.Series):
        close, splits = close.to_frame(tickers[0]), splits.to_frame(tickers[0])
    close = as_traded(close, splits)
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
        day = previous_session(day)
    return due[::-1]


def _to_price(days: Iterable[tuple[list[dict], tuple[float, float]]]) -> list[str]:
    """Tickers that need a close: held that evening, or carried into the day."""
    return sorted({t["ticker"] for rows, (start, end) in days for t in rows
                   if t["closed_ts"] is None or t["closed_ts"] >= end or t["filled_ts"] < start})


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
    held = _to_price((rows, bounds) for _, _, bounds, _, rows in pending)
    closes: dict = {}
    if held:
        try:
            closes = load_closes(held)
        except Exception:           # the trades still get their report, unpriced
            log.warning("daily report: no closing prices", exc_info=True)
    for user_id, day, bounds, saved, rows in pending:
        known = {r["ticker"]: r["price"] for r in (saved or {}).get("held", [])
                 if r["price"] is not None}
        before = previous_session(day)
        known_prev = {r["ticker"]: r["prev_close"]
                      for r in (saved or {}).get("held", []) + (saved or {}).get("closed", [])
                      if r["prev_close"] is not None}
        payload = {"day": day.isoformat(), "release": release(),
                   **summarize(rows, *bounds, {**known, **closes.get(day, {})},
                               {**known_prev, **_saved_closes(user_id, before),
                                **closes.get(before, {})})}
        _REPOSITORY.save(user_id, day, payload, now)
        log.info("daily report saved user=%s day=%s opened=%s closed=%s realized=%s",
                 user_id, day, payload["totals"]["opened"], payload["totals"]["closed"],
                 payload["totals"]["realized_usd"])
    return len(pending)


def backfill(now: datetime | None = None,
             load_closes: Callable[[list[str], date], dict] = daily_closes) -> int:
    """Write reports of sessions from before reports were kept, newest first, a batch per
    look, back to each user's first trade. Nothing is written when prices don't arrive:
    unlike today's report, an old day can wait. Returns how many."""
    now = now or datetime.now(timezone.utc)
    recent, pending = last_finished_session(now), []
    for _ in range(CATCH_UP_SESSIONS - 1):              # write_due's days
        recent = previous_session(recent)
    for user_id in _REPOSITORY.owners():
        first = _REPOSITORY.first_fill(user_id)
        if first is None:
            continue
        saved, day, left = _REPOSITORY.saved_days(user_id), previous_session(recent), BACKFILL_SESSIONS
        while day >= _et(first).date() and left:
            if day not in saved:
                bounds = day_bounds(day)
                pending.append((user_id, day, bounds, _REPOSITORY.positions(user_id, *bounds)))
                left -= 1
            day = previous_session(day)
    if not pending:
        return 0
    held = _to_price((rows, bounds) for _, _, bounds, rows in pending)
    closes = {}
    if held:
        oldest = previous_session(min(day for _, day, _, _ in pending))
        closes = load_closes(held, oldest)
        if not closes:
            return 0
    for user_id, day, bounds, rows in pending:
        payload = {"day": day.isoformat(), "release": release(),
                   **summarize(rows, *bounds, closes.get(day, {}),
                               closes.get(previous_session(day), {}))}
        _REPOSITORY.save(user_id, day, payload, now)
    log.info("daily report: %s older days filled in", len(pending))
    return len(pending)


def look(now: datetime | None = None) -> int:
    """One look of the report thread. The slow downloads for past days and for trade
    quality wait until the market is closed, so they never compete with live prices."""
    now = now or datetime.now(timezone.utc)
    done = write_due(now)
    if classify(pd.Timestamp(now)) != Session.REGULAR:
        done += backfill(now) + tradequality.update(now)
    return done


@contextmanager
def report_thread(stop: threading.Event, tick_s: float = TICK_S,
                  write: Callable[[], int] = look) -> Iterator[threading.Thread]:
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
        print(positions_frame(out).to_csv(index=False), end="")
    else:
        print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
