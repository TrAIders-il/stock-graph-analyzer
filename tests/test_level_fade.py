"""Level fade (stockanalyzer.setups.level_fade): the 52-week edge at a round number,
read on the underlying, faded without confirmation, then trailed; and its live path
(opening-range read, underlying reference, managed trail in the book)."""
from __future__ import annotations

from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import setup_bots, virtualbook
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups import SETUPS, harness, level_fade
from stockanalyzer.setups.base import SetupContext

ET = "America/New_York"
DAY, PREV = "2026-12-17", "2026-12-16"
S2 = level_fade.CONFIGS["lvl-52w-s2"]


def _bars(day, price, n=78, rng=0.1):
    idx = pd.date_range(f"{day} 09:30", periods=n, freq="5min", tz=ET)
    return pd.DataFrame({"open": price, "high": price + rng, "low": price - rng,
                         "close": price, "volume": 1000.0}, index=idx)


def _daily(high: float, low: float, n=60, end=PREV):
    idx = pd.date_range(end=end, periods=n, freq="B")
    mid = (high + low) / 2
    df = pd.DataFrame({"open": mid, "high": mid + 1, "low": mid - 1, "close": mid,
                       "volume": 1e6}, index=idx)
    df.iloc[10, df.columns.get_loc("high")] = high
    df.iloc[20, df.columns.get_loc("low")] = low
    return df


def _ctx(session, daily, k=None, **ref):
    s = session if k is None else session.iloc[:k + 1]
    if "ref_session" in ref and k is not None:
        ref = {**ref, "ref_session": ref["ref_session"].iloc[:k + 1]}
    return SetupContext(s, None, None, None, daily, **ref)


def _first(session, daily, cfg=S2, **ref):
    for k in range(len(session)):
        d = level_fade.signal(_ctx(session, daily, k, **ref), cfg)
        if d.fired:
            return k, d
    return None


# --------------------------------------------------------------------------- #
def test_registered_with_its_live_flags():
    assert SETUPS["level_fade"] is level_fade
    assert level_fade.OPENING_RANGE_OK and level_fade.MANAGED
    assert [c.name for c in level_fade.VARIANTS] == ["lvl-52w-s2"]


@pytest.mark.parametrize("px,step", [(134.0, 5.0), (12.0, 5.0), (7.3, 1.0), (3.2, 0.5)])
def test_round_steps(px, step):
    assert level_fade.round_step(px) == step


def test_zone_needs_a_round_number_within_1_5pct():
    assert level_fade.zone(134.57, 0.015) == (134.57, 135.0, 135.0)
    assert level_fade.zone(131.84, 0.015) == (130.0, 131.84, 130.0)
    assert level_fade.zone(117.4, 0.015) is None              # 115 is 2.0% away


def test_stock_buys_the_bounce_at_its_52w_low_without_confirmation():
    daily = _daily(high=160.0, low=120.3)                    # zone 120.00–120.30
    s = _bars(DAY, 123.0)
    s.iloc[10, :4] = [121.0, 121.1, 120.5, 120.8]            # trades through 120.54
    k, d = _first(s, daily)
    assert k == 10 and d.filled_intrabar
    assert d.entry == pytest.approx(120.3 * 1.002, abs=1e-4)
    assert d.stop == pytest.approx(120.0 * 0.98, abs=1e-4)
    assert d.rr == pytest.approx(S2.target_r)


def test_an_open_through_the_zone_is_no_trade():
    daily = _daily(high=160.0, low=120.3)
    s = _bars(DAY, 119.5)                                    # opens under 120.00
    assert _first(s, daily) is None


def test_no_round_number_near_the_low_is_no_trade():
    daily = _daily(high=160.0, low=117.4)
    s = _bars(DAY, 119.0)
    s.iloc[5, :4] = [118.0, 118.0, 117.5, 117.8]
    assert _first(s, daily) is None


def test_inverse_etf_fades_the_underlying_high_at_the_open():
    """ANT 2026-12-17: prior high 134.57 by $135, open 134.45 inside the band. The
    inverse 2x ETF opens at 9.00, so the entry maps to 9.00 and the stop (137.70 on
    ANT) to 9 * (1 - 2 * (137.70 / 134.45 - 1))."""
    daily = _daily(high=134.57, low=80.0)
    ref = _bars(DAY, 133.0)
    ref.iloc[0, :4] = [134.45, 135.15, 132.61, 133.19]
    etf = _bars(DAY, 9.2, rng=0.01)
    etf.iloc[0, :4] = [9.00, 9.30, 8.97, 9.18]
    k, d = _first(etf, None, ref_session=ref, ref_daily=daily, ref_leverage=-2.0)
    assert k == 0
    assert d.entry == pytest.approx(9.18, abs=1e-4)
    assert d.stop == pytest.approx(9.18 * (1 - 2 * (135.0 * 1.02 / 133.19 - 1)), abs=1e-4)
    assert "52-week high 134.57" in d.reason


def test_a_long_etf_reads_the_underlying_low_not_its_own():
    daily = _daily(high=160.0, low=120.3)
    ref = _bars(DAY, 123.0)
    ref.iloc[10, :4] = [121.0, 121.1, 120.5, 120.8]
    own_daily = _daily(high=30.0, low=5.0)                   # its own levels: ignored
    etf = _bars(DAY, 10.0, rng=0.05)
    k, d = _first(etf, own_daily, ref_session=ref, ref_daily=daily, ref_leverage=2.0)
    assert k == 10 and d.stop < d.entry


def test_underlying_bars_that_dont_line_up_stand_aside():
    daily = _daily(high=134.57, low=80.0)
    ref = _bars(DAY, 134.45).iloc[1:]                        # misses 09:30
    etf = _bars(DAY, 9.0)
    d = level_fade.signal(_ctx(etf, None, 3, ref_session=ref, ref_daily=daily,
                               ref_leverage=-2.0), S2)
    assert not d.fired and "line up" in d.reason


def test_only_the_first_fill_of_the_day_fires():
    daily = _daily(high=160.0, low=120.3)
    s = _bars(DAY, 123.0)
    s.iloc[10, :4] = [121.0, 121.1, 120.5, 120.8]
    s.iloc[30, :4] = [121.0, 121.1, 120.5, 120.8]            # a second touch
    assert not level_fade.signal(_ctx(s, daily, 30), S2).fired


def test_future_bars_never_change_the_entry():
    daily = _daily(high=160.0, low=120.3)
    s = _bars(DAY, 123.0)
    s.iloc[10, :4] = [121.0, 121.1, 120.5, 120.8]
    k, base = _first(s, daily)
    noisy = s.copy()
    noisy.iloc[k + 1:, :4] = np.random.default_rng(0).uniform(50, 500, (len(s) - k - 1, 4))
    k2, other = _first(noisy, daily)
    assert (k2, other.entry, other.stop) == (k, base.entry, base.stop)


# ── the trail ──────────────────────────────────────────────────────────────── #
def test_trail_holds_the_hard_stop_until_plus_1r():
    s = _bars(DAY, 100.5, n=6)
    assert level_fade.trail_stop(100.0, 98.0, 98.0, s, s, S2) is None


def test_trail_moves_to_breakeven_at_plus_1r_then_under_a_broken_swing_high():
    s = _bars(DAY, 101.0, n=12)
    s.iloc[1, :4] = [101.0, 102.1, 100.9, 102.0]             # +1R touched (risk 2)
    new, why = level_fade.trail_stop(100.0, 98.0, 98.0, s.iloc[:2], s.iloc[:2], S2)
    assert new == 100.0 and "breakeven" in why
    s.iloc[4, :4] = [102.0, 103.0, 101.9, 102.5]             # swing high 103.00
    s.iloc[7, :4] = [102.8, 103.6, 102.7, 103.5]             # closes above it
    new, why = level_fade.trail_stop(100.0, 98.0, 100.0, s.iloc[:8], s.iloc[:8], S2)
    assert new == pytest.approx(103.0 * (1 - S2.pad), abs=1e-4) and "103.00" in why
    assert level_fade.trail_stop(100.0, 98.0, new, s.iloc[:8], s.iloc[:8], S2) is None


def test_judge_trade_exits_on_the_trail_stop_first():
    from stockanalyzer.setups.base import SetupDecision
    s = _bars(DAY, 101.0)
    s.iloc[1, :4] = [101.0, 102.1, 100.9, 102.0]
    s.iloc[4, :4] = [102.0, 103.0, 101.9, 102.5]
    s.iloc[7, :4] = [102.8, 103.6, 102.7, 103.5]
    s.iloc[8:, :4] = [103.5, 103.6, 103.4, 103.5]
    s.iloc[12, :4] = [103.0, 103.1, 101.0, 101.5]            # breaks 102.69
    dec = SetupDecision(True, "", "level_fade", "lvl-52w-s2", entry=100.0, stop=98.0,
                        target=120.0, rr=10.0, filled_intrabar=True)
    out = level_fade.judge_trade(dec, s, 0, S2, spread=0.0)
    assert out["status"] == "trail" and out["exit_t"] == "10:30"
    assert out["gross_r"] == pytest.approx((103.0 * (1 - S2.pad) - 100.0) / 2.0, abs=1e-6)


def test_harness_uses_the_setups_own_judge():
    daily = _daily(high=160.0, low=120.3)
    s = _bars(DAY, 123.0)
    s.iloc[10, :4] = [121.0, 121.1, 120.5, 120.8]
    hist = {"i5": pd.concat([_bars(PREV, 123.0), s]), "daily": daily,
            "days": [pd.Timestamp(PREV), pd.Timestamp(DAY)]}
    trades = harness.run_day(hist, 1, [(level_fade, S2)])
    assert [t["status"] for t in trades] == ["eod"] and trades[0]["t"] == "10:25"


# ── live path ──────────────────────────────────────────────────────────────── #
def test_only_opening_range_setups_read_in_the_opening_range(monkeypatch):
    seen = []
    for name in ("silver_bullet", "level_fade"):
        mod = SETUPS[name]
        monkeypatch.setattr(mod, "signal", lambda ctx, cfg, n=name: seen.append(n) or
                            NS(fired=False, variant=cfg.name))
    setup_bots.decisions(NS(asof=None), opening_range=True)
    assert set(seen) == {"level_fade"}
    seen.clear()
    setup_bots.decisions(NS(asof=None))
    assert {"silver_bullet", "level_fade"} <= set(seen)


def test_live_context_carries_the_underlying():
    daily = _daily(high=134.57, low=80.0)
    ref = _bars(DAY, 134.0)
    etf = _bars(DAY, 9.0)
    now = pd.Timestamp(f"{DAY} 09:50", tz=ET)
    ctx = setup_bots.live_context(etf, None, None, now, ref_frame=ref, ref_daily=daily,
                                  ref_leverage=-2.0)
    assert ctx.ref_leverage == -2.0
    assert list(ctx.ref_session.index) == list(ctx.session.index)   # 09:30..09:45
    assert ctx.ref_daily.index.max() < pd.Timestamp(DAY)
    assert setup_bots.live_context(etf, None, None, now).ref_session is None


def test_reference_reads_the_users_etf_link(owner, monkeypatch):
    from stockanalyzer import etf_links
    etf_links.set_link("ANTZ", "ANT", -2.0, user_id=owner)
    setup_bots._REF_MEMO.clear()
    provider = NS(fetch_cached=lambda t, tf, **k: f"{t}-{tf.name}")
    ref = setup_bots.reference("ANTZ", owner, provider, clock=lambda: 1.0)
    assert ref == {"ref_frame": "ANT-D1", "ref_daily": "ANT-Y1", "ref_leverage": -2.0}
    assert setup_bots.reference("NVDA", owner, provider) == {"reference_required": True}
    etf_links.ensure("NVDA", user_id=owner)                  # verified: its own reference
    assert setup_bots.reference("NVDA", owner, provider) == {}


def test_live_rows_are_managed_and_remember_their_fill_bar():
    dec = NS(setup="level_fade", reason="r", variant="lvl-52w-s2", rr=10.0)
    assert setup_bots.is_managed(dec)
    assert not setup_bots.is_managed(NS(setup="silver_bullet"))
    snap = setup_bots.snapshot(dec, pd.Timestamp(f"{DAY} 09:30", tz=ET))
    assert snap["fill_bar"].startswith(f"{DAY}T09:30")


def test_the_book_trails_a_level_fade_row(owner):
    """manage() runs the setup's trail on the row's completed bars: breakeven at +1R,
    then under a broken swing high; the gap bot's rules never touch it."""
    s = _bars(DAY, 101.0, n=12)
    s.iloc[1, :4] = [101.0, 102.1, 100.9, 102.0]
    s.iloc[4, :4] = [102.0, 103.0, 101.9, 102.5]
    s.iloc[7, :4] = [102.8, 103.6, 102.7, 103.5]
    fill = pd.Timestamp(f"{DAY} 09:30", tz=ET)
    pos = virtualbook.open_position(
        ticker="ANTZ", trader="lvl-52w-s2", entry=100.0, stop=98.0, target=120.0,
        managed=True, init_stop=98.0, horizon_days=1, now=fill.timestamp(),
        snapshot={"setup": "level_fade", "fill_bar": fill.isoformat()}, user_id=owner)
    reports = {Timeframe.D1: NS(df=s)}

    def at(t):
        return (pd.Timestamp(f"{DAY} {t}", tz=ET)).timestamp()

    virtualbook.manage("ANTZ", 102.0, reports, None, now=at("09:40"), user_id=owner)
    row = {r["id"]: r for r in virtualbook.load(user_id=owner)}[pos["id"]]
    assert row["stop"] == 100.0                               # breakeven, no spread
    virtualbook.manage("ANTZ", 103.5, reports, None, now=at("10:10"), user_id=owner)
    row = {r["id"]: r for r in virtualbook.load(user_id=owner)}[pos["id"]]
    assert row["stop"] == pytest.approx(103.0 * (1 - S2.pad), abs=1e-4)
    assert row["stop_moves"] == 2
