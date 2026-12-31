"""Wall-clock market-session helpers (ET phases, ORB window, Friday flatten)."""
from __future__ import annotations

from datetime import datetime

from stockanalyzer import session

# 2026-06-26 is a trading Friday; 06-27 Sat, 06-28 Sun (naive datetimes == Eastern).
_FRI = lambda h, m: datetime(2026, 6, 26, h, m)      # noqa: E731


def test_market_phase_boundaries():
    assert session.market_phase(_FRI(9, 29)) == "premarket"
    assert session.market_phase(_FRI(9, 30)) == "opening_range"
    assert session.market_phase(_FRI(9, 44)) == "opening_range"
    assert session.market_phase(_FRI(9, 45)) == "regular"
    assert session.market_phase(_FRI(15, 59)) == "regular"
    assert session.market_phase(_FRI(16, 0)) == "closed"
    assert session.market_phase(_FRI(3, 0)) == "closed"


def test_weekend_is_closed():
    assert session.market_phase(datetime(2026, 6, 27, 10, 0)) == "closed"   # Sat
    assert session.market_phase(datetime(2026, 6, 28, 10, 0)) == "closed"   # Sun


def test_exchange_holiday_is_closed():
    """Juneteenth 2026 is a Friday: a weekday, but no session."""
    assert session.market_phase(datetime(2026, 6, 19, 10, 0)) == "closed"
    assert not session.is_orb_window(datetime(2026, 6, 19, 10, 0))


def test_orb_window():
    assert not session.is_orb_window(_FRI(9, 44))
    assert session.is_orb_window(_FRI(9, 45))
    assert session.is_orb_window(_FRI(11, 30))
    assert not session.is_orb_window(_FRI(11, 31))
    assert not session.is_orb_window(datetime(2026, 6, 27, 10, 0))          # weekend


def test_is_friday_flat():
    assert not session.is_friday_flat(_FRI(15, 44))
    assert session.is_friday_flat(_FRI(15, 45))
    assert session.is_friday_flat(_FRI(15, 59))
    assert not session.is_friday_flat(_FRI(16, 0))                          # closed
    assert not session.is_friday_flat(datetime(2026, 6, 25, 15, 50))        # Thursday
