"""Paper-trade journal — every radar notice is recorded as a proposition and
later judged against what the market actually did. It measures the alert: the price move
from the alert to its exit, with no size and no costs. It is not an account result.

The point is the feedback loop: per alert level (60/70/80%) you can inspect
win rate and average result, and keep calibrating the algorithm with evidence.

Records persist through
:class:`~stockanalyzer.db.repositories.paper_trades.PaperTradeRepository`
(SQLAlchemy, PostgreSQL in production), scoped to one owner via the keyword-only
``user_id``.  Outcome judging is pure (`judge_outcome`) and conservative: on a
bar where both stop and target were touched, the stop counts first.
"""
from __future__ import annotations

import time

from .db.repositories.paper_trades import PaperTradeRepository

_REPOSITORY = PaperTradeRepository()
_DECIDED = {"target_hit", "stop_hit", "expired"}
_FINAL = _DECIDED | {"not_triggered", "invalid_fill"}


def _owner(user_id: str | None) -> str:
    if not user_id:
        raise ValueError("user_id is required")
    return user_id


def load(*, user_id: str) -> list[dict]:
    return _REPOSITORY.list(_owner(user_id))


def recent_duplicate(records: list[dict], ticker: str, level: int,
                     ts: float, hours: float = 24.0) -> bool:
    """True if the same (ticker, level) was already recorded within ``hours``."""
    cutoff = ts - hours * 3600
    return any(r.get("ticker") == ticker and r.get("level") == level
               and r.get("ts", 0) >= cutoff for r in records)


def record(rec: dict, *, user_id: str) -> bool:
    """Append a proposition unless it's a fresh duplicate. Returns True if stored."""
    return _REPOSITORY.insert(_owner(user_id), rec)


# ── outcome judging (pure) ────────────────────────────────────────────────── #

def judge_outcome(bars: list[tuple[float, float, float, float]], entry: float,
                  stop: float, target: float, trigger: float | None = None,
                  horizon_days: int = 3, wait_days: int | None = None) -> tuple[str, float]:
    """Judge a LONG proposition against daily (open, high, low, close) bars after the alert.

    breakout_wait records carry ``trigger``: the trade activates only on a bar whose CLOSE
    clears it, filling at that close, within ``wait_days`` (default ``horizon_days``). Active
    trades: the open comes first, so a gap below the stop sells at the open and a gap above
    the target sells at the target (as the virtual book does); inside the day the stop counts
    before the target; after ``horizon_days`` active days it expires at the close. A fill at
    or beyond its own stop or target was never a trade: ``invalid_fill``, no result.
    Returns (status, result_pct): the price move of the alert, before any cost.
    """
    def move(price: float) -> float:
        return round((price / entry - 1) * 100, 2)

    active = trigger is None
    if active and not 0 < stop < entry < target:
        return "invalid_fill", 0.0
    waited = active_days = 0
    for open_, high, low, close in bars:
        if not active:
            if close >= trigger:
                if not 0 < stop < close < target:
                    return "invalid_fill", 0.0
                active, entry = True, close
                active_days += 1
                continue
            waited += 1
            if waited >= (wait_days or horizon_days):
                return "not_triggered", 0.0
            continue
        if open_ <= stop:
            return "stop_hit", move(open_)
        if open_ >= target:
            return "target_hit", move(target)
        if low <= stop:
            return "stop_hit", move(stop)
        if high >= target:
            return "target_hit", move(target)
        active_days += 1
        if active_days >= horizon_days:
            return "expired", move(close)
    return "open", move(bars[-1][3]) if active and bars else 0.0


def _days_after(df, ticker: str, alert_ts: float, now: float) -> tuple[list[tuple], str | None, tuple | None]:
    """(finished daily bars after the alert's day, the first day that is missing, the alert
    day's own bar). A day still trading has no close yet, and nothing after a missing day can
    be judged: what happened on it might have ended the trade."""
    import pandas as pd
    from .data.schedule import calendar

    index = pd.DatetimeIndex(df.index)
    dates = (index.tz_localize(None) if index.tz is not None else index).normalize()
    rows = {day: tuple(float(v) for v in bar) for day, bar in zip(
        dates, df[["open", "high", "low", "close"]].itertuples(index=False))}
    tel_aviv = ticker.upper().endswith(".TA")
    zone = "Asia/Jerusalem" if tel_aviv else "America/New_York"
    alert_day = pd.Timestamp(alert_ts, unit="s", tz="UTC").tz_convert(zone).tz_localize(None).normalize()
    today = pd.Timestamp(now, unit="s", tz="UTC").tz_convert(zone).tz_localize(None).normalize()
    if "." in ticker and not tel_aviv or "-" in ticker:       # an exchange without a calendar here
        expected = [d for d in sorted(rows) if alert_day < d < today]
    else:
        cal = calendar("ta" if tel_aviv else "us")
        expected = [d for d in cal.sessions_in_range(alert_day + pd.Timedelta(days=1), today)
                    if cal.session_close(d).timestamp() <= now]
    bars = []
    for day in expected:
        if day not in rows or not all(0 < v < float("inf") for v in rows[day]):
            return bars, str(day.date()), rows.get(alert_day)
        bars.append(rows[day])
    return bars, None, rows.get(alert_day)


def evaluate_all(frames_by_ticker: dict, *, user_id: str, now: float | None = None) -> list[dict]:
    """Re-judge every non-final record using fresh daily frames. Saves + returns.

    Two notes travel with the returned records and are not stored: ``missing_day``, the
    first session without a bar (the record stays as far as it was judged), and
    ``alert_day_touched``: the alert's own day reached the stop or the target, and a daily
    bar can't say whether before or after the alert."""
    now = now or time.time()
    user_id = _owner(user_id)
    records = _REPOSITORY.list(user_id)
    for r in records:
        if r.get("status") in _FINAL:
            continue
        df = frames_by_ticker.get(r.get("ticker"))
        if df is None or not len(df):
            continue
        bars, r["missing_day"], first = _days_after(df, r["ticker"], r.get("ts", 0), now)
        r["alert_day_touched"] = bool(first and not r.get("trigger") and (
            first[2] <= r["stop"] or first[1] >= r["target"]))
        status, result = judge_outcome(
            bars, r["entry"], r["stop"], r["target"],
            trigger=r.get("trigger"), horizon_days=int(r.get("horizon_days", 3)))
        if status != r.get("status") or result != r.get("result_pct"):
            r["status"], r["result_pct"] = status, result
            rid = r.get("id")
            if rid is not None:
                _REPOSITORY.update(user_id, rid, status, result)
    return records


# ── report card ───────────────────────────────────────────────────────────── #

def summarize(records: list[dict]) -> dict:
    """{level: {n, wins, losses, expired, open, not_triggered, invalid_fill, win_rate,
    avg_result}} plus an 'all' rollup. A win is a decided alert with a result above zero,
    whatever ended it."""
    groups: dict = {60: [], 70: [], 80: [], "all": list(records)}
    for r in records:
        if r.get("level") in (60, 70, 80):
            groups[r["level"]].append(r)
    out = {}
    for key, rows in groups.items():
        status = [r.get("status", "open") for r in rows]
        results = [float(r.get("result_pct") or 0.0) for r, s in zip(rows, status) if s in _DECIDED]
        wins = sum(x > 0 for x in results)
        out[key] = dict(
            n=len(rows), wins=wins, losses=len(results) - wins, expired=status.count("expired"),
            open=sum(s not in _FINAL for s in status), not_triggered=status.count("not_triggered"),
            invalid_fill=status.count("invalid_fill"),
            win_rate=round(wins / len(results) * 100) if results else None,
            avg_result=round(sum(results) / len(results), 2) if results else None)
    return out
