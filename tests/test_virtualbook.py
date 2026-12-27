"""Virtual paper-trading book: lifecycle, auto-close, pending orders, stats."""
from __future__ import annotations

import pytest

from stockanalyzer import costs, virtualbook as vb

FEE_PCT = costs.ACCOUNT_FEE / vb.STAKE_USD * 100      # the $5 round trip, in % of the stake


def _open(owner, **kw):
    base = dict(ticker="NOK", trader="me", entry=14.0, stop=13.3, target=14.8,
                kind="immediate", horizon_days=3, now=1_000_000.0, user_id=owner,
                snapshot={"score": 72, "setup": "Pullback to 20-EMA"})
    base.update(kw)
    return vb.open_position(**base)


def test_open_and_has_open(owner):
    pos = _open(owner)
    assert pos["status"] == "open"
    assert pos["shares"] == round(vb.STAKE_USD / 14.0, 4)
    assert vb.has_open("nok", "me", user_id=owner) is True
    assert vb.has_open("NOK", "bot-GO", user_id=owner) is False


def test_mark_stop_hit_is_conservative(owner):
    _open(owner)
    changed = vb.mark("NOK", 13.2, now=1_000_100.0, user_id=owner)
    assert len(changed) == 1
    c = changed[0]
    assert c["status"] == "closed" and c["close_reason"] == "stop_hit"
    assert c["exit_price"] == 13.3                             # exits AT the stop
    assert c["pnl_pct"] == round((13.3 / 14.0 - 1) * 100 - FEE_PCT, 2)
    assert c["pnl_usd"] < 0


def test_mark_target_hit(owner):
    _open(owner)
    changed = vb.mark("NOK", 14.9, now=1_000_100.0, user_id=owner)
    assert changed[0]["close_reason"] == "target_hit"
    assert changed[0]["pnl_pct"] == round((14.8 / 14.0 - 1) * 100 - FEE_PCT, 2)


def test_mark_expiry_at_market(owner):
    _open(owner)
    week_later = 1_000_000.0 + 6 * 86400          # > 3d × 1.5 cushion
    changed = vb.mark("NOK", 14.1, now=week_later, user_id=owner)
    assert changed[0]["close_reason"] == "expired"
    assert changed[0]["exit_price"] == 14.1


def test_pending_breakout_confirms_then_fills_on_retest(owner):
    # Two-phase throwback: confirm the break, THEN fill on the pullback to entry.
    pos = _open(owner, kind="breakout_wait", trigger=14.2, entry=14.2, target=15.0)
    assert pos["status"] == "pending"
    # Below the trigger: nothing.
    assert vb.mark("NOK", 14.1, now=1_000_050.0, user_id=owner) == []
    # A bare touch of the wall is not a confirmed break (needs the margin).
    assert vb.mark("NOK", 14.21, now=1_000_060.0, user_id=owner) == []
    # A real break clears the trigger — but does NOT fill yet (await the retest).
    assert vb.mark("NOK", 14.35, now=1_000_100.0, user_id=owner) == []
    # The throwback to the entry fills the order.
    changed = vb.mark("NOK", 14.2, now=1_000_150.0, user_id=owner)
    assert changed[0]["status"] == "open" and changed[0]["entry"] == 14.2
    # Then the target.
    changed = vb.mark("NOK", 15.1, now=1_000_200.0, user_id=owner)
    assert changed[0]["close_reason"] == "target_hit"


def test_breakout_that_runs_away_is_missed_not_chased(owner):
    # Confirms the break then only rises — never retests. We do NOT chase; the
    # order expires unfilled (the honest cost of waiting for the pullback).
    _open(owner, kind="breakout_wait", trigger=14.2, entry=14.2, target=15.0)
    assert vb.mark("NOK", 14.35, now=1_000_100.0, user_id=owner) == []   # broke out
    assert vb.mark("NOK", 14.9, now=1_000_200.0, user_id=owner) == []    # ran away, no retest
    week_later = 1_000_000.0 + 6 * 86400
    changed = vb.mark("NOK", 14.95, now=week_later, user_id=owner)
    assert changed[0]["status"] == "closed"
    assert changed[0]["close_reason"] == "cancelled"              # never filled


def test_breakout_then_failed_collapse_is_cancelled_not_stopped(owner):
    # Break confirms, then price collapses straight through the stop before any
    # retest fill — a failed breakout. We were never filled, so it's cancelled,
    # NOT a stop-loss (that's the loss the throwback model avoids).
    _open(owner, kind="breakout_wait", trigger=14.2, entry=14.2, stop=14.0, target=15.0)
    assert vb.mark("NOK", 14.35, now=1_000_100.0, user_id=owner) == []   # broke out
    changed = vb.mark("NOK", 13.9, now=1_000_150.0, user_id=owner)       # collapses < stop
    assert changed[0]["status"] == "closed"
    assert changed[0]["close_reason"] == "cancelled"
    assert changed[0]["pnl_pct"] == 0.0                           # never held → no loss


def test_pending_cancelled_when_break_never_comes(owner):
    _open(owner, kind="breakout_wait", trigger=14.2)
    week_later = 1_000_000.0 + 6 * 86400
    changed = vb.mark("NOK", 14.0, now=week_later, user_id=owner)        # never broke out
    assert changed[0]["status"] == "closed"
    assert changed[0]["close_reason"] == "cancelled"


def test_manual_close(owner):
    pos = _open(owner)
    closed = vb.close_position(pos["id"], 14.4, now=1_000_100.0, user_id=owner)
    assert closed["close_reason"] == "manual"
    assert closed["pnl_pct"] == round((14.4 / 14.0 - 1) * 100 - FEE_PCT, 2)
    assert vb.has_open("NOK", "me", user_id=owner) is False


def test_custom_stake_scales_pnl(owner):
    pos = _open(owner, stake=2500.0)
    assert pos["stake"] == 2500.0
    assert pos["shares"] == round(2500.0 / 14.0, 4)
    changed = vb.mark("NOK", 14.9, now=1_000_100.0, user_id=owner)   # target hit
    c = changed[0]
    # Gross P&L $ scales with the stake; the fee is fixed, so it weighs less.
    expected = round((14.8 - 14.0) * (2500.0 / 14.0) - costs.ACCOUNT_FEE, 2)
    assert c["pnl_usd"] == expected
    assert c["pnl_pct"] == round((14.8 / 14.0 - 1) * 100 - costs.ACCOUNT_FEE / 25, 2)


def test_stats_by_trader_band_setup(owner):
    a = _open(owner, trader="me", snapshot={"score": 82, "setup": "Pullback to 20-EMA"})
    b = _open(owner, trader="bot-GO", ticker="INTC",
              snapshot={"score": 65, "setup": "Breakout (volume)"})
    vb.close_position(a["id"], 14.8, now=1_000_100.0, user_id=owner)     # win
    vb.close_position(b["id"], 13.4, now=1_000_100.0, user_id=owner)     # loss
    s = vb.stats(vb.load(user_id=owner))
    assert s["totals"]["n"] == 2 and s["totals"]["win_rate"] == 50
    assert s["traders"]["me"]["wins"] == 1
    assert s["traders"]["bot-GO"]["losses"] == 1
    assert s["bands"]["80+"]["n"] == 1 and s["bands"]["60–69"]["n"] == 1
    assert s["setups"]["Pullback to 20-EMA"]["win_rate"] == 100


def test_bot_report_covers_every_trader_with_live_and_unrealized(owner):
    traders = ["me", "bot-GO", "bot-70", "bot-BRK", "rev-strong-touch"]
    for i, t in enumerate(traders):
        pos = _open(owner, trader=t, ticker=f"T{i}")
        vb.close_position(pos["id"], 14.7 if i % 2 else 13.5, now=1_000_100.0,
                          user_id=owner)
    _open(owner, trader="rev-trend-confirm", ticker="LIVE")         # open, priced
    _open(owner, trader="rev-trend-confirm", ticker="NOPX")         # open, unpriced
    _open(owner, trader="bot-BRK", ticker="ARM", kind="breakout_wait", trigger=14.2)
    rep = vb.bot_report(vb.load(user_id=owner), {"LIVE": 15.0})
    rows = {r["trader"]: r for r in rep["rows"]}
    # Every trader appears — no truncation, even one with only live trades.
    assert set(rows) == set(traders) | {"rev-trend-confirm"}
    rc = rows["rev-trend-confirm"]
    assert rc["closed"] == 0 and rc["open"] == 2
    assert rc["unrealized_usd"] == round(
        (15.0 - 14.0) * vb.STAKE_USD / 14.0 - costs.ACCOUNT_FEE, 2)
    assert rep["unpriced"] == 1                                      # NOPX unknown, not $0
    assert rows["bot-BRK"]["armed"] == 1 and rows["bot-BRK"]["closed"] == 1
    assert rows["bot-GO"]["total_usd"] == rows["bot-GO"]["realized_usd"]
    assert rows["rev-strong-touch"]["rule"] != "?"
    month = vb._month(1_000_100.0)
    assert abs(sum(m[month] for m in rep["months"].values())
               - sum(r["realized_usd"] for r in rep["rows"])) < 0.01


def test_cancelled_excluded_from_stats(owner):
    pos = _open(owner, kind="breakout_wait", trigger=14.2)
    vb.close_position(pos["id"], 0, user_id=owner)        # pending → cancelled
    s = vb.stats(vb.load(user_id=owner))
    assert s["totals"]["n"] == 0


# --------------------------------------------------------------------------- #
# A bot enters a ticker at most once per ET session (owner's rule, 2026-11-02).
# --------------------------------------------------------------------------- #
def _et(ts: str) -> float:
    import pandas as pd
    return pd.Timestamp(ts, tz="America/New_York").timestamp()


def test_a_bot_does_not_re_enter_a_ticker_it_traded_today(owner):
    from stockanalyzer import virtualbook as vb
    t0 = _et("2026-10-20 10:00")
    row = vb.open_position(ticker="NBIZ", trader="rev-trend-touch", entry=30.0, stop=29.0,
                           target=31.0, horizon_days=1, now=t0, user_id=owner)
    assert vb.has_open("NBIZ", "rev-trend-touch", user_id=owner, now=t0) is True
    vb.mark("NBIZ", 28.9, now=t0 + 600, user_id=owner)              # stopped out
    assert vb.load(user_id=owner)[0]["id"] == row["id"]
    later = _et("2026-10-20 14:00")
    assert vb.has_open("NBIZ", "rev-trend-touch", user_id=owner, now=later) is True   # same day
    assert vb.has_open("NBIZ", "rev-strong-touch", user_id=owner, now=later) is False  # other bot
    assert vb.has_open("SNXX", "rev-trend-touch", user_id=owner, now=later) is False  # other ticker
    next_day = _et("2026-10-21 09:50")
    assert vb.has_open("NBIZ", "rev-trend-touch", user_id=owner, now=next_day) is False


def test_the_human_trader_may_re_enter_and_unfilled_orders_do_not_count(owner):
    from stockanalyzer import virtualbook as vb
    t0 = _et("2026-10-20 10:00")
    vb.open_position(ticker="AMD", trader="me", entry=100.0, stop=98.0, target=104.0,
                     now=t0, user_id=owner)
    vb.mark("AMD", 97.0, now=t0 + 60, user_id=owner)
    assert vb.has_open("AMD", "me", user_id=owner, now=t0 + 3600) is False
    vb.open_position(ticker="AMD", trader="bot-BRK", entry=105.0, stop=101.0, target=113.0,
                     kind="breakout_wait", trigger=105.0, horizon_days=1, now=t0, user_id=owner)
    assert vb.has_open("AMD", "bot-BRK", user_id=owner, now=t0) is True     # pending blocks
    vb.mark("AMD", 100.0, now=t0 + 2 * 86400, user_id=owner)               # stale: cancelled
    [brk] = [r for r in vb.load(user_id=owner) if r["trader"] == "bot-BRK"]
    assert brk["close_reason"] == "cancelled" and brk["activated_ts"] is None
    # An order that never filled is not an entry: same day, the bot may try again.
    assert vb.has_open("AMD", "bot-BRK", user_id=owner, now=t0 + 3600) is False


# --------------------------------------------------------------------------- #
# The $5 round-trip fee: a bot's trade must be worth it (owner's rule, 2026-12-23).
# --------------------------------------------------------------------------- #
def test_a_bot_is_refused_a_trade_the_fee_eats(owner):
    # $1,000 at +1.4% = $14 gross, $9 net: under the $10 minimum.
    assert _open(owner, trader="bot-GO", entry=100.0, stop=98.0, target=101.4) is None
    assert vb.load(user_id=owner) == []
    # A refusal does not use up the bot's one entry of the day.
    assert vb.has_open("NOK", "bot-GO", user_id=owner) is False
    # +1.5% = $15 gross, $10 net: exactly enough.
    row = _open(owner, trader="bot-GO", entry=100.0, stop=98.0, target=101.5)
    assert row["status"] == "open" and row["fee_usd"] == 5.0


def test_a_person_may_take_a_trade_the_fee_eats(owner):
    assert _open(owner, entry=100.0, stop=99.0, target=100.5)["status"] == "open"


def test_a_move_smaller_than_the_fee_is_a_loss(owner):
    pos = _open(owner, entry=100.0, stop=98.0, target=104.0)
    assert vb.unrealized_usd(pos, 100.4) == -1.0
    c = vb.close_position(pos["id"], 100.4, now=1_000_100.0, user_id=owner)
    assert c["exit_price"] == 100.4                    # the fill price stays the fill price
    assert c["pnl_usd"] == -1.0 and c["pnl_pct"] == -0.1
    assert vb.stats(vb.load(user_id=owner))["totals"]["losses"] == 1


def test_a_cancelled_order_pays_no_fee(owner):
    pos = _open(owner, kind="breakout_wait", trigger=14.2)
    assert vb.close_position(pos["id"], 0, user_id=owner)["pnl_usd"] == 0.0


def test_entry_check_counts_the_fee_on_both_sides():
    c = costs.entry_check(100.0, 98.0, 104.0)
    assert c.ok and c.net_target == pytest.approx(35.0) and c.net_risk == pytest.approx(25.0)
    assert c.net_rr == pytest.approx(1.4)              # 2.0 before the fee
    # The fee is fixed: the same trade on a small stake isn't worth it.
    assert not costs.entry_check(100.0, 98.0, 104.0, 300.0).ok
    assert not costs.entry_check(0.0, 0.0, 0.0).ok


# --------------------------------------------------------------------------- #
# A bot's money: $2,000 per entry, $10,000 in all.
# --------------------------------------------------------------------------- #
def _buy(owner, ticker, trader="bot-70", **kw):
    return vb.open_position(ticker=ticker, trader=trader, entry=100.0, stop=98.0,
                            target=106.0, user_id=owner, **kw)


def test_a_bot_entry_is_cut_to_the_cap_and_a_person_is_not(book_db, owner):
    assert _buy(owner, "AAA", stake=5000.0)["stake"] == costs.MAX_ENTRY_USD == 2000.0
    assert _buy(owner, "AAA", trader="me", stake=5000.0)["stake"] == 5000.0


def test_a_bot_never_has_more_than_its_capital_at_work(book_db, owner):
    first = [_buy(owner, f"T{i}", stake=2000.0) for i in range(4)][0]
    assert _buy(owner, "PEND", kind="breakout_wait", trigger=101.0, stake=2000.0)   # an order holds money
    assert _buy(owner, "FULL") is None
    assert _buy(owner, "FULL", trader="bot-GO") is not None      # each bot has its own money
    assert not vb.has_open("FULL", "bot-70", user_id=owner)      # refused, not used up for the day
    vb.close_position(first["id"], 101.0, user_id=owner)
    assert _buy(owner, "FULL", stake=2000.0) is not None
