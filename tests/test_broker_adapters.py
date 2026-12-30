"""IBKR and Alpaca connectors against small stand-ins for ib_async / alpaca-py.

These check the mapping (our ids and prices → the broker's fields, their states →
ours) and idempotency. They need neither library installed nor a network."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from stockanalyzer.brokers import (
    BracketRequest, BrokerConfigError, BrokerUnavailable, OrderRejected, OrderRequest, OrderState,
)
from stockanalyzer.brokers.alpaca import AlpacaBroker
from stockanalyzer.brokers.ibkr import IBKRBroker


# ---- ib_async stand-in ---------------------------------------------------------
class _Order(NS):
    pass


def _mk(order_type):
    def make(action, qty, price=None, **kw):
        o = _Order(action=action, totalQuantity=qty, orderType=order_type, lmtPrice=0.0,
                   auxPrice=0.0, orderRef="", orderId=0, permId=0, parentId=0, transmit=True,
                   tif="DAY", outsideRth=False, account="")
        if order_type == "LMT":
            o.lmtPrice = price
        if order_type == "STP":
            o.auxPrice = price
        for k, v in kw.items():
            setattr(o, k, v)
        return o
    return make


IB_LIB = NS(Stock=lambda sym, ex, cur: NS(symbol=sym, exchange=ex, currency=cur),
            MarketOrder=lambda action, qty, **kw: _mk("MKT")(action, qty, **kw),
            LimitOrder=_mk("LMT"), StopOrder=_mk("STP"))


class FakeIB:
    def __init__(self, reachable=True, reject_refs=()):
        self.reachable, self.connected = reachable, False
        self._trades, self._next, self.reject_refs = [], 100, set(reject_refs)
        self.client = NS(getReqId=self._req_id)
        self.cancelled = []

    def _req_id(self):
        self._next += 1
        return self._next

    def isConnected(self):
        return self.connected

    def connect(self, host, port, clientId, timeout, account):
        if not self.reachable:
            raise ConnectionRefusedError("refused")
        self.connected = True

    def disconnect(self):
        self.connected = False

    def managedAccounts(self):
        return ["DU123"]

    def accountValues(self, acct):
        return [NS(tag="TotalCashValue", value="1000", currency="USD"),
                NS(tag="SettledCash", value="700", currency="USD"),
                NS(tag="NetLiquidation", value="3500", currency="BASE"),
                NS(tag="NetLiquidation", value="1010", currency="USD"),
                NS(tag="BuyingPower", value="1000", currency="USD")]

    def positions(self):
        return [NS(account="DU123", contract=NS(symbol="SNXX"), position=10.0, avgCost=30.1)]

    def qualifyContracts(self, c):
        return [c] if c.symbol != "NOPE" else []

    def placeOrder(self, contract, order):
        for t in self._trades:
            if t.order is order:                     # modify
                return t
        if not order.orderId:
            order.orderId = self._req_id()
        order.permId = order.orderId + 9000
        bad = order.orderRef in self.reject_refs
        t = NS(contract=contract, order=order,
               orderStatus=NS(status="Inactive" if bad else "Submitted", filled=0, avgFillPrice=0),
               log=[NS(message="no permission")] if bad else [])
        self._trades.append(t)
        return t

    def cancelOrder(self, order):
        self.cancelled.append(order.orderRef)

    def trades(self):
        return list(self._trades)

    def openTrades(self):
        return [t for t in self._trades if t.orderStatus.status == "Submitted"]

    def reqCompletedOrders(self, api_only):
        return []

    def reqExecutions(self):
        return [NS(time=datetime(2026, 11, 24, 15, 31, tzinfo=timezone.utc),
                   execution=NS(orderRef="sa-1", side="BOT", shares=10, price=30.02, execId="one"),
                   commissionReport=NS(commission=0.37, currency="USD", execId="one"),
                   contract=NS(symbol="SNXX", currency="USD"))]


def _ibkr(**kw):
    return IBKRBroker(ib=FakeIB(**kw), lib=IB_LIB)


def test_ibkr_health_when_gateway_down():
    h = _ibkr(reachable=False).health()
    assert not h.connected and "weekly" in h.detail


def test_ibkr_account_prefers_usd_values():
    a = _ibkr().account()
    assert (a.account_id, a.cash, a.settled_cash, a.equity) == ("DU123", 1000, 700, 1010)


def test_ibkr_bracket_links_legs_and_sends_once():
    b = _ibkr()
    entry, stop, target = b.place_bracket(BracketRequest("sa-1", "snxx", 10, 29.004, 32.006))
    ib = b._ib
    parent, t, s = (x.order for x in ib.trades())
    assert parent.allOrNone is True
    assert parent.orderType == "MKT" and parent.transmit is False and parent.orderRef == "sa-1"
    assert s.parentId == t.parentId == parent.orderId
    assert (s.auxPrice, t.lmtPrice) == (29.0, 32.01)
    assert s.transmit is True and t.transmit is False          # last leg transmits all
    assert [x.client_order_id for x in (entry, stop, target)] == ["sa-1", "sa-1-stop", "sa-1-target"]
    again = b.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    assert len(ib.trades()) == 3 and [x.client_order_id for x in again] == \
        ["sa-1", "sa-1-stop", "sa-1-target"]


def test_ibkr_modify_cancel_and_reject():
    b = _ibkr(reject_refs={"bad"})
    b.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    assert b.modify_stop("sa-1-stop", 29.5).stop_price == 29.5
    b.cancel("sa-1-target")
    assert b._ib.cancelled == ["sa-1-target"]
    with pytest.raises(OrderRejected, match="no permission"):
        b.place(OrderRequest("bad", "SNXX", "buy", 1))
    with pytest.raises(OrderRejected):
        b.place(OrderRequest("x", "NOPE", "buy", 1))


def test_ibkr_fills_and_positions():
    b = _ibkr()
    (f,) = b.fills(0)
    assert (f.client_order_id, f.side, f.qty, f.price, f.commission) == ("sa-1", "buy", 10, 30.02, 0.37)
    assert b.fills(datetime(2026, 11, 25, tzinfo=timezone.utc).timestamp()) == []
    assert [(p.symbol, p.qty) for p in b.positions()] == [("SNXX", 10)]


def test_ibkr_without_library_is_a_config_error(monkeypatch):
    import importlib
    real = importlib.import_module

    def fake(name, *a, **kw):
        if name == "ib_async":
            raise ImportError(name)
        return real(name, *a, **kw)
    monkeypatch.setattr(importlib, "import_module", fake)
    assert "ib_async" in IBKRBroker().health().detail


# ---- alpaca-py stand-in --------------------------------------------------------
def _req(kind):
    return lambda **kw: NS(kind=kind, **kw)


ALPACA_LIB = NS(
    MarketOrderRequest=_req("market"), LimitOrderRequest=_req("limit"),
    StopOrderRequest=_req("stop"), TakeProfitRequest=_req("tp"), StopLossRequest=_req("sl"),
    ReplaceOrderRequest=_req("replace"), GetOrdersRequest=_req("get"),
    OrderSide=NS(BUY="buy", SELL="sell"), TimeInForce=NS(DAY="day", GTC="gtc"),
    OrderClass=NS(BRACKET="bracket"), QueryOrderStatus=NS(OPEN="open", CLOSED="closed"),
)


class NotFound(Exception):
    status_code = 404


class Forbidden(Exception):
    status_code = 403


class FakeAlpaca:
    def __init__(self):
        self.by_cid, self.by_id, self.n = {}, {}, 0
        self.submitted = []

    def _order(self, **kw):
        self.n += 1
        fields = dict(filled_qty="0", filled_avg_price=None, status="accepted", limit_price=None,
                      stop_price=None, legs=None, filled_at=None)
        fields.update(kw)
        o = NS(id=f"o{self.n}", **fields)
        self.by_id[o.id] = o
        return o

    def get_account(self):
        return NS(account_number="PA1", status="ACTIVE", currency="USD", cash="1000",
                  buying_power="1000", equity="1005")

    def get_all_positions(self):
        return [NS(symbol="SNXX", qty="10", avg_entry_price="30.1")]

    def get_order_by_client_id(self, cid):
        if cid not in self.by_cid:
            raise NotFound(cid)
        return self.by_cid[cid]

    def submit_order(self, order_data):
        r = order_data
        self.submitted.append(r)
        o = self._order(client_order_id=r.client_order_id, symbol=r.symbol, side=r.side,
                        qty=str(r.qty), order_type=r.kind,
                        limit_price=getattr(r, "limit_price", None),
                        stop_price=getattr(r, "stop_price", None))
        if getattr(r, "order_class", None) == "bracket":
            o.legs = [self._order(client_order_id="x1", symbol=r.symbol, side="sell",
                                  qty=str(r.qty), order_type="limit",
                                  limit_price=str(r.take_profit.limit_price), status="held"),
                      self._order(client_order_id="x2", symbol=r.symbol, side="sell",
                                  qty=str(r.qty), order_type="stop",
                                  stop_price=str(r.stop_loss.stop_price), status="held")]
        self.by_cid[r.client_order_id] = o
        return o

    def replace_order_by_id(self, oid, req):
        old = self.by_id[oid]
        old.status = "replaced"
        new = self._order(client_order_id=old.client_order_id, symbol=old.symbol, side=old.side,
                          qty=old.qty, order_type=old.order_type, stop_price=str(req.stop_price),
                          status="held")
        for parent in self.by_cid.values():
            if parent.legs:
                parent.legs = [new if leg is old else leg for leg in parent.legs]
        return new

    def cancel_order_by_id(self, oid):
        self.by_id[oid].status = "canceled"

    def get_orders(self, filter):
        orders = list(self.by_cid.values())
        if filter.status == "closed":
            return [o for o in orders if o.status == "filled"]
        return orders


def _alpaca():
    return AlpacaBroker(client=FakeAlpaca(), lib=ALPACA_LIB)


def test_alpaca_bracket_resolves_legs_by_our_ids():
    b = _alpaca()
    entry, stop, target = b.place_bracket(BracketRequest("sa-1", "snxx", 10, 29.004, 32.006))
    sent = b._client_obj.submitted[0]
    assert (sent.symbol, sent.order_class, sent.stop_loss.stop_price,
            sent.take_profit.limit_price) == ("SNXX", "bracket", 29.0, 32.01)
    assert (stop.client_order_id, stop.type, stop.stop_price) == ("sa-1-stop", "stop", 29.0)
    assert (target.client_order_id, target.type) == ("sa-1-target", "limit")
    assert stop.state is OrderState.PENDING                   # "held" until the entry fills
    b.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    assert len(b._client_obj.submitted) == 1                  # idempotent


def test_alpaca_modify_stop_follows_the_replaced_leg():
    b = _alpaca()
    b.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    assert b.modify_stop("sa-1-stop", 29.5).stop_price == 29.5
    assert b.get_order("sa-1-stop").stop_price == 29.5
    b.cancel("sa-1-target")
    assert b.get_order("sa-1-target").state is OrderState.CANCELLED


def test_alpaca_reads_and_missing_order():
    b = _alpaca()
    assert b.get_order("nope") is None
    a = b.account()
    assert (a.account_id, a.cash, a.settled_cash) == ("PA1", 1000, None)
    assert [(p.symbol, p.qty) for p in b.positions()] == [("SNXX", 10)]
    assert b.health().connected


def test_alpaca_bad_keys_and_no_keys():
    class Locked(FakeAlpaca):
        def get_account(self):
            raise Forbidden("forbidden")
    h = AlpacaBroker(client=Locked(), lib=ALPACA_LIB).health()
    assert not h.connected and "API keys" in h.detail
    with pytest.raises(BrokerConfigError):
        AlpacaBroker().account()


def test_ibkr_delayed_commission_and_fractional_reports():
    from stockanalyzer.brokers.base import BrokerUnavailable
    broker = _ibkr()
    fill = broker._ib.reqExecutions()[0]
    broker._ib.reqExecutions = lambda: [fill]
    fill.commissionReport = NS(commission=0, execId="", currency="")
    assert broker.fills(0)[0].commission is None
    fill.commissionReport = NS(commission=0, execId="one", currency="USD")
    assert broker.fills(0)[0].commission == 0
    fill.commissionReport.currency = "ILS"
    with pytest.raises(BrokerUnavailable, match="currency"):
        broker.fills(0)
    fill.commissionReport.currency = "USD"
    fill.execution.shares = 1.5
    with pytest.raises(BrokerUnavailable, match="fractional"):
        broker.fills(0)


def test_ibkr_reads_usd_from_an_account_kept_in_another_currency():
    """The totals then come in ILS only. A missing USD value is an error, never zero."""
    broker = _ibkr()
    values = [NS(tag="TotalCashValue", value="3700", currency="ILS"),
              NS(tag="CashBalance", value="1000", currency="USD"),
              NS(tag="NetLiquidationByCurrency", value="1010", currency="USD")]
    broker._ib.accountValues = lambda acct: values
    a = broker.account()
    assert (a.currency, a.cash, a.settled_cash, a.equity) == ("USD", 1000, None, 1010)
    del values[1]
    with pytest.raises(BrokerUnavailable, match="no USD value for TotalCashValue"):
        broker.account()


def test_ibkr_listens_until_the_gateway_answers():
    """ib_async changes an order's state only while its loop runs."""
    broker, heard = _ibkr(), []
    broker.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    trade = broker._ib.trades()[1]
    broker._ib.cancelOrder = lambda order: setattr(trade.orderStatus, "status", "PendingCancel")

    def listen(timeout):
        heard.append(timeout)
        if len(heard) == 3:
            trade.orderStatus.status = "Cancelled"
    broker._ib.waitOnUpdate = listen
    broker.cancel("sa-1-target")
    assert len(heard) == 3 and broker.get_order("sa-1-target").state is OrderState.CANCELLED


def test_ibkr_unconfirmed_stop_is_not_protection():
    broker = _ibkr()
    broker.place_bracket(BracketRequest("sa-1", "SNXX", 10, 29, 32))
    stop = broker._ib.trades()[-1]
    for status in ("PendingSubmit", "PendingCancel", "Inactive"):
        stop.orderStatus.status = status
        assert not broker.get_order("sa-1-stop").active
