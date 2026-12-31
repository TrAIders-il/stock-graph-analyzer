"""Context-based intraday setups (stockanalyzer.setups) and their harness.

Synthetic 5-min sessions pin each setup's geometry, show it stays out when a
rule fails, and prove the harness never shows a setup a bar from the future.
"""
from __future__ import annotations

import dataclasses

import numpy as np
import pandas as pd
import pytest

from stockanalyzer.setups import SETUPS, double_bottom, harness, silver_bullet
from stockanalyzer.setups.base import (STOP_BUFFER, SetupContext, SetupDecision,
                                       daily_bias_up, fire)

ET = "America/New_York"
DAY, PREV = "2026-10-20", "2026-10-19"


def _flat(day, price, n=78, start="09:30", rng=0.1):
    idx = pd.date_range(f"{day} {start}", periods=n, freq="5min", tz=ET)
    return pd.DataFrame({"open": price, "high": price + rng, "low": price - rng,
                         "close": price, "volume": 1000.0}, index=idx)


def _set(df, rows: dict):
    for i, (o, h, l, c) in rows.items():
        df.iloc[i, :4] = [o, h, l, c]
    return df


def _daily(up=True, n=30, end=PREV):
    idx = pd.date_range(end=end, periods=n, freq="B")
    closes = np.linspace(80, 101, n) if up else np.linspace(120, 101, n)
    return pd.DataFrame({"open": closes, "high": closes + 1, "low": closes - 1,
                         "close": closes, "volume": 1e6}, index=idx)


def _prev_session():
    prev = _flat(PREV, 101.0)
    prev.iloc[10, 1] = 104.0                         # yesterday's high
    prev.iloc[60, 1] = 103.0                         # yesterday's 13:30+ high
    return prev


def _sb_session():
    """Sell-off to 96, displacement up leaves an FVG [97.0, 97.6] (CE 97.3) at
    10:00, the 10:10 bar retraces into the CE, then price runs to 99.4."""
    s = _flat(DAY, 99.3)
    return _set(s, {
        0: (99.0, 99.2, 98.6, 98.7), 1: (98.7, 98.8, 97.8, 97.9),
        2: (97.9, 98.0, 96.5, 96.6), 3: (96.6, 96.8, 96.0, 96.4),
        4: (96.4, 97.0, 96.3, 96.9),                 # bar 1 (high 97.0)
        5: (96.95, 98.9, 96.75, 98.8),               # bar 2: displacement up
        6: (98.8, 98.95, 97.6, 98.7),                # bar 3 (low 97.6) -> FVG
        7: (98.7, 99.0, 97.8, 98.9),                 # stays above the CE
        8: (98.9, 98.95, 97.25, 97.6),               # retrace fills the CE
        9: (97.3, 98.5, 97.1, 98.4), 10: (98.4, 99.4, 98.3, 99.3),
    })


def _db_session(void=False):
    """Base 100 ± 0.1, a sprint down to P1 97.0 at 10:55, a bounce to a 98.2
    neckline, P2 97.1 at 11:20, a neckline break at 11:30, then 99.6."""
    s = _flat(DAY, 99.5)
    s.iloc[:11, :4] = [100.0, 100.1, 99.9, 100.0]
    _set(s, {
        11: (100.0, 100.1, 99.6, 99.7), 12: (99.7, 99.75, 99.1, 99.2),
        13: (99.2, 99.25, 98.5, 98.6), 14: (98.6, 98.65, 98.0, 98.1),
        15: (98.1, 98.15, 97.5, 97.6), 16: (97.6, 97.65, 97.2, 97.3),
        17: (97.3, 97.35, 97.0, 97.2),               # P1
        18: (97.2, 97.8, 97.15, 97.7), 19: (97.7, 98.2, 97.6, 98.1),   # neckline 98.2
        20: (98.1, 98.15, 97.9, 97.95), 21: (97.95, 98.0, 97.6, 97.65),
        22: (97.65, 97.7, 96.0 if void else 97.1, 97.5),               # P2
        23: (97.5, 97.9, 97.4, 97.85),
        24: (97.9, 98.3, 97.8, 98.25),               # neckline break
        25: (98.25, 99.6, 98.2, 99.5),
    })
    s.iloc[26:, :4] = [99.5, 99.6, 99.4, 99.5]
    return s


def _hist(session, daily=None):
    pre = _flat(DAY, 99.5, n=66, start="04:00")
    pre.iloc[5, 1] = 100.5                           # pre-market high
    i5 = pd.concat([_prev_session(), pre, session]).sort_index()
    return {"i5": i5, "daily": daily if daily is not None else _daily(),
            "days": [pd.Timestamp(PREV), pd.Timestamp(DAY)]}


def _sb():
    return [(silver_bullet, silver_bullet.VARIANTS[0])]


def _db(name="xfade-dbl-bottom"):
    return [(double_bottom, next(c for c in double_bottom.VARIANTS if c.name == name))]


def _early_session():
    """``_db_session`` with a P2-confirming bar that closes at 97.4, under halfway."""
    return _set(_db_session(), {23: (97.3, 97.5, 97.2, 97.4), 24: (97.4, 98.3, 97.35, 98.25)})


# --------------------------------------------------------------------------- #
def test_registry_contract():
    names = [cfg.name for m in SETUPS.values() for cfg in m.VARIANTS]
    assert len(names) == len(set(names))             # variant names are cohort ids
    for name, mod in SETUPS.items():
        assert mod.NAME == name and mod.VARIANTS and callable(mod.signal)


def test_fire_refuses_short_targets_but_accepts_an_exact_1r():
    cfg = silver_bullet.VARIANTS[0]
    assert not fire(cfg, "x", "", 10.0, 9.5, 10.4).fired
    exact = fire(cfg, "x", "", 98.2, 96.903, 98.2 + (98.2 - 96.903))
    assert exact.fired and exact.rr == 1.0


def test_daily_bias():
    assert daily_bias_up(_daily(up=True)) is True
    assert daily_bias_up(_daily(up=False)) is False
    assert daily_bias_up(_daily(n=5)) is None


def test_silver_bullet_fills_the_ce_and_aims_at_the_nearest_liquidity():
    [t] = harness.run_day(_hist(_sb_session()), 1, _sb())
    assert t["signal_t"] == "10:10" and t["t"] == "10:15"
    assert t["entry"] == pytest.approx(97.3)
    assert t["stop"] == pytest.approx(96.75 * (1 - STOP_BUFFER), abs=1e-4)
    assert t["target"] == pytest.approx(99.2)        # session high when the gap formed
    assert t["status"] == "target" and t["gross_r"] == pytest.approx(t["rr"])


def test_silver_bullet_stands_aside_without_a_bullish_daily_bias():
    assert harness.run_day(_hist(_sb_session(), _daily(up=False)), 1, _sb()) == []


def test_silver_bullet_cancels_an_order_unfilled_by_10_30():
    s = _sb_session()
    s.iloc[8:14, :4] = [98.9, 99.0, 98.8, 98.9]      # no retrace until ...
    s.iloc[14, :4] = [98.9, 98.95, 97.2, 97.5]       # ... the 10:40 bar
    assert harness.run_day(_hist(s), 1, _sb()) == []


def test_double_bottom_buys_the_neckline_break_with_a_1r_target():
    # its 1.3% target is under the cost gate, so ask for the raw setup
    [t] = harness.run_day(_hist(_db_session()), 1, _db(), cost_gate=False)
    assert t["signal_t"] == "11:30" and t["t"] == "11:35"
    assert t["entry"] == pytest.approx(98.25)
    assert t["stop"] == pytest.approx(97.0 * (1 - STOP_BUFFER), abs=1e-4)
    assert t["rr"] == pytest.approx((99.497 - 98.25) / (98.25 - 96.903))
    assert t["status"] == "target"


def test_double_bottom_is_void_when_the_second_low_undercuts():
    assert harness.run_day(_hist(_db_session(void=True)), 1, _db()) == []


def test_future_bars_never_change_the_entry():
    """Garbage after the fire bar must not move when or where a setup fires; the
    daily row for today (unknown at the open) must not reach the bias either."""
    for session, variants in ((_sb_session(), _sb()), (_db_session(), _db()),
                              (_early_session(), _db("xfade-early-1r"))):
        [base] = harness.run_day(_hist(session), 1, variants, cost_gate=False)
        j = list(session.index.strftime("%H:%M")).index(base["t"])
        noisy = session.copy()
        rng = np.random.default_rng(0)
        noisy.iloc[j + 1:, :4] = rng.uniform(1, 500, size=(len(noisy) - j - 1, 4))
        crash_today = pd.concat([_daily(), pd.DataFrame(
            {"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0},
            index=[pd.Timestamp(DAY)])])
        [other] = harness.run_day(_hist(noisy, crash_today), 1, variants, cost_gate=False)
        for key in ("t", "entry", "stop", "target"):
            assert other[key] == base[key]


def test_a_resting_order_stopped_on_its_fill_bar_is_a_full_loss():
    s = _flat(DAY, 100.0)
    s.iloc[5, 2] = 98.0                              # the fill bar's low pierces the stop
    dec = SetupDecision(True, "", "x", "x", entry=99.5, stop=99.0, target=100.5,
                        rr=2.0, filled_intrabar=True)
    out = harness.judge(dec, s, 5, spread=0.0)
    assert out["status"] == "stop" and out["gross_r"] == -1.0


def test_the_cost_gate_passes_over_a_target_the_fee_eats():
    """The double bottom's 1.3% target pays $13 on $1,000, $8 after the $5 fee."""
    assert harness.run_day(_hist(_db_session()), 1, _db()) == []


def test_random_entry_null_is_seeded_and_keeps_the_geometry():
    hist = _hist(_db_session())
    trades = pd.DataFrame(harness.run_day(hist, 1, _db(), ticker="X", cost_gate=False))
    a = harness.random_entry_null({"X": hist}, trades, reps=5)
    b = harness.random_entry_null({"X": hist}, trades, reps=5)
    assert len(a) == 5 and (a == b).all()
    assert ((a >= -1.0 - 1) & (a <= trades["rr"].iloc[0])).all()   # within −1R−cost .. +1R


def test_signal_is_a_pure_function_of_the_context():
    s = _db_session()
    ctx = SetupContext(s.iloc[:25], None, None, None, None)
    a = double_bottom.signal(ctx, double_bottom.VARIANTS[0])
    b = double_bottom.signal(ctx, double_bottom.VARIANTS[0])
    assert a == b and a.fired and a.filled_intrabar


def test_judge_reports_the_exit_bar_clock():
    s = _flat(DAY, 100.0)
    dec = SetupDecision(True, "", "x", "x", entry=100.0, stop=99.0, target=101.0, rr=1.0)
    s.iloc[8, 1] = 101.5                             # bar 8's high takes the target
    out = harness.judge(dec, s, 5, spread=0.0)
    assert out["status"] == "target" and out["exit_t"] == s.index[8].strftime("%H:%M")
    flat = harness.judge(dec, _flat(DAY, 100.0), 5, spread=0.0)
    assert flat["status"] == "eod" and flat["exit_t"] == s.index[-1].strftime("%H:%M")
    s.iloc[5, 2] = 98.0
    stopped = harness.judge(SetupDecision(True, "", "x", "x", entry=99.5, stop=99.0,
                                          target=100.5, rr=2.0, filled_intrabar=True), s, 5)
    assert stopped["exit_t"] == s.index[5].strftime("%H:%M")


# --- 2026-11-10 variants: xfade-chop, sb-mkt ---------------------------- #
from stockanalyzer.setups.base import market_agrees  # noqa: E402


def test_xfade_chop_needs_a_quiet_adx():
    chop = next(c for c in double_bottom.VARIANTS if c.name == "xfade-chop")
    s = _db_session()
    plain = double_bottom.signal(SetupContext(s.iloc[:25], _prev_session(), None, None, None),
                                 double_bottom.VARIANTS[0])
    filtered = double_bottom.signal(SetupContext(s.iloc[:25], _prev_session(), None, None,
                                                 None), chop)
    a = double_bottom.prior_bar_adx(SetupContext(s.iloc[:25], _prev_session(), None, None, None))
    assert plain.fired
    assert filtered.fired == (a is not None and a < 20)
    no_prev = double_bottom.signal(SetupContext(s.iloc[:25], None, None, None, None), chop)
    assert not no_prev.fired                       # too few bars for ADX → stand aside


def test_market_agrees_respects_the_inverse_sign():
    s = _flat(DAY, 100.0)
    up = _flat(DAY, 400.0)
    up.iloc[5:, 3] = 402.0
    assert market_agrees(SetupContext(s.iloc[:10], None, None, None, None, market=up)) is True
    assert market_agrees(SetupContext(s.iloc[:10], None, None, None, None, market=up,
                                      market_sign=-1)) is False
    assert market_agrees(SetupContext(s.iloc[:10], None, None, None, None)) is None


def test_sb_mkt_is_sb_am_bias_plus_the_market():
    mk = next(c for c in silver_bullet.VARIANTS if c.name == "sb-mkt")
    s = _sb_session()
    qqq = _flat(DAY, 400.0)
    qqq.iloc[6:, 3] = 402.0
    hist = _hist(s)
    base = harness.run_day(hist, 1, [(silver_bullet, silver_bullet.VARIANTS[0])])
    assert harness.run_day(hist, 1, [(silver_bullet, mk)]) == []          # no QQQ: no trade
    hist["market_i5"] = qqq
    [t] = harness.run_day(hist, 1, [(silver_bullet, mk)])
    assert (t["t"], t["entry"]) == (base[0]["t"], base[0]["entry"])
    hist["market_sign"] = -1
    assert harness.run_day(hist, 1, [(silver_bullet, mk)]) == []


# --- 2026-12-27 variant: xfade-early-1r ----------------------------------- #
def test_early_double_bottom_buys_the_bar_that_confirms_the_second_low():
    [t] = harness.run_day(_hist(_early_session()), 1, _db("xfade-early-1r"), cost_gate=False)
    stop = 97.0 * (1 - STOP_BUFFER)
    assert t["signal_t"] == "11:25" and t["t"] == "11:30" and t["entry"] == pytest.approx(97.4)     # P2 is 11:20
    assert t["stop"] == pytest.approx(stop, abs=1e-4)
    assert t["target"] == pytest.approx(97.4 + (97.4 - stop), abs=1e-4)
    assert t["status"] == "target"


def test_early_double_bottom_stands_aside():
    """A void pattern, or a confirming close already at the neckline."""
    early = _db("xfade-early-1r")
    assert harness.run_day(_hist(_db_session(void=True)), 1, early, cost_gate=False) == []
    gone = _set(_db_session(), {23: (97.5, 98.4, 97.4, 98.3)})
    assert harness.run_day(_hist(gone), 1, early, cost_gate=False) == []


def test_double_bottom_variants_keep_their_rules():
    """Frozen once traded: change a rule by adding a variant, never by editing one."""
    base = dict(window_start="09:50", window_end="14:30", drop_bars=6, base_bars=24,
                extension_mult=3.0, tolerance=0.25, max_p2_bars=18, max_entry_bars=12,
                target_r=1.0, max_adx=None, early=False)
    pinned = {"xfade-dbl-bottom": {}, "xfade-chop": {"max_adx": 20.0},
              "xfade-early-1r": {"early": True}}
    got = {c.name: dataclasses.asdict(c) for c in double_bottom.VARIANTS}
    for name, own in pinned.items():
        assert got[name] == {"name": name, **base, **own}
