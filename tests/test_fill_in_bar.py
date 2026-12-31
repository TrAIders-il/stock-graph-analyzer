"""What a simulator books while the live bot looks again and again inside one bar."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from stockanalyzer import costs, replay, setup_bots
from stockanalyzer.data.schema import Print
from stockanalyzer.setups import harness
from stockanalyzer.setups.base import SetupContext, SetupDecision, after_fill, fill_in_bar
from tests.test_replay_book import _NO_BOTS, _bar, _db, _session, _with_setup
from tests.test_setups import DAY, _flat, _hist

T = pd.Timestamp("2026-10-20 10:15", tz="America/New_York")


def _dec(entry=100.0, stop=98.0, target=102.0, setup="double_bottom"):
    return SetupDecision(True, "test", setup, "xfade-dbl-bottom", entry=entry, stop=stop,
                         target=target, rr=1.0)


def _row(o, h, l, c):
    return pd.Series({"open": o, "high": h, "low": l, "close": c})


def _dearest(dec):
    """The highest whole cent the cost rule accepts for this plan, by trying them all."""
    return max(p / 100 for p in range(9801, 10200) if costs.entry_check(p / 100, dec.stop, dec.target).ok)


def test_an_acceptable_open_is_the_fill():
    assert fill_in_bar(_dec(), _row(100.0, 101, 99, 100), T).entry == 100.0


def test_a_dear_open_fills_at_the_dearest_price_the_cost_rule_accepts():
    dec = _dec()
    best = _dearest(dec)
    assert 98 < best < 101.5
    got = fill_in_bar(dec, _row(101.5, 101.6, 99.0, 99.5), T)
    assert got.entry == best and got.stop == dec.stop and got.target == dec.target
    assert fill_in_bar(dec, _row(101.5, 101.6, best, 101.5), T).entry == best
    assert fill_in_bar(dec, _row(101.5, 101.6, best + 0.01, 101.5), T) is None    # never got there


def test_a_limit_is_filled_at_the_limit_when_the_next_bar_trades_down_to_it():
    dec = _dec(entry=99.0, setup="silver_bullet")
    assert fill_in_bar(dec, _row(99.4, 99.5, 98.9, 99.3), T).entry == 99.0
    assert fill_in_bar(dec, _row(99.4, 99.5, 99.1, 99.3), T) is None


def test_an_open_through_the_stop_ends_the_signal():
    assert fill_in_bar(_dec(), _row(97.9, 101, 97.5, 100), T) is None


def test_without_the_cost_rule_only_the_price_limits_count():
    assert fill_in_bar(_dec(), _row(101.9, 101.95, 99, 100), T, cost_gate=False).entry == 101.9


def test_the_high_before_an_entry_inside_the_bar_is_not_a_win():
    """Open 101.5, high past the target, low past the entry: which came first is unknown."""
    dec = fill_in_bar(_dec(), _row(101.5, 102.5, 99.0, 99.5), T)
    bars = pd.DataFrame([_row(101.5, 102.5, 99.0, 99.5)], index=[T])
    booked, best = after_fill(dec, bars, 0), after_fill(dec, bars, 0, best=True)
    assert booked.high.iloc[0] == dec.entry and best.high.iloc[0] == 102.5
    assert booked.low.iloc[0] == 99.0 and booked.open.iloc[0] == dec.entry
    assert bars.open.iloc[0] == 101.5                                    # the input is untouched
    at_open = fill_in_bar(_dec(), _row(100.0, 102.5, 99.0, 99.5), T)
    assert after_fill(at_open, bars.assign(open=100.0), 0).high.iloc[0] == 102.5


def test_the_replay_and_the_live_bot_buy_at_the_same_price(tmp_path):
    """Walk the live bot down the bar cent by cent: its first purchase is the replay's."""
    signal = _with_setup(_bar(0), entry=104.0, stop=102.5, target=106.0)
    sess = _session([signal, replace(_bar(1, low=102.9, high=106.0, close=103.4), open=105.4)])
    replay.apply_setups(sess, 1, {**_NO_BOTS, "setups": True}, _db(tmp_path))
    [row] = replay.load_book(_db(tmp_path))
    dec, t = signal.bots.setups[0], sess.bars[0].t
    ctx = SetupContext(pd.DataFrame({"low": [1.0]}, index=[t]), None, None, None, None)
    now = ctx.decision_at + pd.Timedelta(seconds=30)
    looks = (setup_bots.live_fill(dec, ctx, NS(price=p / 100, source="", observed_ts=now.timestamp()), now)
             for p in range(10540, 10289, -1))
    live = next(d for d in looks if d and costs.entry_check(d.entry, d.stop, d.target).ok)
    assert row["entry"] == live.entry < 105.4
    assert row["status"] == "open"                          # 106 was touched, but before or after?


def test_the_harness_books_the_same_fill_and_shows_the_doubt():
    s = _flat(DAY, 100.0)
    s.iloc[6, :4] = [101.5, 102.5, 99.4, 99.5]              # dear open, target and entry in one bar
    s.iloc[7:, :4] = [99.5, 99.6, 99.4, 99.5]

    def signal(ctx, cfg):
        fired = len(ctx.session) == 6
        return _dec() if fired else SetupDecision(False, "", "double_bottom", cfg.name)
    mod = NS(NAME="double_bottom", signal=signal)
    [t] = harness.run_day(_hist(s), 1, [(mod, NS(name="xfade-dbl-bottom"))])
    assert t["entry"] == _dearest(_dec()) and t["t"] == "10:00"
    assert t["status"] == "eod" and t["net_r"] < 0 < t["best_r"]


@pytest.mark.parametrize("price,ok", [(100.0, True), (101.9, False)])
def test_a_quote_the_cost_rule_refuses_leaves_the_live_signal_alive(owner, price, ok):
    """The behaviour ``fill_in_bar`` copies: a refused quote does not use the signal up."""
    from stockanalyzer import virtualbook
    kw = dict(ticker="ABC", trader="xfade-dbl-bottom", stop=98.0, target=102.0, horizon_days=1,
              user_id=owner, now=T.timestamp())
    first = virtualbook.open_position(entry=Print(price, T.timestamp()), **kw)
    assert bool(first) is ok
    assert bool(virtualbook.open_position(entry=99.0, **kw)) is not ok
