"""Gap-fill reclaim (``stockanalyzer.setups.gap_fill``, 2026-11-29). Hand-built
sessions pin the geometry, show the setup stays out when a key rule fails, and
prove later bars never move the entry."""
from __future__ import annotations

import numpy as np
import pytest

from stockanalyzer.setups import SETUPS, gap_fill, harness
from stockanalyzer.setups.base import STOP_BUFFER
from tests.test_setups import DAY, _daily, _flat, _hist, _set

# _daily() ends the day before DAY at 101.0, so the previous close is 101.0.


def _gfr_session(low3=101.1, dip=True):
    """Gap +2.5% to 103.5, fill to 101.1 by 09:45, VWAP reclaim at 09:55, run to 105."""
    s = _flat(DAY, 105.0)
    rows = {
        0: (103.5, 103.6, 102.8, 102.9), 1: (102.9, 103.0, 101.9, 102.0),
        2: (102.0, 102.1, 101.2, 101.3), 3: (101.3, 101.4, low3, 101.2),
        4: (101.2, 101.6, 101.15, 101.5),
        5: (101.5, 102.4, 101.4, 102.3),                     # closes over VWAP and bar 4's high
        6: (102.3, 105.2, 102.2, 105.0),
    }
    if not dip:                                              # shallow pullback only
        rows = {0: (103.5, 103.6, 103.0, 103.1), 1: (103.1, 103.2, 102.9, 103.0),
                2: (103.0, 103.1, 102.8, 102.9), 3: (102.9, 103.0, 102.8, 102.95),
                4: (102.95, 103.4, 102.9, 103.3), 5: (103.3, 103.9, 103.2, 103.8),
                6: (103.8, 105.2, 103.7, 105.0)}
    return _set(s, rows)


def _gfr():
    return [(gap_fill, gap_fill.VARIANTS[0])]


def test_gap_fill_is_registered():
    assert SETUPS["gap_fill_reclaim"] is gap_fill
    assert [c.name for c in gap_fill.VARIANTS] == ["gfr-2r"]


def test_gap_fill_reclaim_buys_the_vwap_reclaim_with_a_2r_target():
    [t] = harness.run_day(_hist(_gfr_session()), 1, _gfr())
    stop = 101.1 * (1 - STOP_BUFFER)
    assert t["signal_t"] == "09:55" and t["t"] == "10:00"       # bought at the next open
    assert t["entry"] == pytest.approx(102.3)
    assert t["stop"] == pytest.approx(stop, abs=1e-4)
    assert t["target"] == pytest.approx(102.3 + 2 * (102.3 - stop), abs=1e-4)
    assert t["rr"] == pytest.approx(2.0) and t["status"] == "target"


def test_gap_fill_reclaim_needs_a_gap():
    daily = _daily()
    daily.iloc[-1, daily.columns.get_loc("close")] = 103.0  # open only +0.5% over it
    assert harness.run_day(_hist(_gfr_session(), daily), 1, _gfr()) == []


def test_gap_fill_reclaim_needs_the_prior_close_to_hold():
    assert harness.run_day(_hist(_gfr_session(low3=99.5)), 1, _gfr()) == []


def test_gap_fill_reclaim_needs_the_gap_mostly_filled():
    assert harness.run_day(_hist(_gfr_session(dip=False)), 1, _gfr()) == []


def test_future_bars_never_change_the_entry():
    session = _gfr_session()
    [base] = harness.run_day(_hist(session), 1, _gfr())
    j = list(session.index.strftime("%H:%M")).index(base["t"])
    noisy = session.copy()
    rng = np.random.default_rng(0)
    noisy.iloc[j + 1:, :4] = rng.uniform(1, 500, size=(len(noisy) - j - 1, 4))
    [other] = harness.run_day(_hist(noisy), 1, _gfr())
    for key in ("t", "entry", "stop", "target"):
        assert other[key] == base[key]


def test_signal_ignores_a_session_without_bars():
    one = _flat(DAY, 100.0).iloc[:1]
    ctx = harness.SetupContext(one, None, None, 101.0, _daily())
    assert not gap_fill.signal(ctx, gap_fill.VARIANTS[0]).fired


def test_session_vwap_falls_back_to_the_mean_without_volume():
    h, l, c = (np.array(x, dtype=float) for x in ([2, 4], [0, 2], [1, 3]))
    assert np.allclose(gap_fill.session_vwap(h, l, c, np.zeros(2)), [1.0, 2.0])
    assert np.allclose(gap_fill.session_vwap(h, l, c, np.array([1.0, 3.0])), [1.0, 2.5])
