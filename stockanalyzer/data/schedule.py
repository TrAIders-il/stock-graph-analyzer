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


def validate_window(hist, start=None, end=None):
    """Validate expected exchange sessions separately from the A/B result sets."""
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
    for name, frame in frames.items():
        if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
            raise ValueError(f"invalid {name} timestamps")
        for day in expected:
            slots = pd.date_range(cal.session_open(day), cal.session_close(day),
                                  inclusive="left", freq="5min")
            observed = frame.reindex(slots)
            prices = observed[["open", "high", "low", "close"]]
            if name == "instrument" and (observed.volume == 0).any():
                raise ValueError(f"no executable liquidity on {day.date()}")
            if (not ((prices > 0) & (prices < float("inf"))).all().all()
                    or not ((prices.high >= prices.max(axis=1)) &
                            (prices.low <= prices.min(axis=1))).all()
                    or not observed.volume.between(0, float("inf"), inclusive="left").all()):
                raise ValueError(f"{name} missing or invalid prints on {day.date()}")
    return expected
