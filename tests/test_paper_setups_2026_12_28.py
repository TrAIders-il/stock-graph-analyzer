"""The three $2,000 paper bots of 2026-12-28: breakout candles, VWAP continuation and
daily propulsion (stockanalyzer.setups)."""
from __future__ import annotations

import dataclasses
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import costs, replay, setup_bots, virtualbook
from stockanalyzer.setups import breakout_candles, harness, propulsion, vwap_continuation
from stockanalyzer.setups.base import STOP_BUFFER, SetupContext, SetupDecision, too_late_to_enter
from tests.test_setup_bots import _done, _result

ET = "America/New_York"
DAYS = [d for d in pd.bdate_range("2026-10-01", "2026-10-15")]
DAY = f"{DAYS[-1]:%Y-%m-%d}"
BRK, VWAP, PROP = ((m, m.VARIANTS[0]) for m in (breakout_candles, vwap_continuation, propulsion))


def _bars(day, price=100.0, volume=1000.0):
    idx = pd.date_range(f"{day:%Y-%m-%d} 09:30", f"{day:%Y-%m-%d} 15:55", freq="5min", tz=ET)
    return pd.DataFrame({"open": price, "high": price + .05, "low": price - .05,
                         "close": price, "volume": volume}, index=idx)


def _hourly(day, bodies, start=100.0):
    """A session whose hourly candles have these bodies; each moves in its last bar."""
    out, price = _bars(day, start), start
    for n, body in enumerate(bodies):
        part = out.index[12 * n:12 * n + 12]
        out.loc[part, ["open", "high", "low", "close"]] = [price, price + .05, price - .05, price]
        new = price + body
        out.loc[part[-1], ["high", "low", "close"]] = [max(price, new) + .05,
                                                      min(price, new) - .05, new]
        price = new
    out.loc[out.index[12 * len(bodies):], ["open", "high", "low", "close"]] = \
        [price, price + .05, price - .05, price]
    return out


def _daily(closes=None):
    idx = pd.bdate_range(end=DAYS[-2], periods=60)
    c = np.full(60, 100.0) if closes is None else np.asarray(closes, float)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1e6}, index=idx)


def _hist(today, before=None, daily=None):
    before = before if before is not None else [_bars(d) for d in DAYS[:-1]]
    return {"i5": pd.concat([*before, today]).sort_index(),
            "daily": _daily() if daily is None else daily, "days": list(DAYS)}


def _run(hist, variant, **kw):
    return harness.run_day(hist, len(DAYS) - 1, [variant], **kw)


# ---------------------------------------------------------------- breakout candles
WAVES = (1.0, -1.0, 1.0, -1.0, 1.0, -1.0)                 # the average body is $1


def _brk_hist(today=(.5, -.5, .5, 1.6), before=WAVES):
    return _hist(_hourly(DAYS[-1], today), [_hourly(d, before) for d in DAYS[:-1]])


def test_breakout_buys_the_big_hourly_close_and_sells_at_the_close():
    [t] = _run(_brk_hist(), BRK)
    assert (t["t"], t["entry"], t["status"]) == ("13:25", 102.1, "eod")   # 13:30 close
    assert t["stop"] == pytest.approx(100.5 * (1 - STOP_BUFFER), abs=1e-4)
    assert t["exit_t"] == "15:55"


@pytest.mark.parametrize("today", [
    (.5, -.5, .5, -1.6),                                  # a red candle
    (.5, -.5, .5, 1.2),                                   # not big enough
    (.5, -.8, .5, 1.6),                                   # one of the three is not small
    (.9, .9, .5, .5, .5, 1.6),                            # finishes at 15:30, too late
])
def test_breakout_stands_aside(today):
    assert _run(_brk_hist(today), BRK, cost_gate=False) == []


def test_breakout_needs_earlier_sessions_and_whole_candles():
    hist = _brk_hist()
    day = hist["i5"][hist["i5"].index >= pd.Timestamp(DAY, tz=ET)]
    asof = day[day.index <= pd.Timestamp(f"{DAY} 13:25", tz=ET)]
    earlier = hist["i5"][hist["i5"].index < pd.Timestamp(DAY, tz=ET)]
    assert breakout_candles.signal(SetupContext(asof, None, None, None, None, history=earlier),
                                   BRK[1]).fired
    assert not breakout_candles.signal(SetupContext(asof, None, None, None, None), BRK[1]).fired
    hole = asof.drop(asof.index[-3])
    assert not breakout_candles.signal(SetupContext(hole, None, None, None, None, history=earlier),
                                       BRK[1]).fired


# ---------------------------------------------------------------- VWAP continuation
def _vwap_day(turn=101.6, dip=100.0):
    """Quiet, three strong closes, a dip to VWAP, then the turn at 10:15 (bar label)."""
    s = _bars(DAYS[-1])
    s["volume"] = [5000.0] * 4 + [500.0] * (len(s) - 4)
    path = [100, 100.1, 99.9, 100, 101, 102, 103, 101.5, dip, turn] + [turn] * (len(s) - 10)
    c = np.array(path, float)
    o = np.r_[c[0], c[:-1]]
    s["open"], s["close"] = o, c
    s["high"], s["low"] = np.maximum(o, c) + .05, np.minimum(o, c) - .05
    return s


def test_vwap_continuation_buys_the_turn_up_after_the_dip():
    [t] = _run(_hist(_vwap_day()), VWAP)
    stop = 99.95 * (1 - STOP_BUFFER)
    assert (t["t"], t["entry"]) == ("10:15", 101.6)
    assert t["stop"] == pytest.approx(stop, abs=1e-4)
    assert t["target"] == pytest.approx(101.6 + 3 * (101.6 - stop), abs=1e-4)


@pytest.mark.parametrize("kw", [dict(turn=101.0),         # under the high of the bar before
                                dict(dip=90.0),           # the dip closed under the lower band
                                dict(dip=101.4)])         # never came back to VWAP
def test_vwap_continuation_stands_aside(kw):
    assert _run(_hist(_vwap_day(**kw)), VWAP, cost_gate=False) == []


def test_vwap_continuation_is_a_morning_trade():
    s = _vwap_day()
    late = pd.concat([_bars(DAYS[-1]).iloc[:18], s.iloc[:60].set_axis(s.index[18:])])
    late["volume"] = 1000.0
    assert all(t["t"] <= "11:00" for t in _run(_hist(late), VWAP, cost_gate=False))


# ---------------------------------------------------------------- daily propulsion
UPTREND = np.linspace(80, 120, 60)


def _limit():
    c = pd.Series(UPTREND)
    return c.ewm(span=8, adjust=False).mean().iloc[-1] * 1.0025


def _prop_day(dip_at=6, price=119.0):
    s = _bars(DAYS[-1], price)
    s.iloc[dip_at, 2] = _limit() - .2                      # this bar's low
    return s


def _prop_hist(s, daily=UPTREND):
    return _hist(s, daily=_daily(daily))


def test_propulsion_buys_the_first_dip_at_the_limit():
    [t] = _run(_prop_hist(_prop_day()), PROP)
    slow = pd.Series(UPTREND).ewm(span=21, adjust=False).mean().iloc[-1]
    stop = min(slow, _limit() * .96)
    assert (t["t"], t["entry"]) == ("10:00", pytest.approx(_limit(), abs=1e-4))
    assert t["stop"] == pytest.approx(stop, abs=1e-4)
    assert t["target"] == pytest.approx(_limit() + 3 * (_limit() - stop), abs=1e-4)


def test_propulsion_fills_at_the_open_when_the_day_opens_under_the_limit():
    [t] = _run(_prop_hist(_bars(DAYS[-1], 115.0)), PROP)
    assert (t["t"], t["entry"]) == ("09:30", 115.0)


@pytest.mark.parametrize("hist", [
    _prop_hist(_prop_day(), UPTREND[::-1]),                # a downtrend
    _prop_hist(_prop_day(), np.r_[UPTREND[:-1], 100.0]),   # yesterday closed under its average
    _prop_hist(_prop_day(dip_at=70)),                      # first dip at 15:20
    _hist(_prop_day(), daily=_daily(UPTREND).iloc[:-1]),   # yesterday's daily bar is missing
])
def test_propulsion_stands_aside(hist):
    assert _run(hist, PROP, cost_gate=False) == []


def test_only_the_first_dip_counts():
    s = _prop_day()
    s.iloc[12, 2] = _limit() - .3
    ctx = SetupContext(s.iloc[:13], _bars(DAYS[-2]), None, None, _daily(UPTREND))
    assert not propulsion.signal(ctx, PROP[1]).fired


# ---------------------------------------------------------------- shared
@pytest.mark.parametrize("hist,variant", [(_brk_hist(), BRK), (_hist(_vwap_day()), VWAP),
                                          (_prop_hist(_prop_day()), PROP)])
def test_future_bars_never_change_the_entry(hist, variant):
    [base] = _run(hist, variant)
    noisy = {**hist, "i5": hist["i5"].copy()}
    late = noisy["i5"].index > pd.Timestamp(f"{DAY} {base['t']}", tz=ET)
    noisy["i5"].loc[late, ["open", "high", "low", "close"]] = \
        np.random.default_rng(1).uniform(50, 150, (late.sum(), 4))
    [t] = _run(noisy, variant)
    keys = ("t", "entry", "stop", "target")
    assert [t[k] for k in keys] == [base[k] for k in keys]


def test_no_entry_in_the_last_55_minutes_of_a_half_day():
    assert too_late_to_enter(pd.Timestamp("2026-11-27 12:25", tz=ET))
    assert not too_late_to_enter(pd.Timestamp("2026-11-27 12:00", tz=ET))
    assert not too_late_to_enter(pd.Timestamp("2026-11-30 15:00", tz=ET))


def test_the_rules_are_frozen_once_traded():
    """Change a rule by adding a variant, never by editing one (``traders.py``, "Names")."""
    assert dataclasses.asdict(BRK[1]) == dict(
        name="brk-60m", candle_bars=12, average_bars=20, small_bars=3, small_mult=0.6,
        big_mult=1.5, window_start="09:45", window_end="15:00", target_r=20.0, stake=2000.0)
    assert dataclasses.asdict(VWAP[1]) == dict(
        name="vwap-cont-3r", band=2.0, strong_closes=3, window_start="09:45",
        window_end="11:00", target_r=3.0, min_target=0.015, stake=2000.0)
    assert dataclasses.asdict(PROP[1]) == dict(
        name="prop-day-3r", fast=8, slow=21, min_days=22, front=0.0025, stop_pct=0.04,
        window_end="15:00", target_r=3.0, stake=2000.0)


def test_only_the_new_bots_have_their_own_stake():
    stakes = {cfg.name: setup_bots.stake_of(SetupDecision(True, "", mod.NAME, cfg.name))
              for mod, cfg in setup_bots.variants()}
    assert [stakes.pop(n) for n in ("brk-60m", "vwap-cont-3r", "prop-day-3r")] == [2000.0] * 3
    assert set(stakes.values()) == {costs.STAKE_USD}


@pytest.mark.parametrize("hist,variant", [(_brk_hist(), BRK), (_hist(_vwap_day()), VWAP),
                                          (_prop_hist(_prop_day(dip_at=1)), PROP)])
def test_the_worker_opens_each_bot_with_2000_dollars(owner, monkeypatch, hist, variant):
    """The live path: two days of bars from the radar, earlier sessions read apart. The
    propulsion dip is at 09:35, inside the opening range."""
    import stockanalyzer.radar_worker as worker
    monkeypatch.setattr(worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    today = pd.Timestamp(DAY, tz=ET)
    monkeypatch.setattr(setup_bots, "prior_sessions",
                        lambda *a, **k: hist["i5"][hist["i5"].index < today])
    [t] = _run(hist, variant)
    live = {**hist, "i5": hist["i5"][hist["i5"].index >= pd.Timestamp(DAYS[-2], tz=ET)]}
    now = pd.Timestamp(f"{DAY} {t['t']}", tz=ET) + setup_bots.BAR
    worker.run_setup_bots(owner, "SNXX", _result(live), now.to_pydatetime())
    [row] = [r for r in virtualbook.load(user_id=owner) if r["trader"] == t["variant"]]
    assert (row["stake"], row["managed"]) == (2000.0, False)
    assert (row["entry"], row["stop"], row["target"]) == pytest.approx(
        (t["entry"], t["stop"], t["target"]))


def test_the_replay_books_the_same_stake(tmp_path):
    dec = SetupDecision(True, "", "propulsion", "prop-day-3r", entry=100.0, stop=96.0,
                        target=112.0, rr=3.0)
    t = pd.Timestamp(f"{DAY} 10:25", tz=ET)
    bar = NS(t=t, clock="10:25", epoch=t.timestamp(), low=99.0, scored=(),
             bots=NS(fired_setups=[dec]))
    replay.apply_setups(NS(ticker="SNXX", bars=[bar]), 0, {"setups": True}, tmp_path / "r.db")
    [row] = replay.load_book(tmp_path / "r.db")
    assert (row["trader"], row["stake"]) == ("prop-day-3r", 2000.0)
