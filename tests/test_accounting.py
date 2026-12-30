"""The accounting contract (docs/accounting.md): net = gross - commission - execution drag, each
counted once, and the same net dollars wherever a trade is shown."""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import date

import pandas as pd
import pytest

from algolab import analyze
from scripts import algo_economics, export_trades, trade_query
from stockanalyzer import costs, dailyreport as dr, rangereport as rr, replay, virtualbook
from stockanalyzer.brokers import router
from stockanalyzer.brokers.base import Fill
from stockanalyzer.ui import trade_list
from tests.test_rangereport import at, et

MON, TUE = date(2026, 12, 7), date(2026, 12, 8)


def buy(owner, entry=100.0, stop=95.0, target=110.0, trader="bot-GO", ticker="ABC", when=None, **kw):
    return virtualbook.open_position(ticker=ticker, trader=trader, entry=entry, stop=stop,
                                     target=target, now=when or et(MON, "10:00"), user_id=owner,
                                     snapshot={"setup": "pullback", "score": 72}, **kw)


def older(owner, *, fee, managed=False, trader="bot-GO", ticker="OLD", when=None):
    """An open row as the app wrote it before the execution cost was recorded."""
    when = when or et(MON, "10:00")
    return virtualbook._REPOSITORY.insert(owner, {
        "id": f"old-{ticker}-{fee:g}"[:10], "ticker": ticker, "trader": trader, "status": "open",
        "kind": "immediate", "opened_ts": when, "opened": "2026-12-07 10:00", "activated_ts": when,
        "entry": 100.0, "stop": 95.0, "target": 110.0, "init_stop": 95.0, "stake": 1000.0,
        "shares": 10.0, "horizon_days": 3, "managed": managed, "fee_usd": fee,
        "snapshot": {"setup": "pullback"}})


def one(owner, trade_id):
    return next(p for p in virtualbook.load(user_id=owner) if p["id"] == trade_id)


# --------------------------------------------------------------------------- the example
def test_the_thousand_dollar_example(owner):
    """docs/accounting.md: $1,000 at $100, sold at the $110 target."""
    row = buy(owner)
    [sold] = virtualbook.mark("ABC", 110.4, et(MON, "11:00"), user_id=owner)
    pnl = costs.booked_pnl(sold)
    assert (row["shares"], sold["exit_price"]) == (10, 110)         # the raw fill, untouched
    assert (pnl.basis, pnl.gross_usd, pnl.fee_usd, pnl.drag_usd) == ("modeled", 100, 5, 1)
    assert pnl.net_usd == pytest.approx(94) and sold["pnl_usd"] == 94 and sold["pnl_pct"] == 9.4
    assert pnl.gross_r == 2 and pnl.net_r == pytest.approx(94 / 50)     # $50 was the first risk


# --------------------------------------------------------------------------- one net everywhere
@pytest.mark.parametrize("entry, stop, target, price, reason", [
    (100.0, 95.0, 110.0, 110.0, "target_hit"),
    (100.0, 95.0, 110.0, 95.0, "stop_hit"),
    (100.0, 95.0, 110.0, 91.37, "stop_hit"),            # gapped through the stop
    (37.41, 36.02, 41.13, 38.27, "manual"),             # fractional shares, odd cents
    (8.13, 7.70, 9.05, 8.15, "eod"),                    # $0.02 a share is more than 0.10%
])
def test_every_path_reports_the_same_net_dollars(owner, entry, stop, target, price, reason):
    row = buy(owner, entry, stop, target)
    sold = virtualbook.close_position(row["id"], price, reason, et(MON, "15:00"), user_id=owner)
    dr.write_due(at(MON, "16:31"), lambda tickers: {})

    # by hand: the fills, one $5 fee, one round trip of spread and slippage
    qty = round(1000 / entry, 4)
    net = (price - entry) * qty - 5 - max(.02, entry * .001) * qty
    cents = pytest.approx(net, abs=.0051)
    in_r = pytest.approx(net / (qty * (entry - stop)), abs=1e-6)

    assert sold["pnl_usd"] == cents == one(owner, row["id"])["pnl_usd"]         # the database
    assert sold["exit_price"] == price
    assert virtualbook.stats(user_id=owner)["totals"]["total_pnl_usd"] == cents  # the book
    [line] = virtualbook.bot_report(virtualbook.load(user_id=owner))["rows"]
    assert line["realized_usd"] == cents == line["gross_usd"] - line["fees_usd"] - line["drag_usd"]
    # as if sold at the same price a moment before
    assert virtualbook.unrealized_usd(row, price) == cents

    day = dr.report(MON, user_id=owner)                                         # the reports
    assert day["totals"]["realized_usd"] == day["totals"]["day_usd"] == cents
    rng = rr.load(MON, TUE, user_id=owner)
    total = rr.measure(rng.rows, rng.ledger)
    assert total["net_usd"] == total["range_usd"] == cents
    assert total["gross_usd"] == pytest.approx((price - entry) * qty, abs=.02)
    assert trade_list.net(rng.rows)["usd"] == cents
    shown = trade_list.table(rng.rows).iloc[0]                                  # the screen
    assert shown["net profit $"] == cents == (
        shown["before costs $"] - shown["fees $"] - shown["execution $"])

    exported = export_trades.build_files(export_trades.collect(owner), "x")     # the exports
    saved = next(csv.DictReader(io.StringIO(exported["bot_history.csv"])))
    assert float(saved["pnl_usd"]) == cents and saved["cost_basis"] == "modeled"
    assert float(saved["gross_usd"]) - float(saved["fee_usd"]) - float(saved["drag_usd"]) == cents
    assert float(saved["net_r"]) == pytest.approx(net / (qty * (entry - stop)), abs=1e-4)
    from stockanalyzer.db.session import get_engine
    asked = trade_query.build(trade_query.fetch_url(str(get_engine().url), None))
    asked.row_factory = sqlite3.Row
    answer = asked.execute("SELECT * FROM closed_trades").fetchone()
    assert answer["pnl_usd"] == cents
    assert answer["gross_usd"] - answer["fee_usd"] - answer["drag_usd"] == cents

    assert replay.trade_r(sold) == in_r                                         # the replay
    assert costs.net_r(entry, stop, (price - entry) / (entry - stop)) == in_r   # setups harness
    priced = algo_economics.price_trade({                                       # the Algo Gate
        "entry": entry, "stop": stop, "target": target, "shares": sold["shares"],
        "raw_exit": sold["exit_price"], "fee_usd": sold["fee_usd"], "why": reason}, costs)
    assert priced["net_usd"] == cents and priced["r"] == in_r
    table = analyze.cost_table(virtualbook.closed_trades(user_id=owner))["bot-GO"]   # algolab
    assert table["booked_usd"] == table["net_usd"] == cents and table["older"] == 0
    assert table["account"]["net"][1000.0] == pytest.approx(net, abs=.01)


def test_a_manual_paper_trade_pays_the_same_costs_as_a_bot(owner):
    rows = [buy(owner, trader=t) for t in ("me", "bot-GO")]
    nets = {virtualbook.close_position(r["id"], 104.0, now=et(MON, "11:00"), user_id=owner)["pnl_usd"]
            for r in rows}
    assert nets == {34.0}                                           # $40 - $5 - $1


# --------------------------------------------------------------------------- never twice
def test_the_old_flat_spread_is_not_taken_off_a_new_fill(owner):
    """A managed trade closed for the weekend used to lose $0.02 inside its exit price."""
    row = buy(owner, managed=True, trader="bot-gap-mgd")
    [sold] = virtualbook.manage("ABC", 102.0, None, None, et(MON, "15:50"), user_id=owner,
                                friday_flat=True)
    assert sold["id"] == row["id"] and sold["close_reason"] == "weekend_flat"
    assert sold["exit_price"] == 102.0 and sold["pnl_usd"] == 14.0  # $20 - $5 - $1


def test_the_days_share_the_costs_and_add_up_once(owner):
    row = buy(owner)
    closes = {MON: {"ABC": 101.0}}
    dr.write_due(at(MON, "16:31"), lambda tickers: closes)
    held = dr.report(MON, user_id=owner)["held"][0]
    # bought: half the fee and half the execution cost
    assert (held["gross_usd"], held["fee_usd"], held["drag_usd"], held["pnl_usd"]) == (10, 2.5, .5, 7)
    assert virtualbook.unrealized_usd(row, 101.0) == 4.0            # sold now, it would pay all
    virtualbook.close_position(row["id"], 104.0, "manual", et(TUE, "11:00"), user_id=owner)
    dr.write_due(at(TUE, "16:31"), lambda tickers: closes)
    days = [dr.report(d, user_id=owner)["totals"] for d in (MON, TUE)]
    assert [d["day_usd"] for d in days] == [7, 27] and sum(d["day_usd"] for d in days) == 34
    assert [d["fees_usd"] for d in days] == [2.5, 2.5] and [d["drag_usd"] for d in days] == [.5, .5]
    assert [d["usd"] for d in rr.daily(rr.load(MON, TUE, user_id=owner))] == [7, 27]


# --------------------------------------------------------------------------- older trades
@pytest.mark.parametrize("fee, net, basis, paid", [(0.0, 40.0, "no costs", "none"),
                                                   (5.0, 35.0, "fee only", "fee only")])
def test_an_older_trade_keeps_the_costs_it_was_opened_with(owner, fee, net, basis, paid):
    """Closed after the change, or long before it: nothing is charged afterwards."""
    old = older(owner, fee=fee)
    sold = virtualbook.close_position(old["id"], 104.0, "manual", et(MON, "15:00"), user_id=owner)
    assert sold["pnl_usd"] == net and "drag_per_share" not in sold["snapshot"]
    pnl = costs.booked_pnl(sold)
    assert (pnl.basis, pnl.gross_usd, pnl.fee_usd, pnl.drag_usd, pnl.net_usd) == (basis, 40, fee, None, net)
    rng = rr.load(MON, MON, user_id=owner)
    total = rr.measure(rng.rows, rng.ledger)
    assert (total["net_usd"], total["gross_usd"], total["fees_usd"], total["drag_usd"]) == (net, 40, fee, 0)
    assert total["drag_unknown"] == 1                               # unknown, and says so
    line = trade_list.table(rng.rows).iloc[0]
    assert pd.isna(line["execution $"]) and line["costs in net"] == paid
    [row] = export_trades.collect(owner)["bot_history"]
    assert (row["pnl_usd"], row["drag_usd"], row["cost_basis"]) == (net, None, basis)
    assert virtualbook.unrealized_usd({**old, "status": "open"}, 104.0) == net


def test_older_and_newer_trades_compare_only_under_a_normalized_label(owner):
    """The same fills three times: booked at $40, $35 and $34, normalized at $34 each."""
    for fee, ticker in ((0.0, "OLA"), (5.0, "OLB")):
        old = older(owner, fee=fee, ticker=ticker)
        virtualbook.close_position(old["id"], 104.0, "manual", et(MON, "15:00"), user_id=owner)
    new = buy(owner)
    virtualbook.close_position(new["id"], 104.0, "manual", et(MON, "15:00"), user_id=owner)
    before = virtualbook.load(user_id=owner)
    assert sorted(p["pnl_usd"] for p in before) == [34, 35, 40]
    again = [costs.normalized_pnl(p) for p in before]
    assert [p.net_usd for p in again] == pytest.approx([34, 34, 34])
    assert {p.basis for p in again} == {"normalized"}
    row = analyze.cost_table(before)["bot-GO"]
    assert (row["booked_usd"], row["net_usd"], row["older"]) == (109, 102, 2)
    assert virtualbook.load(user_id=owner) == before                # comparing books nothing


def test_a_spread_inside_an_older_exit_is_restored_before_it_is_normalized(owner):
    old = older(owner, fee=5.0, managed=True, trader="bot-gap-mgd")
    [sold] = virtualbook.manage("OLD", 102.0, None, None, et(MON, "15:50"), user_id=owner,
                                friday_flat=True)
    assert sold["id"] == old["id"] and (sold["exit_price"], sold["pnl_usd"]) == (101.98, 14.8)
    assert costs.booked_pnl(sold).net_usd == 14.8
    again = costs.normalized_pnl(sold)
    assert again.gross_usd == pytest.approx(20) and again.net_usd == pytest.approx(14)
    # an older managed trade that hit its stop never had the spread taken off
    stopped = {**sold, "close_reason": "stop_hit", "exit_price": 95.0}
    assert costs.normalized_pnl(stopped).gross_usd == pytest.approx(-50)


def test_a_report_saved_before_execution_costs_still_reads(owner):
    saved = pd.DataFrame([{"id": "a", "ticker": "OLD", "bot": "bot-GO", "setup": "x", "pnl_usd": 35.0,
                           "pnl_pct": 3.5, "stake": 1000.0, "fee_usd": 5.0, "opened": "2026-12-07 10:00",
                           "closed": "2026-12-07 15:00", "entry": 100.0, "price": 104.0, "reason": "manual"}])
    line = trade_list.net(saved)
    assert (line["usd"], line["fees"], line["drag"], line["older"]) == (35, 5, 0, 1)
    assert pd.isna(trade_list.table(saved).iloc[0]["execution $"])


# --------------------------------------------------------------------------- broker executions
def fill(side, qty, price, commission, ts):
    return Fill(f"o{ts}", "ABC", side, qty, price, commission, ts, f"x{ts}")


def test_actual_fills_pay_their_commissions_and_no_modeled_drag():
    actual = router.realized([fill("buy", 10, 100.03, 1.0, 1), fill("sell", 10, 103.96, 1.02, 2)])
    assert actual.basis == "actual" and actual.drag_usd == 0        # the spread is in the prices
    assert actual.gross_usd == pytest.approx(39.3) and actual.fee_usd == pytest.approx(2.02)
    assert actual.net_usd == pytest.approx(39.3 - 2.02)
    paper = 40 - 5 - 1                                              # the same idea, modeled
    assert actual.net_usd != pytest.approx(paper)


def test_partial_fills_add_up_to_the_whole_order():
    whole = router.realized([fill("buy", 10, 100.0, 2.5, 1), fill("sell", 10, 104.0, 2.5, 2)])
    parts = [fill("buy", 6, 100.0, 1.5, 1), fill("buy", 4, 100.0, 1.0, 2),
             fill("sell", 3, 104.0, .75, 3), fill("sell", 7, 104.0, 1.75, 4)]
    pieces = router.realized(parts)
    for key in ("gross_usd", "fee_usd", "net_usd"):
        assert getattr(pieces, key) == pytest.approx(getattr(whole, key))
    assert whole.net_usd == pytest.approx(35)
    # still holding 7: only the 3 sold shares, with their share of what buying cost
    some = router.realized(parts[:3])
    assert (some.gross_usd, some.fee_usd, some.net_usd) == pytest.approx((12, .75 + .75, 10.5))
    assert router.realized_today(parts) == pytest.approx(pieces.net_usd)


# --------------------------------------------------------------------------- the pure functions
def test_cancelled_orders_have_no_result(owner):
    row = buy(owner, kind="breakout_wait", trigger=101.0)
    gone = virtualbook.close_position(row["id"], 0, user_id=owner)
    assert costs.booked_pnl(gone) is None and costs.normalized_pnl(gone) is None
    [saved] = export_trades.collect(owner)["bot_history"]
    assert saved["gross_usd"] is None and saved["cost_basis"] is None
    json.dumps(saved)


def test_the_fixed_stake_view_is_after_drag_and_fee():
    view = costs.account_view([(4.0, .1), (-5.0, .1)])
    assert view["avg_gross_pct"] == pytest.approx(-.5) and view["avg_drag_pct"] == pytest.approx(.1)
    assert view["net"][1000.0] == pytest.approx((34 - 56) / 2)      # two $1,000 trades, booked
    assert costs.account_view([])["n"] == 0


# --------------------------------------------------------------------------- what a row keeps
def test_a_trade_keeps_everything_needed_to_price_it_again(owner):
    from stockanalyzer.version import release
    row = one(owner, buy(owner, trader="rev-strong-vol")["id"])
    snap = row["snapshot"]
    assert (snap["side"], snap["execution_version"], snap["costs_in_fill"]) == ("long", 2, False)
    assert snap["fee_schedule"] == {"per_order": 2.5, "round_trip": 5.0}
    assert snap["based_on"] == "rev-strong-touch" and row["release"] == release()
    assert row["init_stop"] == snap["initial_stop"] == 95 and row["cohort_id"]
    assert row["shares"] * row["entry"] == pytest.approx(row["stake"], abs=0.01)
    assert one(owner, buy(owner, ticker="DEF")["id"])["snapshot"]["based_on"] is None
    old = one(owner, older(owner, fee=0)["id"])
    assert "fee_schedule" not in old["snapshot"]                    # nothing is invented for it


@pytest.mark.parametrize("stake", [1000.0, 2000.0])
def test_a_double_stake_doubles_everything_but_the_fee(owner, stake):
    buy(owner, stake=stake)
    [sold] = virtualbook.mark("ABC", 110.0, et(MON, "11:00"), user_id=owner)
    pnl = costs.booked_pnl(sold)
    k = stake / 1000
    assert (pnl.gross_usd, pnl.fee_usd, pnl.drag_usd) == (100 * k, 5, k)
    assert sold["pnl_usd"] == 99 * k - 5
    assert pnl.net_r == pytest.approx((99 * k - 5) / (50 * k))


def test_r_and_dollars_always_agree_on_the_sign(owner):
    """Around the point where the costs eat the move, where rounding could flip one of them."""
    for n, price in enumerate([*(100.40 + 0.01 * k for k in range(40)), 95.0, 110.0]):
        row = buy(owner, ticker=f"T{n}", when=et(MON, "10:00"))
        sold = virtualbook.close_position(row["id"], price, "manual", now=et(MON, "11:00"),
                                          user_id=owner)
        pnl = costs.booked_pnl(sold)
        assert (pnl.net_r > 0) == (pnl.net_usd > 0) == (replay.trade_r(sold) > 0), price
        assert sold["pnl_usd"] == round(pnl.net_usd, 2)


def test_breakeven_recovers_the_costs_only_when_it_fills_there(owner):
    from stockanalyzer import manage
    old_rule = buy(owner, ticker="OLD1")                            # "+$0.02 can't lose"
    sold = virtualbook.close_position(old_rule["id"], 100.02, "stop_hit", user_id=owner)
    assert sold["pnl_usd"] == pytest.approx(0.20 - 5 - 1)           # it loses the fee and the drag
    level = manage.breakeven_stop(100.0, 10, 5.0)
    assert level == 100.6 and round(level, 2) == level              # a valid tick, rounded up
    for ticker, fill, loses in (("AT", level, False), ("SLIP", level - 0.05, True), ("GAP", 97.0, True)):
        row = buy(owner, ticker=ticker)
        sold = virtualbook.close_position(row["id"], fill, "stop_hit", user_id=owner)
        assert (sold["pnl_usd"] < 0) == loses, ticker


def test_the_entry_check_uses_the_shares_that_can_be_bought():
    assert costs.entry_check(700_000, 690_000, 740_000, 1000).ok
    assert not costs.entry_check(700_000, 690_000, 740_000, 30).ok          # rounds to 0 shares
    check = costs.entry_check(333.33, 320, 360, 1000)
    assert check.net_target == pytest.approx(round(1000 / 333.33, 4) * (360 - 333.33 - .33333) - 5)


def test_a_row_without_costs_is_counted_and_certifies_nothing():
    good = dict(trader="A", net_usd=9.0, stress_usd=8.0, r=1.0)
    days = [f"2026-11-{d:02d}" for d in range(2, 28)] + [f"2026-12-{d:02d}" for d in range(1, 29)]
    base = {("X", d): {"trades": [dict(good)]} for d in days}
    change = {k: {"trades": [dict(good, net_usd=11.0 + 2 * (i % 2))]} for i, k in enumerate(base)}
    assert algo_economics.evidence(base, change)["A"]["edge"] == "positive"
    change[("X", days[0])] = {"trades": [dict(trader="A", r=None), dict(trader="B", r=None)]}
    out = algo_economics.evidence(base, change)
    assert out["A"]["uncosted"] == out["B"]["uncosted"] == 1
    assert out["A"]["edge"] == out["A"]["change"] == "uncosted rows"
    assert out["B"]["edge"] == "uncosted rows"                      # a bot with nothing else shows too
    assert "A 1, B 1" in "\n".join(algo_economics.table(out))
