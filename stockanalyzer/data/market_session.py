"""Classify intraday timestamps into US market sessions.

Windows (Eastern Time):
  pre-market   04:00–09:30
  regular      09:30–16:00   (09:30–13:00 on an NYSE early-close day)
  after-hours  16:00–20:00   (13:00–17:00 on an early-close day)
  closed       otherwise

Early-close days (``is_early_close``) matter because the 5-minute feed keeps
printing extended-hours bars after a 13:00 close; read by the wall clock alone,
those bars looked like regular-session bars (2026-11-27, Black Friday).

US hours are assumed; non-US tickers are approximate. A tz-naive timestamp is
treated as already-Eastern; a tz-aware one is converted to America/New_York.
"""
from __future__ import annotations

from datetime import time
from enum import Enum

import numpy as np
import pandas as pd

_ET = "America/New_York"
_PRE_START = time(4, 0)
_REG_START = time(9, 30)
_REG_END = time(16, 0)
_POST_END = time(20, 0)
_EARLY_REG_END = time(13, 0)
_EARLY_POST_END = time(17, 0)


class Session(str, Enum):
    PRE = "pre-market"
    REGULAR = "regular"
    POST = "after-hours"
    CLOSED = "closed"

    @property
    def is_extended(self) -> bool:
        return self in (Session.PRE, Session.POST)


def _to_et(ts: pd.Timestamp) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is None:
        return ts                       # assume already Eastern
    try:
        return ts.tz_convert(_ET)
    except Exception:
        return ts.tz_localize(None)


def is_early_close(day) -> bool:
    """True on an NYSE 13:00 early-close day.

    The rules (NYSE holiday calendar): the day after Thanksgiving (the Friday after
    the fourth Thursday of November), and Christmas Eve and July 3 when they fall
    Monday–Thursday (on a Friday the holiday itself is observed that day and the
    market is closed). ``day`` is a date or timestamp (a tz-aware one is read in
    Eastern time). Full-day holidays are not modelled here.
    """
    d = _to_et(pd.Timestamp(day))
    if d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29:
        return True
    if (d.month, d.day) in ((12, 24), (7, 3)) and d.weekday() < 4:
        return True
    return False


def regular_end(day) -> time:
    """When the regular session of ``day`` closes: 16:00, or 13:00 on an early close."""
    return _EARLY_REG_END if is_early_close(day) else _REG_END


def regular_slots(day, bar_minutes: int = 5) -> int:
    """Regular-session bars of ``bar_minutes`` scheduled on ``day`` (78 or 42 at 5 min)."""
    end = regular_end(day)
    minutes = (end.hour * 60 + end.minute) - (_REG_START.hour * 60 + _REG_START.minute)
    return minutes // bar_minutes


def last_bar_clock(day, bar_minutes: int = 5) -> str:
    """HH:MM label of the last regular bar of ``day`` ("15:55", or "12:55" on a half day)."""
    end = regular_end(day)
    t = pd.Timestamp(2000, 1, 1, end.hour, end.minute) - pd.Timedelta(minutes=bar_minutes)
    return t.strftime("%H:%M")


def classify(ts) -> Session:
    ts = _to_et(ts)
    t = ts.time()
    early = is_early_close(ts)
    reg_end = _EARLY_REG_END if early else _REG_END
    post_end = _EARLY_POST_END if early else _POST_END
    if _PRE_START <= t < _REG_START:
        return Session.PRE
    if _REG_START <= t < reg_end:
        return Session.REGULAR
    if reg_end <= t < post_end:
        return Session.POST
    return Session.CLOSED


def regular_mask(index) -> np.ndarray:
    """Boolean mask of the regular-session timestamps in ``index``, each day closing
    at its own ``regular_end``. The calendar-aware replacement for
    ``between_time("09:30", "16:00", inclusive="left")``."""
    idx = pd.DatetimeIndex(index)
    if not len(idx):
        return np.zeros(0, dtype=bool)
    wall = idx.tz_convert(_ET).tz_localize(None) if idx.tz is not None else idx
    days = wall.normalize()
    tod = wall - days
    ends = {d: pd.Timedelta(hours=regular_end(d).hour, minutes=regular_end(d).minute)
            for d in days.unique()}
    end = pd.TimedeltaIndex([ends[d] for d in days])
    start = pd.Timedelta(hours=_REG_START.hour, minutes=_REG_START.minute)
    return np.asarray((tod >= start) & (tod < end))


def regular_bars(df: pd.DataFrame) -> pd.DataFrame:
    """The regular-session rows of ``df`` (see ``regular_mask``)."""
    if df is None or not isinstance(df.index, pd.DatetimeIndex) or not len(df):
        return df
    return df[regular_mask(df.index)]


def premarket_bars(df: pd.DataFrame) -> pd.DataFrame:
    """The rows of ``df`` printed before 09:30 Eastern."""
    if df is None or not isinstance(df.index, pd.DatetimeIndex) or not len(df):
        return df
    wall = df.index.tz_convert(_ET) if df.index.tz is not None else df.index
    return df[np.asarray(wall.time < _REG_START)]


def sessions_for_index(index: pd.DatetimeIndex) -> list[Session]:
    return [classify(ts) for ts in index]


def is_intraday(df: pd.DataFrame) -> bool:
    """True if the frame has more than one distinct time-of-day (i.e. intraday bars)."""
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) < 2:
        return False
    times = {pd.Timestamp(ts).strftime("%H:%M") for ts in df.index[:50]}
    return len(times) > 1


def last_regular_close(df: pd.DataFrame) -> float | None:
    """Close of the most recent REGULAR-session bar, used as the gap reference."""
    for ts in reversed(df.index):
        if classify(ts) == Session.REGULAR:
            return float(df.loc[ts, "close"])
    return None


def regular_open(df: pd.DataFrame) -> float | None:
    """Open of the first REGULAR-session bar (09:30 ET) of the latest ET date in
    ``df`` — the gap reference. With ``prepost=True`` data the latest day starts
    at 04:00, so ``df["open"].iloc[0]`` is the *pre-market* open, which mis-states
    the gap. ``None`` until the 09:30 bar exists (or for daily bars)."""
    if not isinstance(df.index, pd.DatetimeIndex) or df.empty:
        return None
    last_day = _to_et(df.index[-1]).date()
    for ts in df.index:
        et = _to_et(ts)
        if et.date() == last_day and classify(et) == Session.REGULAR:
            return float(df.loc[ts, "open"])
    return None


def session_closes(df: pd.DataFrame, n: int = 2) -> list[tuple]:
    """The last ``n`` distinct trading days' REGULAR-session closes in ``df``,
    most recent first, as ``(date, close)`` pairs.

    Exists to recover an accurate day-over-day change when a daily-bar feed is
    missing its most recent row — a real provider quirk where the daily candle
    for a session that already closed hasn't backfilled yet. The intraday frame
    (fetched at finer resolution) already has that session's bars, so callers
    can cross-check the daily series against this and prefer it when the daily
    frame turns out to be a session behind.
    """
    if not isinstance(df.index, pd.DatetimeIndex) or df.empty:
        return []
    out: list[tuple] = []
    seen: set = set()
    for ts in reversed(df.index):
        if classify(ts) != Session.REGULAR:
            continue
        day = _to_et(ts).date()
        if day in seen:
            continue
        seen.add(day)
        out.append((day, float(df.loc[ts, "close"])))
        if len(out) >= n:
            break
    return out
