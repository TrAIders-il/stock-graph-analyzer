"""What the radar worker saw besides its trades: why each bot stood aside, and when it scanned.

The worker calls ``note`` and ``scan``. Both only add to memory: no database, no network,
and they never raise, so they can't change, delay or stop a decision. The report thread calls
``flush`` every few minutes, which adds the counts to one row per user, day, ticker and bot
(``bot_decisions``) and one row per day (``worker_sessions``). A crash loses the last minutes
of counts, nothing else.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from stockanalyzer.bar_archive import is_trading_day
from stockanalyzer.data.market_session import regular_end
from stockanalyzer.db.models import BotDecision, WorkerSession
from stockanalyzer.db.session import session_scope
from stockanalyzer.version import release

log = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")

NO_SIGNAL, BLOCKED, OPENED = _STAGES = ("no_signal", "blocked", "opened")
MAX_REASONS = 40                # per bot, ticker and day; the rest is counted as "other"
MAX_GAP_S = 300.0               # a longer pause between scans is time the worker was away
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")

# Why ``radar_worker._open_position`` can refuse a bot that fired.
OFF_RADAR = "the ticker left the radar"
TAKEN = "already traded it today, or the bot is switched off"
FEE = "the profit at the target is too small for the fee"
RACE = "another process opened it first"


@dataclass
class _Entry:
    stage: str
    reason: str
    first: float
    last: float
    counts: Counter = field(default_factory=Counter)


_lock = threading.Lock()
_entries: dict[tuple[str, date, str, str], _Entry] = {}
_scans: list[tuple[float, int]] = []


def _day(ts: float) -> date:
    return datetime.fromtimestamp(ts, _ET).date()


def _merge_counts(into: Counter, more: dict) -> Counter:
    for reason, n in more.items():
        into[reason if reason in into or len(into) < MAX_REASONS else "other"] += n
    return into


def note(user_id: str, ticker: str, bot: str, stage: str, reason: object,
         now: float | None = None) -> None:
    """One bot's answer for one ticker in one scan. ``reason``: words, or a callable that
    gives them. Numbers become # in the counts, so the same rule is one line."""
    try:
        words = str(reason() if callable(reason) else reason or "no reason given")
        ts = time.time() if now is None else now
        key = (user_id, _day(ts), ticker.upper(), bot)
        with _lock:
            entry = _entries.setdefault(key, _Entry(stage, words, ts, ts))
            entry.stage = max(entry.stage, stage, key=_STAGES.index)
            entry.reason, entry.last = words, ts
            _merge_counts(entry.counts, {_NUMBER.sub("#", words)[:200]: 1})
    except Exception:
        log.warning("decision not recorded", exc_info=True)


def swing_reason(plan, bot: str, extended: bool) -> str:
    """Why the swing plan is not a trade for ``bot``."""
    if not getattr(plan, "actionable", True):
        return f"the plan is not actionable ({plan.kind})"
    if extended:
        return "the price is too extended"
    if bot == "bot-GO":
        return "the plan is not a GO"
    if plan.go:
        return "a GO plan belongs to bot-GO"
    return "waits for a breakout" if plan.kind != "immediate" else "score under 70"


def scan(failures: int, now: float | None = None) -> None:
    """A finished scan of all radars."""
    try:
        with _lock:
            _scans.append((time.time() if now is None else now, int(failures)))
    except Exception:
        log.warning("scan not recorded", exc_info=True)


def _session_bounds(day: date) -> tuple[float, float]:
    opens = pd.Timestamp(f"{day} 09:30", tz=_ET)
    closes = pd.Timestamp.combine(day, regular_end(day)).tz_localize(_ET)
    return opens.timestamp(), closes.timestamp()


def _add_scans(row: WorkerSession, scans: list[tuple[float, int]]) -> None:
    """Coverage of the regular session: the time between scans at most ``MAX_GAP_S`` apart."""
    opens, closes = _session_bounds(row.day)
    for ts, failures in scans:
        since, until = max(row.last_scan, opens), min(ts, closes)
        if until > since:
            gap = until - since
            row.longest_gap_s = max(row.longest_gap_s, gap)
            row.covered_s += gap if gap <= MAX_GAP_S else 0.0
        row.last_scan = max(row.last_scan, ts)
        row.scans += 1
        row.failures += failures


def _save_scans(scans: list[tuple[float, int]]) -> None:
    by_day: dict[date, list[tuple[float, int]]] = {}
    for ts, failures in scans:
        by_day.setdefault(_day(ts), []).append((ts, failures))
    with session_scope() as s:
        for day, mine in by_day.items():
            if not is_trading_day(day):
                continue
            row = s.get(WorkerSession, day)
            if row is None:
                # a worker that starts after the open was away since the open
                start = min(mine[0][0], _session_bounds(day)[0])
                row = WorkerSession(day=day, first_scan=mine[0][0], last_scan=start, scans=0,
                                    failures=0, covered_s=0.0, longest_gap_s=0.0)
                s.add(row)
            row.release = release()
            _add_scans(row, mine)


def _save_entries(user_id: str, day: date, entries: dict[tuple[str, date, str, str], _Entry]) -> None:
    with session_scope() as s:
        known = {(r.ticker, r.bot): r for r in s.scalars(select(BotDecision).where(
            BotDecision.user_id == user_id, BotDecision.day == day))}
        for (_, _, ticker, bot), e in entries.items():
            row = known.get((ticker, bot))
            if row is None:
                s.add(BotDecision(user_id=user_id, day=day, ticker=ticker, bot=bot, stage=e.stage,
                                  reason=e.reason, counts=dict(e.counts), first_ts=e.first,
                                  last_ts=e.last))
                continue
            row.stage = max(row.stage, e.stage, key=_STAGES.index)
            row.reason, row.last_ts = e.reason, e.last
            row.counts = dict(_merge_counts(Counter(row.counts), e.counts))


def _keep(entries: dict[tuple[str, date, str, str], _Entry]) -> None:
    """Put back what could not be saved; newer notes stay the latest word."""
    with _lock:
        for key, old in entries.items():
            new = _entries.get(key)
            if new is None:
                _entries[key] = old
                continue
            new.first = old.first
            new.stage = max(old.stage, new.stage, key=_STAGES.index)
            new.counts = _merge_counts(old.counts, new.counts)


def flush() -> None:
    """Save what was collected since the last flush. Never raises."""
    global _entries, _scans
    with _lock:
        entries, _entries = _entries, {}
        scans, _scans = _scans, []
    # each user and day on its own: one that can't be saved (a deleted user) blocks no other
    for user_id, day in {key[:2] for key in entries}:
        mine = {k: e for k, e in entries.items() if k[:2] == (user_id, day)}
        try:
            _save_entries(user_id, day, mine)
        except Exception:
            again = day == _day(time.time())
            log.warning("bot decisions not saved; %s", "kept for the next try" if again
                        else "dropped, their day is over", exc_info=True)
            if again:
                _keep(mine)
    if scans:
        try:
            _save_scans(scans)
        except Exception:
            log.warning("worker scans not saved; kept for the next try", exc_info=True)
            with _lock:
                _scans = scans + _scans
