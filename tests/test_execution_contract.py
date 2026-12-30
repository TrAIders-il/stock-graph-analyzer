"""Focused adversarial fixtures for the review execution contract."""
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from scripts import algo_replay_ab as ab
from stockanalyzer import bar_archive, costs, etf_links, replay, setup_bots, virtualbook
from stockanalyzer.brokers import ledger, router
from stockanalyzer.brokers.base import Fill, Position
from stockanalyzer.data.schedule import validate_window
from stockanalyzer.setups import double_bottom, harness, level_fade, reversal
from stockanalyzer.setups.base import SetupContext, SetupDecision
from tests.test_replay_book import _bar, _session, _db, _ALL_BOTS
from tests.test_setups import _flat, _hist, _sb_session, _db_session, _sb, DAY


def test_gap_and_dual_hit_use_order_at_open():
    bars = pd.DataFrame([dict(open=95, high=103, low=94, close=99)])
    assert replay.judge_intraday(bars, 100, 99, 102, 2) == ("stop", -5)
    bars.loc[0, "open"] = 103
    assert replay.judge_intraday(bars, 100, 99, 102, 2) == ("target", 2)
    bars.loc[0, "open"] = 100
    assert replay.judge_intraday(bars, 100, 99, 102, 2) == ("stop", -1)


def test_new_stop_only_works_on_next_bar(tmp_path):
    from dataclasses import replace
    sess = _session([_bar(0, gap_fired=True),
                     replace(_bar(1, low=103, high=107, close=106.2), open=104),
                     replace(_bar(2, low=100, high=104, close=102), open=101)])
    db = _db(tmp_path)
    replay.apply_bar(sess, 0, _ALL_BOTS, db)
    assert replay.load_book(db) == []
    replay.apply_bar(sess, 1, _ALL_BOTS, db)
    [p] = replay.load_book(db)
    assert p["status"] == "open" and p["stop"] > p["entry"]
    replay.apply_bar(sess, 2, _ALL_BOTS, db)
    [p] = replay.load_book(db)
    assert p["exit_price"] == 101
    expected = (101 - 104 - .104) * p["shares"] - 5
    assert p["pnl_usd"] == round(expected, 2)
    assert replay.trade_r(p) == pytest.approx(expected / (p["shares"] * 2))


@pytest.mark.parametrize("stop", [101, 100, 99.999999, 0, float("nan")])
def test_bad_geometry_before_booking(stop):
    assert not costs.entry_check(100, stop, 103).ok


def test_partial_sale_and_reentry_reconcile_after_restart(book_db):
    a = Fill("a", "ABC", "buy", 10, 100, 2, 1, "one")
    b = Fill("b", "ABC", "sell", 4, 96, 1, 2, "two")
    c = Fill("c", "ABC", "buy", 1, 95, .5, 3, "three")
    with ledger.account_lock("paper") as book:
        ledger.reconcile(book, [a], [Position("ABC", 10, 100)])
    with ledger.account_lock("paper") as book:
        fills = ledger.reconcile(book, [c, b, b], [Position("ABC", 7, 99)])
        assert router.realized_today(fills, since=2) == pytest.approx(-17.8)
        ledger.reserve(book, "new")
    with ledger.account_lock("paper") as book:
        with pytest.raises(ValueError, match="unconfirmed"):
            ledger.reserve(book, "next")
        with pytest.raises(ValueError, match="disagree"):
            ledger.reconcile(book, [], [])


def test_missing_fund_reference_and_late_quotes_are_ineligible():
    bars = _flat(DAY, 100)
    ctx = SetupContext(bars.iloc[:5], None, None, None, None, reference_required=True)
    decision = level_fade.signal(ctx, level_fade.VARIANTS[0])
    assert not decision.fired and "missing" in decision.reason
    dec = SetupDecision(True, "x", "x", "x", 100, 98, 104, 2)
    quote = NS(price=100, observed_ts=ctx.asof.timestamp())
    assert setup_bots.live_fill(dec, ctx, quote, ctx.asof + setup_bots.BAR) is None


def test_open_exposure_cannot_be_duplicated_by_inverse(owner):
    etf_links.set_link("INV", "ABC", -2, user_id=owner)
    now = pd.Timestamp("2026-12-23 11:00", tz="America/New_York").timestamp()
    kw = dict(entry=100, stop=98, target=104, trader="bot-gap-mgd", now=now, user_id=owner)
    assert virtualbook.open_position(ticker="ABC", **kw)
    assert virtualbook.open_position(ticker="INV", **kw) is None


def test_signal_cannot_buy_historical_midpoint_or_last_bar():
    s = _sb_session()
    s.iloc[9, :3] = [97.6, 98.5, 97.35]        # the 97.3 limit traded in the signal bar only
    assert harness.run_day(_hist(s), 1, _sb()) == []
    s = _sb_session().iloc[:15]
    [row] = harness.run_day(_hist(s), 1, _sb())
    assert row["status"] == "target"
    [row] = harness.run_day(_hist(s.iloc[:10]), 1, _sb())
    assert row["status"] == "open" and row["net_r"] is None


def test_double_bottom_cannot_buy_the_confirmation_break():
    bars = _db_session().iloc[:24].copy()
    bars.iloc[-1, 1] = 98.5
    ctx = SetupContext(bars, None, None, None, None)
    assert not double_bottom.signal(ctx, double_bottom.VARIANTS[0]).fired


def test_prior_only_volume_and_one_support_vote():
    bars = _flat(DAY, 100)
    bars.iloc[:5, 4] = 100
    bars.iloc[5, 4] = 10000
    assert bar_archive.repaired_volume(bars.iloc[:6]).iloc[-1] == bar_archive.repaired_volume(bars).iloc[5]
    card = NS(supports=[100], session_low=100, battle_zones=[])
    assert reversal._support_confidence(card, 100, .4) == 1


def test_missing_same_day_on_both_sides_and_half_day_cutoff():
    day = "2026-12-24"
    bars = _flat(day, 100, n=42)
    hist = dict(days=pd.to_datetime(["2026-12-23", day]), i5=bars, market_i5=bars)
    assert len(validate_window(hist)) == 1
    with pytest.raises(ValueError, match="missing replay"):
        validate_window(hist, None, "2026-12-28")
    bars.iloc[-1, 2] = 90
    assert replay.judge_intraday(bars.iloc[-1:], 100, 99, 102, 2) == ("eod", 0)
    hist["market_i5"] = bars.iloc[:-1]
    with pytest.raises(ValueError, match="market"):
        validate_window(hist)


def test_missing_bars_zero_liquidity_and_bad_references_are_different_problems():
    from stockanalyzer.data.schedule import inspect_window
    day = "2026-12-24"
    good = _flat(day, 100, n=42)
    traded, market, stock = good.drop(good.index[3:5]), good.copy(), good.copy()
    traded.loc[good.index[7], "volume"] = 0
    market["volume"] = 0.0                                  # an index: nobody trades it here
    stock.loc[good.index[9], "low"] = 101.0                 # above its own open
    hist = dict(days=pd.to_datetime(["2026-12-23", day]), i5=traded, market_i5=market, ref={"i5": stock})
    expected, problems = inspect_window(hist)
    assert [(p["frame"], p["kind"], p["bars"]) for p in problems] == [
        ("instrument", "missing bars", 2), ("instrument", "zero liquidity", 1),
        ("underlying", "invalid prints", 1)]
    assert [str(d.date()) for d in expected] == [day] and {p["day"] for p in problems} == {day}
    with pytest.raises(ValueError, match="instrument missing bars .*; instrument zero liquidity"):
        validate_window(hist)


def test_same_r_different_stop_is_a_parity_failure():
    trade = dict(trader="A", entry=100, stop=99, target=102, shares=10, fee_usd=5,
                 gross_r=2, r=1.4, exit=102, out="10:15", **{"in": "10:00"})
    other = dict(trade, stop=98, held_until="10:15", raw_exit=102)
    assert ab.parity([trade], [other]) == ["execution differs ('A', '10:00', 100.0)"]
