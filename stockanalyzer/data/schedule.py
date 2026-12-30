"""Exchange sessions, keyed by the local exchange date."""
from functools import lru_cache

import pandas as pd


@lru_cache
def calendar(market="us"):
    import exchange_calendars as xc
    return xc.get_calendar("XTAE" if market == "ta" else "XNYS")


def session_end(stamp, sessions=1):
    cal = calendar()
    day = pd.Timestamp(stamp, unit="s", tz="UTC").tz_convert("America/New_York")
    first = cal.date_to_session(day.date(), direction="next")
    return cal.session_close(cal.session_offset(first, sessions - 1)).timestamp()


def _bank_holiday(day):
    """Days the exchange trades but banks, and so settlement, are closed."""
    return ((day.month == 10 and day.weekday() == 0 and 8 <= day.day <= 14)       # Columbus Day
            or (day.month, day.day) == (11, 11)                                    # Veterans Day
            or (day.month == 11 and day.day == 12 and day.weekday() == 0))


@lru_cache(maxsize=4096)
def _settlement_day(day):
    cal = calendar()
    nxt = cal.date_to_session(day + pd.Timedelta(days=1), direction="next")
    while _bank_holiday(nxt):
        nxt = cal.next_session(nxt)
    return nxt.tz_localize("America/New_York").timestamp()


def settles(stamp):
    """When a US stock sale made at ``stamp`` turns into settled cash (T+1): the start, in New
    York, of the next exchange session that is also a bank day."""
    day = pd.Timestamp(stamp, unit="s", tz="UTC").tz_convert("America/New_York")
    return _settlement_day(day.tz_localize(None).normalize())


def inspect_window(hist, start=None, end=None):
    """(expected exchange sessions, what is wrong with the bars of each). A problem is
    ``{"frame", "day", "kind", "bars"}``. ``frame`` is the traded instrument or one of its
    reference inputs (market, underlying); ``kind`` keeps apart a bar that never came
    (``missing bars``), one nobody traded (``zero liquidity``) and one that can't be true
    (``invalid prints``)."""
    days = pd.DatetimeIndex(hist["days"])
    if len(days) < 2 or not days.is_unique or not days.is_monotonic_increasing:
        raise ValueError("missing or disordered history")
    lo = pd.Timestamp(start) if start else days[1]
    hi = pd.Timestamp(end) if end else days[-1]
    cal = calendar()
    expected = cal.sessions_in_range(lo, hi)
    if not len(expected) or not expected.isin(days[1:]).all():
        raise ValueError(f"missing replay sessions {expected.difference(days[1:]).tolist()}")
    frames = {"instrument": hist["i5"], "market": hist["market_i5"]}
    if hist.get("ref"):
        frames["underlying"] = hist["ref"]["i5"]
    problems = []
    for name, frame in frames.items():
        if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
            raise ValueError(f"invalid {name} timestamps")
        for day in expected:
            slots = pd.date_range(cal.session_open(day), cal.session_close(day),
                                  inclusive="left", freq="5min")
            bars = frame.reindex(slots)
            prices = bars[["open", "high", "low", "close"]]
            missing = prices.isna().all(axis=1) & bars.volume.isna()
            idle = bars.volume == 0
            sound = (((prices > 0) & (prices < float("inf"))).all(axis=1)
                     & (prices.high >= prices.max(axis=1)) & (prices.low <= prices.min(axis=1))
                     & bars.volume.between(0, float("inf"), inclusive="left"))
            # An index has no volume of its own: only what is traded needs a counterparty.
            kinds = [("missing bars", missing), ("invalid prints", ~missing & ~sound)]
            kinds += [("zero liquidity", idle)] if name == "instrument" else []
            problems += [{"frame": name, "day": str(day.date()), "kind": kind, "bars": int(bad.sum())}
                         for kind, bad in kinds if bad.any()]
    return expected, problems


def validate_window(hist, start=None, end=None):
    """The expected exchange sessions. Raises when any input bar of theirs can't be used."""
    expected, problems = inspect_window(hist, start, end)
    if problems:
        raise ValueError("unusable inputs: " + "; ".join(
            f"{p['frame']} {p['kind']} on {p['day']} ({p['bars']})" for p in problems))
    return expected
