"""The broker ledger and the router's kill switches, against a simulated account that is
treated like a real one (any broker not called ``sim`` keeps a ledger). No network."""
from __future__ import annotations

import contextlib
import threading
from dataclasses import replace
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from stockanalyzer import costs, etf_links
from stockanalyzer.brokers import ledger, router
from stockanalyzer.brokers.base import (BracketRequest, BrokerUnavailable, Fill, OrderRequest,
                                        Position, leg_id)
from stockanalyzer.brokers.config import RouterSettings
from stockanalyzer.brokers.router import Router, entry_id
from stockanalyzer.brokers.sim import SimBroker
from stockanalyzer.db.session import transaction_scope

NOW = pd.Timestamp("2026-11-24 10:30", tz="America/New_York").timestamp()
KEY = "ibkr/paper/SIM"


def trade(id="t1", ticker="AAA", quote_age=5, **kw):
    snapshot = {"quote_ts": None if quote_age is None else NOW - quote_age}
    return {"id": id, "ticker": ticker, "trader": "bot", "status": "open", "entry": 30.0,
            "stop": 29.0, "target": 32.0, "stake": 1000.0, "snapshot": snapshot, **kw}


def account(cash=1000.0, price=30.0, commission=2.5, cls=SimBroker, **kw):
    broker = cls(cash=cash, clock=lambda: NOW, name="ibkr", commission_per_order=commission, **kw)
    for ticker in ("AAA", "BBB", "INV", "NEW"):
        broker.set_price(ticker, price)
    return broker


def client(broker, user_id=None, **limits):
    for ticker in ("AAA", "BBB", "INV") if user_id else ():
        etf_links.ensure(ticker, user_id=user_id)       # verified, as tracking them does
    limits = {"max_order_usd": 300.0, "daily_loss_limit_usd": 100.0, **limits}
    return Router(broker, RouterSettings(enabled=True, traders=frozenset({"bot"}), **limits),
                  clock=lambda: NOW, user_id=user_id)


def pending(account=KEY):
    with ledger.account_lock(account) as book:
        return book.pending


# --------------------------------------------------------------------------- the normal path
def test_a_confirmed_order_leaves_nothing_in_doubt(book_db):
    broker = account()
    assert client(broker).on_open(trade()).action == "placed"
    assert pending() is None
    again = client(broker).on_open(trade())                     # a restarted client, same trade
    assert (again.action, again.reason) == ("skipped", "entry already submitted")
    assert [f.qty for f in broker.fills(0)] == [10]


def test_history_from_before_the_restart_still_counts(book_db, owner):
    """IBKR lists only today's executions. The ledger keeps yesterday's buy, so today's sale
    has a cost, and the loss it made counts."""
    buy = Fill("a", "AAA", "buy", 10, 30.0, 2.5, NOW - 86_400, "one")
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [buy], [Position("AAA", 10, 30.0)])
    broker = account()
    broker._fills.append(Fill("a", "AAA", "sell", 10, 20.0, 2.5, NOW - 60, "two"))
    out = client(broker, daily_loss_limit_usd=100).on_open(trade(ticker="BBB"))
    assert out.reason == "daily loss limit hit (-105.00 USD)"


# --------------------------------------------------------------------------- what the broker says
def test_a_late_commission_completes_its_fill(book_db):
    first = Fill("a", "AAA", "buy", 10, 30.0, None, 1.0, "one")
    held = [Position("AAA", 10, 30.0)]
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [first], held)
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [replace(first, commission=0.37)], held)[0].commission == 0.37
        # after a reconnect it is reported without the commission again: the known one stays
        assert ledger.reconcile(book, [first], held)[0].commission == 0.37
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [], held)[0].commission == 0.37
        with pytest.raises(ValueError, match="correction"):
            ledger.reconcile(book, [replace(first, commission=0.99)], held)


BOUGHT = Fill("a", "AAA", "buy", 10, 30.0, 0.0, 1.0, "one")
HELD = [Position("AAA", 10, 30.0)]


def correct(book, was=0.0, commission=2.5, execution_id="one", positions=HELD, note="statement of 12-30"):
    return ledger.correct_commission(book, execution_id, was=was, commission=commission,
                                     positions=positions, ts=5.0, note=note)


def test_a_known_commission_changes_only_when_a_person_corrects_it(book_db):
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [BOUGHT], HELD)
    with pytest.raises(ValueError, match="correction"):
        with ledger.account_lock(KEY) as book:
            ledger.reconcile(book, [replace(BOUGHT, commission=2.5)], HELD)
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [], HELD) == [BOUGHT]             # nothing slipped in
        assert correct(book) is True
    with ledger.account_lock(KEY) as book:                              # after a restart
        assert correct(book) is False                                   # the same one, once
        # the broker may show the corrected amount, the old one again, or none
        for seen in (2.5, 0.0, -0.0, None):
            assert ledger.reconcile(book, [replace(BOUGHT, commission=seen)], HELD) == [
                replace(BOUGHT, commission=2.5)]
        [event] = book.events()
        assert (event["event_id"], event["kind"], event["cash"], event["note"]) == (
            "fee:one:000:0.0:2.5", "fee", 0.0, "statement of 12-30")
    for other in (replace(BOUGHT, commission=3.0), replace(BOUGHT, commission=0.0, price=30.01)):
        with pytest.raises(ValueError, match="correction"):
            with ledger.account_lock(KEY) as book:
                ledger.reconcile(book, [other], HELD)
    with book_db.connect() as db:
        assert db.exec_driver_sql("SELECT commission, commission_source FROM broker_executions"
                                  ).fetchall() == [(2.5, "corrected")]


def test_a_correction_can_itself_be_corrected(book_db):
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [BOUGHT], HELD)
        assert correct(book, 0.0, 25.0) and correct(book, 25.0, 2.5)    # a typing mistake
        assert correct(book, 2.5, 0.0) and correct(book, 0.0, 2.5)      # there and back
        assert [f.commission for f in ledger.reconcile(book, [BOUGHT], HELD)] == [2.5]
        assert [e["event_id"] for e in book.events()] == [
            "fee:one:000:0.0:25.0", "fee:one:001:25.0:2.5", "fee:one:002:2.5:0.0",
            "fee:one:003:0.0:2.5"]


@pytest.mark.parametrize("change, why", [
    ({"was": 1.0}, "recorded commission is 0.0"), ({"commission": 0.0}, "already that amount"),
    ({"commission": float("nan")}, "invalid"), ({"note": " "}, "reason"),
    ({"execution_id": "two"}, "not reported"), ({"execution_id": "x.01"}, "unknown or replaced"),
    ({"execution_id": "nine"}, "unknown or replaced"),
    ({"positions": [Position("AAA", 9, 30.0)]}, "disagree")])
def test_a_correction_that_does_not_fit_the_record_changes_nothing(book_db, change, why):
    late = Fill("b", "BBB", "buy", 1, 30.0, None, 2.0, "two")
    old, new = (Fill("c", "CCC", "buy", 1, p, 0.0, 3.0, f"x.0{n}") for n, p in ((1, 30.0), (2, 29.0)))
    held = [*HELD, Position("BBB", 1, 30.0), Position("CCC", 1, 29.0)]
    with ledger.account_lock(KEY) as book:
        before = ledger.reconcile(book, [BOUGHT, late, old, new], held)
    with pytest.raises(ValueError, match=why):
        with ledger.account_lock(KEY) as book:
            correct(book, **{"positions": held, **change})
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [], held) == before and book.events() == []


def test_the_cash_agrees_once_the_commission_is_corrected(book_db):
    """$1,000, ten shares at $30 and a $2.50 fee the broker first reported as zero."""
    with ledger.account_lock(KEY) as book:
        ledger.check_cash(book, 1000.0, [])
        fills = ledger.reconcile(book, [BOUGHT], HELD)
        with pytest.raises(ValueError, match="disagree by -2.50"):
            ledger.check_cash(book, 697.5, fills)
        correct(book)
        ledger.check_cash(book, 697.5, ledger.reconcile(book, [], HELD))


@pytest.mark.parametrize("change", [{"qty": 9}, {"price": 30.01}, {"side": "sell"}, {"ts": 2.0},
                                    {"symbol": "BBB"}, {"client_order_id": "b"}])
def test_any_other_change_is_a_correction(book_db, change):
    fill = Fill("a", "AAA", "buy", 10, 30.0, None, 1.0, "one")
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [fill], [Position("AAA", 10, 30.0)])
        with pytest.raises(ValueError, match="correction"):
            ledger.reconcile(book, [replace(fill, commission=0.5, **change)],
                             [Position("AAA", 10, 30.0)])


@pytest.mark.parametrize("field, value", [("price", float("nan")), ("commission", float("inf")),
                                          ("execution_id", "")])
def test_an_unusable_fill_is_refused(book_db, field, value):
    fill = replace(Fill("a", "AAA", "buy", 10, 30.0, None, 1.0, "one"), **{field: value})
    with pytest.raises(ValueError):
        with ledger.account_lock(KEY) as book:
            ledger.reconcile(book, [fill], [Position("AAA", 10, 30.0)])
    with ledger.account_lock(KEY) as book:
        assert book.executions() == []


def test_a_missing_commission_counts_as_the_modeled_fee(book_db):
    """Sold at a $40 loss with neither commission reported yet: $45 against a $44 limit."""
    broker = account(commission=0.0)
    broker._fills += [Fill("a", "AAA", "buy", 10, 30.0, None, NOW - 90, "one"),
                      Fill("b", "AAA", "sell", 10, 26.0, None, NOW - 60, "two")]
    assert costs.ORDER_FEE == 2.5
    out = client(broker, daily_loss_limit_usd=44).on_open(trade(ticker="BBB"))
    assert out.reason == "daily loss limit hit (-45.00 USD)"


def test_accounts_do_not_share_a_ledger(book_db):
    with ledger.account_lock("ibkr/paper/A") as book:
        ledger.reconcile(book, [Fill("a", "AAA", "buy", 1, 30.0, 0.0, 1.0, "one")],
                         [Position("AAA", 1, 30.0)])
        ledger.reserve(book, "sa-1")
    with ledger.account_lock("ibkr/paper/B") as book:
        assert book.executions() == [] and book.pending is None


# --------------------------------------------------------------------------- an outcome in doubt
class Unreachable(SimBroker):
    """The connection drops while the order is being sent. ``arrives``: did it get there?"""
    arrives = False
    down = True

    def place_bracket(self, req):
        if not self.down:
            return super().place_bracket(req)
        if self.arrives:
            super().place_bracket(req)
        raise BrokerUnavailable("connection lost")


def test_an_unconfirmed_order_blocks_every_later_one(book_db, owner):
    broker = account(cls=Unreachable)
    assert client(broker, owner).on_open(trade()).action == "failed"
    assert pending() == entry_id("t1")
    broker.down = False
    for _ in range(2):                                          # also for a new client
        out = client(broker, owner).on_open(trade("t2", "BBB"))
        assert out.action == "skipped" and "unconfirmed submission" in out.reason
    assert broker.open_orders() == broker.positions() == []


def test_an_order_the_broker_shows_after_all_is_confirmed(book_db, owner):
    broker = account(cls=Unreachable)
    broker.arrives = True
    assert client(broker, owner).on_open(trade()).action == "failed"
    broker.down = False
    out = client(broker, owner).on_open(trade("t2", "BBB"))     # it sees t1 held and protected
    assert out.action == "placed", out.reason
    assert pending() is None
    assert [(p.symbol, p.qty) for p in broker.positions()] == [("AAA", 10), ("BBB", 10)]


def test_a_filled_entry_without_its_stop_stays_in_doubt(book_db, owner):
    broker = account(cls=Unreachable)
    broker.arrives = True
    client(broker, owner).on_open(trade())
    del broker._orders[leg_id(entry_id("t1"), "stop")]
    broker.down = False
    out = client(broker, owner).on_open(trade("t2", "BBB"))
    assert "unconfirmed submission" in out.reason and pending() == entry_id("t1")


def test_the_ledger_survives_a_rollback_around_it(book_db):
    broker = account(cls=Unreachable)
    with pytest.raises(RuntimeError):
        with transaction_scope():
            client(broker).on_open(trade())
            raise RuntimeError("the caller's own work failed")
    assert pending() == entry_id("t1")


# --------------------------------------------------------------------------- kill switches
@pytest.mark.parametrize("age", [None, 61, -5])
def test_a_missing_old_or_future_quote_places_nothing(book_db, age):
    broker = account()
    assert client(broker).on_open(trade(quote_age=age)).reason == "missing or stale broker quote"
    assert broker.open_orders() == []


def test_a_sell_order_without_a_position_stops_new_entries(book_db):
    broker = account()
    broker.place_bracket(BracketRequest("other", "BBB", 1, 29.0, 32.0, entry_type="limit",
                                        entry_limit=30.0))
    broker._positions.pop("BBB")
    broker._fills.clear()
    assert client(broker).on_open(trade()).reason == "orphan or inactive bracket legs"


def test_a_position_without_a_stop_stops_new_entries(book_db):
    broker = account()
    broker.place(OrderRequest("other", "BBB", "buy", 1, "market"))
    assert client(broker).on_open(trade()).reason == "unreconciled position or missing protection"


def test_a_position_nobody_can_explain_stops_new_entries(book_db):
    broker = account()
    broker._positions["BBB"] = (7, 30.0)
    out = client(broker).on_open(trade())
    assert out.action == "failed" and "position and fill history disagree" in out.reason


def test_a_held_position_needs_the_owner_and_an_unrelated_ticker(book_db, owner):
    etf_links.set_link("INV", "AAA", -2, user_id=owner)
    broker = account()
    assert client(broker, owner).on_open(trade()).action == "placed"
    blocked = "unverified or overlapping underlying exposure"
    assert client(broker, owner).on_open(trade("t2", "INV")).reason == blocked
    assert client(broker).on_open(trade("t3", "BBB")).reason == blocked       # whose links?
    assert client(broker, owner).on_open(trade("t3", "NEW")).reason == blocked  # never looked up
    assert client(broker, owner).on_open(trade("t3", "BBB")).action == "placed"


# --------------------------------------------------------------------------- two clients at once
def at_once(monkeypatch, broker, owner, **limits):
    """Two clients of one account, each with its own trade. The in-process lock is taken away
    so only the ledger's own lock keeps them apart, as between two processes."""
    monkeypatch.setattr(router, "_ROUTING", contextlib.nullcontext())
    start, out = threading.Barrier(2), {}

    def go(n, ticker):
        start.wait()
        out[ticker] = client(broker, owner, **limits).on_open(trade(f"t{n}", ticker))

    threads = [threading.Thread(target=go, args=x) for x in ((1, "AAA"), (2, "BBB"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(out) == 2
    return sorted(out.values(), key=lambda r: r.action)


@pytest.mark.parametrize("price, reason", [
    (30.0, "settled cash"),                         # the first filled at once
    (30.5, "inactive bracket legs"),                # it rests at its limit: wait for it
])
def test_two_orders_cannot_spend_the_same_cash(book_db, owner, monkeypatch, price, reason):
    broker = account(cash=450.0, price=price)
    placed, refused = at_once(monkeypatch, broker, owner, daily_loss_limit_usd=2000)
    assert placed.action == "placed" and reason in refused.reason
    assert sum(o.qty for o in broker.open_orders() if o.side == "buy") * 30 + sum(
        p.qty * p.avg_cost for p in broker.positions()) == 300


def test_two_orders_cannot_spend_the_same_loss_budget(book_db, owner, monkeypatch):
    """Each would lose $15.30 at its stop. The day has $25."""
    broker = account(cash=5000.0)
    placed, refused = at_once(monkeypatch, broker, owner, daily_loss_limit_usd=25)
    assert placed.action == "placed" and refused.reason.startswith("daily loss limit")
    assert len(broker.positions()) == 1


# --------------------------------------------------------------------------- the quote's own time
def test_the_worker_writes_the_quote_time_into_the_trade(owner, monkeypatch):
    from stockanalyzer import radar_worker, virtualbook
    monkeypatch.setattr(radar_worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    from tests.conftest import looked_up
    looked_up(owner, "ABC", "DEF")
    kw = dict(entry=100.0, stop=95.0, target=110.0, trader="bot-GO", now=NOW)
    quote = NS(price=100.0, observed_ts=NOW - 7, source="finnhub")
    assert radar_worker._open_position(owner, quote=quote, ticker="ABC", snapshot={"rr": 2}, **kw)
    assert radar_worker._open_position(owner, ticker="DEF", **kw)
    book = {p["ticker"]: p["snapshot"] for p in virtualbook.load(user_id=owner)}
    assert (book["ABC"]["quote_ts"], book["ABC"]["quote_source"], book["ABC"]["rr"]) == (
        NOW - 7, "finnhub", 2)
    assert book["DEF"]["quote_ts"] is None                      # unknown stays unknown


def test_alpaca_counts_a_growing_partial_fill_only_when_it_is_final():
    from tests.test_broker_adapters import _alpaca
    broker = _alpaca()
    broker.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    order = broker._client_obj.by_cid["sa-1"]
    order.status, order.filled_qty, order.filled_avg_price = "filled", "10", "30.1"
    leg = order.legs[0]
    leg.status, leg.filled_qty, leg.filled_avg_price = "partially_filled", "4", "32"
    assert [(f.side, f.qty) for f in broker.fills(0)] == [("buy", 10)]
    leg.status, leg.filled_qty = "filled", "10"
    assert [(f.side, f.qty) for f in broker.fills(0)] == [("buy", 10), ("sell", 10)]


def test_estimate_once_on_partial_orders_and_confirmed_zero():
    from stockanalyzer.brokers.router import realized
    fills = [Fill("a", "X", "buy", 200, 10, None, 1, "a1"),
             Fill("a", "X", "buy", 300, 10, None, 2, "a2"),
             Fill("b", "X", "sell", 200, 11, 0, 3, "b1"),
             Fill("c", "X", "sell", 300, 11, None, 4, "c1")]
    result = realized(fills + [fills[0]])
    assert result.fee_usd == pytest.approx(8)
    assert result.net_usd == pytest.approx(492)
    assert result.basis == costs.ESTIMATED


def test_late_zero_is_a_confirmed_commission(book_db):
    fill = Fill("a", "X", "buy", 10, 10, None, 1, "a1")
    held = [Position("X", 10, 10)]
    with ledger.account_lock(KEY) as book:
        ledger.reconcile(book, [fill, replace(fill, commission=0)], held)
    with ledger.account_lock(KEY) as book:
        assert ledger.reconcile(book, [fill], held)[0].commission == 0
        with pytest.raises(ValueError, match="correction"):
            ledger.reconcile(book, [replace(fill, commission=1)], held)
