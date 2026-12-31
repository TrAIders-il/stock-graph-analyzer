"""NYSE early-close days (13:00 ET): the calendar, the wall clock, the bar filter and
the live day-trade flatten. On 2026-11-27 (Black Friday) the 5-minute feed kept
printing extended-hours bars until 16:00, and every 16:00-based filter read them as
regular-session bars."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import session
from stockanalyzer.analysis import asof
from stockanalyzer.data import market_session as ms
from stockanalyzer.db.repositories import trades

ET = "America/New_York"
HALF = date(2026, 11, 27)        # Friday after Thanksgiving
FULL = date(2026, 11, 20)        # an ordinary Friday


@pytest.mark.parametrize("day", ["2024-07-03", "2024-11-29", "2024-12-24",
                                 "2025-07-03", "2025-11-28", "2025-12-24",
                                 "2026-11-27", "2026-12-24", "2027-11-26"])
def test_published_early_closes(day):
    assert ms.is_early_close(day)


@pytest.mark.parametrize("day", ["2026-11-26",     # Thanksgiving itself (closed, not early)
                                 "2026-11-20", "2026-11-30",
                                 "2026-07-03",     # Friday: Independence Day observed, closed
                                 "2027-12-24",     # Friday: Christmas observed, closed
                                 "2026-12-31"])
def test_not_early_closes(day):
    assert not ms.is_early_close(day)


def test_every_year_has_one_day_after_thanksgiving():
    for year in range(2024, 2040):
        days = [d for d in pd.date_range(f"{year}-11-01", f"{year}-11-30")
                if ms.is_early_close(d)]
        assert len(days) == 1 and days[0].weekday() == 4
        assert (days[0] - pd.Timedelta(days=1)).day in range(22, 29)   # 4th Thursday


def test_regular_end_slots_and_last_bar():
    assert ms.regular_end(HALF).hour == 13 and ms.regular_end(FULL).hour == 16
    assert ms.regular_slots(HALF) == 42 and ms.regular_slots(FULL) == 78
    assert ms.last_bar_clock(HALF) == "12:55" and ms.last_bar_clock(FULL) == "15:55"


def test_classify_half_day():
    at = lambda d, h, m: pd.Timestamp(datetime(d.year, d.month, d.day, h, m), tz=ET)  # noqa: E731
    assert ms.classify(at(HALF, 12, 55)) is ms.Session.REGULAR
    assert ms.classify(at(HALF, 13, 0)) is ms.Session.POST
    assert ms.classify(at(HALF, 16, 30)) is ms.Session.POST
    assert ms.classify(at(HALF, 17, 0)) is ms.Session.CLOSED
    assert ms.classify(at(FULL, 13, 0)) is ms.Session.REGULAR
    assert ms.classify(at(FULL, 16, 30)) is ms.Session.POST


def _bars(*days) -> pd.DataFrame:
    """04:00-19:55 5-min bars for each day, ET-indexed."""
    idx = pd.DatetimeIndex([])
    for d in days:
        idx = idx.append(pd.date_range(f"{d} 04:00", f"{d} 19:55", freq="5min", tz=ET))
    n = len(idx)
    return pd.DataFrame({"open": np.ones(n), "high": np.ones(n), "low": np.ones(n),
                         "close": np.ones(n), "volume": np.ones(n)}, index=idx)


def test_regular_bars_cut_each_day_at_its_own_close():
    df = _bars(FULL, HALF)
    reg = ms.regular_bars(df)
    by_day = reg.groupby(reg.index.date)
    assert by_day.size().to_dict() == {FULL: 78, HALF: 42}
    assert by_day.apply(lambda x: x.index[-1].strftime("%H:%M")).to_dict() == {
        FULL: "15:55", HALF: "12:55"}
    # an ordinary day is exactly the old 09:30-16:00 filter
    old = df.between_time("09:30", "16:00", inclusive="left")
    assert reg[reg.index.date == FULL].index.equals(old[old.index.date == FULL].index)


def test_regular_bars_naive_index_is_eastern():
    df = _bars(HALF)
    naive = df.copy()
    naive.index = naive.index.tz_localize(None)
    assert len(ms.regular_bars(naive)) == 42


def test_asof_session_upto_stops_at_the_early_close():
    df = _bars(HALF)
    day = pd.Timestamp(HALF)
    sess = asof.session_upto(df, day, pd.Timestamp(f"{HALF} 15:00", tz=ET))
    assert len(sess) == 42 and sess.index[-1].strftime("%H:%M") == "12:55"
    assert asof.trading_days(df) == [day]


def test_market_phase_on_a_half_day():
    assert session.market_phase(datetime(2026, 11, 27, 12, 59)) == "regular"
    assert session.market_phase(datetime(2026, 11, 27, 13, 0)) == "closed"
    assert session.market_phase(datetime(2026, 11, 27, 15, 50)) == "closed"
    assert session.market_phase(datetime(2026, 11, 20, 13, 0)) == "regular"


def test_friday_flat_moves_with_the_early_close():
    assert not session.is_friday_flat(datetime(2026, 11, 27, 12, 44))
    assert session.is_friday_flat(datetime(2026, 11, 27, 12, 45))
    assert session.is_friday_flat(datetime(2026, 11, 27, 12, 59))
    assert not session.is_friday_flat(datetime(2026, 11, 27, 13, 0))
    assert not session.is_friday_flat(datetime(2026, 11, 27, 15, 50))
    assert session.is_friday_flat(datetime(2026, 11, 20, 15, 50))
    tz = pd.Timestamp("2026-11-27 17:50", tz="UTC")          # 12:50 ET, tz-aware input
    assert session.is_friday_flat(tz)


def _epoch(d: date, h: int, m: int) -> float:
    return pd.Timestamp(datetime(d.year, d.month, d.day, h, m), tz=ET).timestamp()


def test_live_day_trade_flattens_before_the_early_close():
    row = NS(trader="bot-gap-mgd", horizon_days=1, hold_weekend=False)
    filled = _epoch(HALF, 10, 15)
    assert not trades._day_trade_due(row, filled, _epoch(HALF, 12, 54))
    assert trades._day_trade_due(row, filled, _epoch(HALF, 12, 55))
    # an ordinary day uses 15:55
    filled = _epoch(FULL, 10, 15)
    assert not trades._day_trade_due(row, filled, _epoch(FULL, 12, 58))
    assert trades._day_trade_due(row, filled, _epoch(FULL, 15, 55))


def test_live_setup_context_ignores_after_hours_bars_on_a_half_day():
    from stockanalyzer import setup_bots
    df = _bars(FULL, HALF)
    now = pd.Timestamp(f"{HALF} 14:30", tz=ET)
    ctx = setup_bots.live_context(df, None, 1.0, now)
    assert ctx is None  # stale after close
    fresh = setup_bots.live_context(df, None, 1.0, pd.Timestamp(f"{HALF} 13:00", tz=ET))
    assert fresh.session.index[-1].strftime("%H:%M") == "12:55"
    assert len(fresh.session) == 42


def test_harness_keeps_a_complete_half_day_and_skips_a_thin_one():
    from stockanalyzer.setups import harness
    reg = ms.regular_bars(_bars(HALF))
    assert harness.enough_bars(reg, pd.Timestamp(HALF))                 # 42/42
    assert not harness.enough_bars(reg.iloc[:30], pd.Timestamp(HALF))   # 30/42 < 60/78
    full = ms.regular_bars(_bars(FULL))
    assert harness.enough_bars(full.iloc[:60], pd.Timestamp(FULL))
    assert not harness.enough_bars(full.iloc[:59], pd.Timestamp(FULL))
