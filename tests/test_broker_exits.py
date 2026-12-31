"""Shares the router holds must always be guarded by a working stop, being sold, or reported as
an emergency. Every test breaks the exit at another step, against a simulated account that keeps
a real ledger. No network."""
from __future__ import annotations

from dataclasses import replace

import pytest

from stockanalyzer.brokers import ledger
from stockanalyzer.brokers.base import (BrokerUnavailable, Fill, OrderRejected, OrderRequest,
                                        Position)
from stockanalyzer.brokers.router import day_loss, entry_id, exit_id
from stockanalyzer.brokers.sim import SimBroker
from stockanalyzer.data.schedule import settles
from tests.test_broker_ledger import KEY, NOW, account, client, trade

T = trade()


class Fragile(SimBroker):
    """Fails on purpose: ``refuse`` / ``lose`` / ``arrive`` hold (call, order type) pairs. A
    refused order is rejected, a lost one never gets there, an arriving one gets there but the
    answer does not come back."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.refuse, self.lose, self.arrive, self.before = set(), set(), set(), {}

    def _broken(self, call, kind, act):
        self.before.pop((call, kind), lambda: None)()
        if (call, kind) in self.refuse:
            raise OrderRejected("no")
        if (call, kind) in self.lose:
            raise BrokerUnavailable("connection lost")
        out = act()
        if (call, kind) in self.arrive:
            raise BrokerUnavailable("connection lost after sending")
        return out

    def place(self, req):
        return self._broken("place", req.type, lambda: super(Fragile, self).place(req))

    def cancel(self, cid):
        kind = self._orders[cid].req.type
        return self._broken("cancel", kind, lambda: super(Fragile, self).cancel(cid))

    def modify_stop(self, cid, price):
        return self._broken("modify", "stop", lambda: super(Fragile, self).modify_stop(cid, price))


def opened(**kw):
    broker = account(cls=Fragile, **kw)
    assert client(broker).on_open(T).action == "placed"
    return broker


def guard(broker):
    """(shares held, shares guarded by a working stop, shares being sold)."""
    orders = [o for o in broker.open_orders() if o.side == "sell" and o.active]
    return (sum(p.qty for p in broker.positions()),
            sum(o.qty - o.filled_qty for o in orders if o.type == "stop"),
            sum(o.qty - o.filled_qty for o in orders if o.type == "market"))


def owed():
    with ledger.account_lock(KEY) as book:
        return [(r["kind"], r["state"]) for r in book.unfinished_exits()]


def test_a_refused_sale_gets_its_stop_back_and_is_finished_later(book_db):
    """The audited failure: both legs were cancelled, the sale was refused, and ten shares were
    held with no order at all."""
    broker = opened()
    broker.refuse.add(("place", "market"))
    out = client(broker).on_close(T)
    assert out.action == "failed" and "A stop at 29.0 still protects 10 sh" in out.reason
    assert guard(broker) == (10, 10, 0) and owed() == [("exit", "protected")]
    blocked = client(broker).on_open(trade("t2", "BBB"))
    assert blocked.reason == "an earlier exit or stop move is not finished"

    broker.refuse.clear()
    (done,) = client(broker).recover()                          # also from a restarted client
    assert (done.action, done.reason) == ("closed", "sold 10 sh")
    assert guard(broker) == (0, 0, 0) and broker.open_orders() == [] and owed() == []
    assert client(broker).recover() == []
    assert client(broker).on_close(T).action == "closed"
    assert sum(f.qty for f in broker.fills(0) if f.side == "sell") == 10


@pytest.mark.parametrize("broken", [("cancel", "limit"), ("cancel", "stop")])
@pytest.mark.parametrize("how", ["refuse", "lose", "arrive"])
def test_a_failure_at_either_cancel_leaves_the_shares_guarded(book_db, broken, how):
    broker = opened()
    getattr(broker, how).add(broken)
    assert client(broker).on_close(T).action == "failed"
    assert guard(broker) == (10, 10, 0) and owed() == [("exit", "protected")]
    getattr(broker, how).clear()
    assert client(broker).recover()[0].action == "closed"
    assert guard(broker) == (0, 0, 0) and broker.open_orders() == []


def test_a_sale_that_arrived_without_an_answer_is_not_sent_twice(book_db):
    broker = opened()
    broker.arrive.add(("place", "market"))
    assert client(broker).on_close(T).action == "closed"
    assert [f.qty for f in broker.fills(0) if f.side == "sell"] == [10] and owed() == []


def test_no_stop_can_be_placed_either_is_an_emergency_until_it_works(book_db, caplog):
    broker = opened()
    broker.lose |= {("place", "market"), ("place", "stop")}
    out = client(broker).on_close(T)
    assert out.action == "emergency" and "AAA may be held without a stop" in out.reason
    assert guard(broker) == (10, 0, 0) and owed() == [("exit", "emergency")]
    assert any(r.levelname == "CRITICAL" for r in caplog.records)
    assert client(broker).on_open(trade("t2", "BBB")).action == "skipped"
    broker.lose = {("place", "market")}                         # only the stop works again
    assert client(broker).recover()[0].action == "failed"
    assert guard(broker) == (10, 10, 0) and owed() == [("exit", "protected")]
    broker.lose.clear()
    assert client(broker).recover()[0].action == "closed"
    assert guard(broker) == (0, 0, 0)


def test_entry_disappearing_after_stop_cancel_is_never_proof_of_a_sale(book_db, monkeypatch):
    """Neither the entry nor its execution can be read, so nobody knows what is left."""
    broker = opened()
    read, fills = broker.get_order, broker.fills

    def hide_entry():
        monkeypatch.setattr(broker, "get_order", lambda cid: None if cid == entry_id(T["id"]) else read(cid))
        monkeypatch.setattr(broker, "fills", lambda since: [])

    broker.before[("cancel", "stop")] = hide_entry
    out = client(broker).on_close(T)
    assert guard(broker) == (10, 0, 0)
    assert out.action == "emergency" and owed() == [("exit", "emergency")]
    assert client(broker).recover()[0].action == "emergency"
    assert client(broker).on_open(trade("t2", "BBB")).action == "skipped"
    monkeypatch.setattr(broker, "fills", fills)                 # the execution is enough
    assert client(broker).recover()[0].action == "closed"
    assert guard(broker) == (0, 0, 0) and not owed()


def unlisted(broker, monkeypatch, *ids):
    read = broker.get_order
    monkeypatch.setattr(broker, "get_order", lambda cid: None if cid in ids else read(cid))


@pytest.mark.parametrize("fills_today", [True, False])
def test_a_share_held_overnight_can_be_sold_the_next_day(book_db, monkeypatch, fills_today):
    """IBKR lists finished orders and executions of today only. The first close of an older
    trade answered "never placed" and forgot the exit. The ledger knows the purchase."""
    broker = opened()
    assert client(broker).recover() == []                       # any cycle records the purchase
    unlisted(broker, monkeypatch, entry_id(T["id"]))
    if not fills_today:
        monkeypatch.setattr(broker, "fills", lambda since: [])
    out = client(broker).on_stop_moved({**T, "stop": 29.6})
    assert out.action == "modified" and guard(broker) == (10, 10, 0)
    assert client(broker).on_close(T).action == "closed"
    assert guard(broker) == (0, 0, 0) and broker.open_orders() == [] and not owed()


def test_an_unlisted_entry_without_a_recorded_purchase_is_an_emergency(book_db, monkeypatch):
    broker = opened()
    unlisted(broker, monkeypatch, entry_id(T["id"]))
    monkeypatch.setattr(broker, "fills", lambda since: [])
    assert client(broker).on_stop_moved({**T, "stop": 29.6}).action == "emergency"
    assert client(broker).on_close(T).action == "emergency"
    assert guard(broker) == (10, 10, 0) and owed() == [("exit", "emergency")]


def test_an_exit_asked_for_while_offline_is_still_owed(book_db, monkeypatch):
    broker = opened()
    router = client(broker)
    assert router.recover() == []                               # the account is known
    with monkeypatch.context() as m:
        def offline(cid):
            raise BrokerUnavailable("offline")
        m.setattr(broker, "get_order", offline)
        assert router.on_close(T).action == "failed"
        assert owed() == [("exit", "asked")] and guard(broker) == (10, 10, 0)
    assert client(broker).recover()[0].action == "closed"
    assert guard(broker) == (0, 0, 0) and not owed()


def test_a_trade_that_never_reached_the_broker_leaves_nothing_owed(book_db):
    broker = account(cls=Fragile)
    for _ in range(2):
        assert client(broker).on_close(T).reason == "trade was never placed at the broker"
        assert owed() == []
    assert client(broker).on_open(T).action == "placed"


def test_shares_are_never_sold_while_the_old_stop_may_still_work(book_db, monkeypatch):
    """The stop's cancel gets lost and the stop is no longer listed. Selling now would leave
    a stop for shares the account no longer has."""
    broker = opened()
    stop = entry_id(T["id"]) + "-stop"
    cancel = broker.cancel

    def lost(cid):
        if cid == stop:
            unlisted(broker, monkeypatch, stop)
        else:
            cancel(cid)
    monkeypatch.setattr(broker, "cancel", lost)
    assert client(broker).on_close(T).action == "emergency"
    assert client(broker).recover()[0].action == "emergency"    # it still shows as an open order
    assert guard(broker) == (10, 10, 0) and [f.side for f in broker.fills(0)] == ["buy"]


def test_an_old_trade_is_not_bought_again_when_its_entry_is_no_longer_listed(book_db, monkeypatch):
    broker = opened()
    assert client(broker).on_close(T).action == "closed"
    unlisted(broker, monkeypatch, entry_id(T["id"]))
    assert client(broker).on_open(T).reason == "entry already submitted"


def test_missing_entry_cannot_clear_an_unfinished_stop_move(book_db, monkeypatch):
    broker = opened()
    broker.refuse.add(("modify", "stop"))
    assert client(broker).on_stop_moved({**T, "stop": 29.6}).action == "failed"
    read = broker.get_order
    with monkeypatch.context() as m:
        m.setattr(broker, "get_order", lambda cid: None if cid == entry_id(T["id"]) else read(cid))
        m.setattr(broker, "fills", lambda since: [])
        assert client(broker).recover()[0].action == "emergency"
        assert owed() == [("stop", "emergency")]
    broker.refuse.clear()
    assert client(broker).recover()[0].action == "modified"
    assert not owed()


def test_a_crash_between_the_cancels_and_the_sale_is_found_after_a_restart(book_db):
    broker = opened()

    def crash():
        raise KeyboardInterrupt
    broker.before[("place", "market")] = crash
    with pytest.raises(KeyboardInterrupt):
        client(broker).on_close(T)
    assert guard(broker) == (10, 0, 0) and owed() == [("exit", "started")]
    assert client(broker).recover()[0].action == "closed"
    assert guard(broker) == (0, 0, 0)


@pytest.mark.parametrize("leg", ["limit", "stop"])
@pytest.mark.parametrize("price", [28.9, 32.1])
def test_a_leg_that_fills_during_the_cancel_is_not_sold_again(book_db, leg, price):
    broker = opened()
    broker.before[("cancel", leg)] = lambda: broker.set_price("AAA", price)
    first = client(broker).on_close(T)
    if first.action != "closed":                                # its cancel found nothing open
        first = client(broker).recover()[0]
    assert first.action == "closed"
    assert sum(f.qty for f in broker.fills(0) if f.side == "sell") == 10
    assert broker.positions() == broker.open_orders() == []


def test_a_position_that_does_not_match_keeps_its_stop(book_db):
    broker = opened()
    broker._positions["AAA"] = (4, 30.0)                        # six were sold somewhere else
    out = client(broker).on_close(T)
    assert out.reason == "position mismatch, reconcile before selling"
    assert [o.type for o in broker.open_orders()] == ["stop", "limit"]
    assert owed() == [("exit", "started")]


def test_attempts_are_limited_and_the_stop_stays(book_db):
    broker = opened()
    broker.refuse.add(("place", "market"))
    results = [client(broker).on_close(T)] + [client(broker).recover()[0] for _ in range(8)]
    assert {r.action for r in results} == {"failed"} and "attempts failed" in results[-1].reason
    assert guard(broker) == (10, 10, 0)
    assert max(len(cid) for cid in broker._orders) <= 48
    sent = len(broker._orders)
    client(broker).recover()
    assert len(broker._orders) == sent


def test_the_kill_switch_reports_an_unfinished_exit_but_sends_nothing(book_db):
    broker = opened()
    broker.refuse.add(("place", "market"))
    client(broker).on_close(T)
    broker.refuse.clear()
    off = client(broker)
    off.settings = replace(off.settings, enabled=False)
    assert off.recover()[0].action == "emergency" and guard(broker) == (10, 10, 0)


def test_an_exit_owed_while_the_entry_is_unconfirmed(book_db):
    from tests.test_broker_ledger import Unreachable
    broker = account(cls=Unreachable)
    client(broker).on_open(T)
    out = client(broker).on_close(T)
    assert out.action == "failed" and "still unconfirmed" in out.reason


# --------------------------------------------------------------------------- moving the stop
@pytest.mark.parametrize("how, price", [("refuse", 29.0), ("lose", 29.0), ("arrive", 29.6)])
def test_a_failed_stop_move_is_retried(book_db, how, price):
    broker = opened()
    getattr(broker, how).add(("modify", "stop"))
    out = client(broker).on_stop_moved({**T, "stop": 29.6})
    assert out.action == "failed" and f"stop at {price}" in out.reason
    assert guard(broker) == (10, 10, 0) and owed() == [("stop", "protected")]
    getattr(broker, how).clear()
    assert client(broker).recover()[0].action == "modified"
    assert broker.get_order("sa-t1-stop").stop_price == 29.6 and owed() == []


def test_a_missing_stop_is_replaced_when_the_stop_moves(book_db):
    broker = opened()
    broker._orders["sa-t1-stop"].state = broker.get_order("sa-t1").state.CANCELLED
    out = client(broker).on_stop_moved({**T, "stop": 29.6})
    assert "stop at 29.6 still protects" in out.reason and guard(broker) == (10, 10, 0)
    assert client(broker).recover()[0].action == "modified"


def test_an_entry_that_was_already_stopped_out_is_confirmed(book_db):
    """It filled and its stop sold it before the next look: nothing is held, nothing is open."""
    from tests.test_broker_ledger import Unreachable, pending
    broker = account(cls=Unreachable)
    broker.arrives = True
    client(broker).on_open(T)
    broker.down = False
    broker.set_price("AAA", 28.9)
    assert client(broker, daily_loss_limit_usd=100).on_open(trade("t2", "BBB")).action == "placed"
    assert pending() is None


# --------------------------------------------------------------------------- the loss budget
def test_a_loss_already_in_the_price_is_not_counted_twice(book_db, owner):
    """Two equal orders risk $15.30 each. Marked half way to its stop, the first one still
    costs the same at the stop, so a $34 day has room for both."""
    broker = account(cash=5000.0)
    kw = dict(user_id=owner, daily_loss_limit_usd=34)
    assert client(broker, **kw).on_open(T).action == "placed"
    broker.set_price("AAA", 29.5)
    assert client(broker, **kw).on_open(trade("t2", "BBB")).action == "placed"
    assert client(broker, **{**kw, "daily_loss_limit_usd": 30}).on_open(
        trade("t3", "INV")).reason.startswith("daily loss limit")


def lot(qty=10, price=30.0, ts=NOW - 60, side="buy", **kw):
    return Fill("a", "AAA", side, qty, price, 2.5, ts, f"{side}{ts}{price}", **kw)


@pytest.mark.parametrize("mark, now, worst", [
    (30.0, -2.5, -15.145),           # the paid fee; the stop, both fees and the exit's drag
    (29.5, -7.5, -15.145),           # half way there: the same loss at the stop
    (28.0, -22.5, -25.14),           # already below the stop: from the current price
    (33.0, 0.0, -15.145),            # a gain is not spent
])
def test_the_day_is_measured_once(mark, now, worst):
    out = day_loss([lot()], [Position("AAA", 10, 30.0, mark)], {"AAA": 29.0}, NOW - 3600)
    assert (out.realized, round(out.open_now, 3), round(out.open_worst, 3)) == (0, now, worst)


def test_an_overnight_share_is_measured_from_the_previous_close():
    night = lot(price=20.0, ts=NOW - 86_400)
    held = [Position("AAA", 10, 20.0, 29.0)]
    with pytest.raises(ValueError, match="no previous close for AAA"):
        day_loss([night], held, {"AAA": 28.0}, NOW - 3600)
    out = day_loss([night], held, {"AAA": 28.0}, NOW - 3600, lambda s: 30.0)
    assert out.open_now == pytest.approx(-10)                   # a gain overall, a loss today
    sold = day_loss([night, lot(price=29.0, side="sell")], [], {}, NOW - 3600, lambda s: 30.0)
    assert sold.realized == pytest.approx(-12.5)


def test_a_position_without_a_price_stops_new_entries(book_db, owner):
    broker = opened()
    broker._prices.pop("AAA")
    out = client(broker, owner).on_open(trade("t2", "BBB"))
    assert out.action == "failed" and "no current price for the held AAA" in out.reason


def test_a_gap_through_the_stop_is_an_explicit_setting(book_db):
    out = day_loss([lot()], [Position("AAA", 10, 30.0, 30.0)], {"AAA": 29.0}, NOW - 3600,
                   gap_stress=0.1)
    assert out.open_worst == pytest.approx(-44.13, abs=0.01)
    assert client(account(), daily_loss_limit_usd=30, gap_stress=0.1).on_open(
        T).reason.startswith("daily loss limit including")


# --------------------------------------------------------------------------- cash
def test_a_round_trip_made_while_offline_is_noticed_and_explained(book_db):
    broker = account()
    client(broker).on_open(trade(target=31.0))                  # not worth it: nothing happens
    assert client(broker).on_open(trade("t0", quote_age=None)).action == "skipped"
    with ledger.account_lock(KEY) as book:
        ledger.check_cash(book, 1000.0, [])
    broker.cash -= 12.0                                         # bought and sold elsewhere
    out = client(broker).on_open(T)
    assert out.action == "failed" and "disagree by -12.00 USD" in out.reason
    with ledger.account_lock(KEY) as book:
        assert ledger.record_cash(book, "x", NOW - 60, -12.0, "explained")
        assert not ledger.record_cash(book, "x", NOW - 60, -12.0, "explained")
    assert client(broker).on_open(T).action == "placed"


def test_money_from_todays_sale_cannot_buy_today(book_db):
    broker = account(cash=310.0)
    broker.place(OrderRequest("a", "BBB", "buy", 10))
    broker.place(OrderRequest("b", "BBB", "sell", 10))
    out = client(broker).on_open(T)
    assert "needs 302.50, settled cash 7.50" in out.reason
    assert broker.account().cash == 305


def test_settlement_waits_for_a_bank_day():
    import pandas as pd

    def after(when):
        ts = pd.Timestamp(when, tz="America/New_York").timestamp()
        return f"{pd.Timestamp(settles(ts), unit='s', tz='UTC').tz_convert('America/New_York'):%Y-%m-%d %H:%M}"
    assert after("2026-12-29 11:00") == "2026-12-30 00:00"
    assert after("2026-01-16 15:55") == "2026-01-20 00:00"      # Friday before a market holiday
    assert after("2026-10-09 15:55") == "2026-10-13 00:00"      # Columbus Day: open, no banks


# --------------------------------------------------------------------------- corrections, splits
def test_a_numbered_correction_replaces_the_report_it_corrects(book_db):
    old, new = (Fill("a", "AAA", "buy", 10, p, 2.5, 1.0, f"0000e.6a.01.0{n}")
                for n, p in ((1, 30.0), (2, 29.9)))
    held = [Position("AAA", 10, 30.0)]
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [old], held)
        assert ledger.reconcile(book, [old, new], held) == [new]
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [old], held) == [new]     # the old report comes again


def test_a_split_keeps_the_cost_and_multiplies_the_shares(book_db):
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [lot(qty=5, ts=1.0)], [Position("AAA", 5, 30.0)])
        assert ledger.record_split(book, "s", "aaa", 2.0, 3.0)
        with pytest.raises(ValueError, match="disagree"):
            ledger.reconcile(book, [], [Position("AAA", 5, 30.0)])
        (fill,) = ledger.reconcile(book, [], [Position("AAA", 15, 10.0)])
    assert (fill.qty, fill.price, fill.commission) == (15, 10.0, 2.5)


STATEMENT = """<FlexQueryResponse><FlexStatements count="1"><FlexStatement accountId="SIM"><Trades>
<Trade assetCategory="STK" currency="USD" symbol="AAA" buySell="BUY" quantity="10" tradePrice="30"
 ibCommission="-2.5" ibCommissionCurrency="USD" ibExecID="e.01" orderReference="sa-9" ibOrderID="1"
 dateTime="20261123;103000" levelOfDetail="EXECUTION"/>
<Trade assetCategory="STK" currency="USD" symbol="AAA" buySell="SELL" quantity="-10" tradePrice="29"
 ibCommission="-2.5" ibCommissionCurrency="USD" ibExecID="f.01" orderReference="" ibOrderID="2"
 dateTime="2026-11-23 11:30:00" levelOfDetail="EXECUTION"/>
<Trade assetCategory="CASH" currency="ILS" symbol="USD.ILS" buySell="BUY" quantity="500"
 proceeds="-1800" ibExecID="g.01" dateTime="20261123;120000" levelOfDetail="EXECUTION"/>
</Trades><CashTransactions><CashTransaction currency="USD" amount="-1.5" type="Other Fees"
 transactionID="7" dateTime="20261123"/></CashTransactions>
<CorporateActions><CorporateAction symbol="BBB" transactionID="8" dateTime="20261123;202500"
 actionDescription="BBB(US0) SPLIT 1 FOR 4 (BBB)"/></CorporateActions>
</FlexStatement></FlexStatements></FlexQueryResponse>"""


def test_a_statement_fills_in_a_day_offline(book_db, tmp_path, monkeypatch, capsys):
    from stockanalyzer.brokers import __main__ as cli
    monkeypatch.setenv("BROKER", "ibkr")
    monkeypatch.setenv("BROKER_MODE", "paper")
    with ledger.account_lock(KEY) as book:
        ledger.check_cash(book, 1000.0, [])
    path = tmp_path / "flex.xml"
    path.write_text(STATEMENT)
    assert cli.main(["import-statement", str(path)]) == 0
    assert "2 executions, 1 splits, 2 cash" in capsys.readouterr().out
    cli.main(["import-statement", str(path)])
    assert "0 executions, 0 splits, 0 cash" in capsys.readouterr().out
    with ledger.account_lock(KEY) as book:
        fills = ledger.reconcile(book, [], [])
        assert [(f.client_order_id, f.side, f.commission) for f in fills] == [
            ("sa-9", "buy", 2.5), ("statement-2", "sell", 2.5)]
        ledger.check_cash(book, 1000.0 - 15 + 500 - 1.5, fills)
        assert book.events()[-1]["ratio"] == 0.25


def test_an_order_that_never_arrived_can_be_released_by_the_owner(book_db, monkeypatch):
    from stockanalyzer.brokers import __main__ as cli
    monkeypatch.setenv("BROKER", "ibkr")
    with ledger.account_lock(KEY) as book:
        ledger.reserve(book, entry_id("t1"))
    assert cli.main(["release-order", "sa-other", "--account", "SIM"]) == 1
    assert cli.main(["release-order", "sa-t1", "--account", "SIM"]) == 0
    with ledger.account_lock(KEY) as book:
        assert book.pending is None
    assert exit_id("t1", 3) == "sa-t1-exit-3"
