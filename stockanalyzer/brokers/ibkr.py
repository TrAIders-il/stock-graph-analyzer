"""Interactive Brokers connector: TWS API through IB Gateway, via ``ib_async``.

The Gateway (``compose.broker.yaml``) holds the IBKR login; this connector only
opens a socket to it. When the Gateway is down or waiting for the weekly 2FA
approval on IBKR Mobile, calls raise :class:`BrokerUnavailable` and
:meth:`IBKRBroker.health` says so.

Our ``client_order_id`` travels in IBKR's ``orderRef`` field, which is how
orders are found again (also after a reconnect, through completed orders).

``ib_async`` is synchronous on the surface but runs an asyncio loop; use one
connector per thread (the worker process is the intended caller).
"""
from __future__ import annotations

import asyncio
import importlib
import time
import warnings
from typing import Any

from .base import (
    Account, BracketRequest, BrokerConfigError, BrokerUnavailable, Fill, Health, Mode,
    OrderNotFound, OrderRejected, OrderRequest, OrderState, OrderStatus, Position, leg_id,
    round_price,
)

_OPEN = {"PendingSubmit", "ApiPending", "PreSubmitted", "Submitted", "PendingCancel"}
_CANCELLED = {"Cancelled", "ApiCancelled"}
_UNSEEN = {"PendingSubmit", "ApiPending"}         # sent, the exchange or IBKR has not answered
_CONFIRM_S = 5.0                                  # how long to wait for that answer
_TYPES = {"MKT": "market", "LMT": "limit", "STP": "stop"}


def _state(status: str, filled: float) -> OrderState:
    if status == "Filled":
        return OrderState.FILLED
    if status in _CANCELLED:
        return OrderState.CANCELLED
    if status == "Inactive":
        return OrderState.REJECTED
    return OrderState.PARTIAL if filled else OrderState.PENDING


def _whole(value):
    if int(value) != value:
        raise BrokerUnavailable("fractional broker quantity requires reconciliation")
    return int(value)


class IBKRBroker:
    name = "ibkr"

    def __init__(self, host: str = "127.0.0.1", port: int = 4002, client_id: int = 17,
                 mode: Mode = "paper", account: str = "", timeout: float = 10.0,
                 ib: Any = None, lib: Any = None):
        self.host, self.port, self.client_id = host, int(port), int(client_id)
        self.mode: Mode = mode
        self.account_id = account
        self.timeout = timeout
        self._ib = ib           # injected in tests
        self._lib = lib         # the ib_async module (or a stand-in in tests)

    # ---- connection ------------------------------------------------------
    def _mod(self):
        if self._lib is None:
            try:
                self._lib = importlib.import_module("ib_async")
            except ImportError as exc:
                raise BrokerConfigError(
                    "the IBKR connector needs ib_async: pip install '.[brokers]'") from exc
        return self._lib

    def _client(self):
        with warnings.catch_warnings():               # ib_async needs a loop in this thread
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                asyncio.get_event_loop()
            except RuntimeError:                       # worker / Streamlit thread
                asyncio.set_event_loop(asyncio.new_event_loop())
        if self._ib is None:
            self._ib = self._mod().IB()
        if not self._ib.isConnected():
            try:
                self._ib.connect(self.host, self.port, clientId=self.client_id,
                                 timeout=self.timeout, account=self.account_id)
            except (OSError, TimeoutError, ConnectionError, asyncio.TimeoutError) as exc:
                raise BrokerUnavailable(
                    f"IB Gateway at {self.host}:{self.port} not reachable ({type(exc).__name__}). "
                    "Is the gateway running and the weekly IBKR Mobile login approved?") from exc
        return self._ib

    def close(self) -> None:
        if self._ib is not None and self._ib.isConnected():
            self._ib.disconnect()

    def health(self) -> Health:
        try:
            ib = self._client()
            accounts = ", ".join(ib.managedAccounts()) or "no account"
            return Health(self.name, self.mode, bool(ib.isConnected()),
                          f"{self.host}:{self.port} | {accounts}")
        except (BrokerUnavailable, BrokerConfigError) as exc:
            return Health(self.name, self.mode, False, str(exc))

    # ---- reads -----------------------------------------------------------
    def account(self) -> Account:
        ib = self._client()
        accounts = ib.managedAccounts()
        if not self.account_id and len(accounts) != 1:
            raise BrokerUnavailable("select one IBKR account")
        acct = self.account_id or accounts[0]
        usd: dict[str, float] = {}
        for v in ib.accountValues(acct):
            if v.currency == "USD":        # BASE may be ILS. Never treat it as USD buying power.
                try:
                    usd[v.tag] = float(v.value)
                except (TypeError, ValueError):
                    continue

        def value(*tags):
            """The first tag IBKR reports in USD. The totals come in the account's base
            currency, so an account kept in another one has only the per-currency tags."""
            found = next((usd[t] for t in tags if t in usd), None)
            if found is None:
                raise BrokerUnavailable(f"IBKR reports no USD value for {' or '.join(tags)}")
            return found

        cash = value("TotalCashValue", "TotalCashBalance", "CashBalance")
        return Account(account_id=acct, currency="USD", cash=cash,
                       settled_cash=usd.get("SettledCash"),
                       buying_power=usd.get("BuyingPower", 0.0),
                       equity=value("NetLiquidation", "NetLiquidationByCurrency"), mode=self.mode)

    def positions(self) -> list[Position]:
        ib = self._client()
        items = ib.portfolio(self.account_id) if hasattr(ib, "portfolio") else ()
        marks = {i.contract.symbol: float(i.marketPrice) for i in items if i.marketPrice}
        return [Position(symbol=p.contract.symbol, qty=_whole(p.position), avg_cost=float(p.avgCost),
                         mark=marks.get(p.contract.symbol))
                for p in ib.positions() if p.position
                and (not self.account_id or p.account == self.account_id)]

    def open_orders(self) -> list[OrderStatus]:
        return [self._status(t) for t in self._client().openTrades()
                if not self.account_id or getattr(t.order, "account", "") == self.account_id]

    def get_order(self, client_order_id: str) -> OrderStatus | None:
        t = self._find(client_order_id)
        return self._status(t) if t is not None else None

    def fills(self, since_ts: float) -> list[Fill]:
        out = []
        ib = self._client()
        reported = list(ib.reqExecutions())
        if hasattr(ib, "fills"):
            reported.extend(ib.fills())  # late commission reports can arrive after reqExecutions
        for f in reported:
            if f.time is None or f.time.tzinfo is None:
                raise BrokerUnavailable("execution timestamp missing or ambiguous")
            ts = f.time.timestamp()
            if ts < since_ts:
                continue
            ex = f.execution
            if self.account_id and getattr(ex, "acctNumber", self.account_id) != self.account_id:
                continue
            if ex.side not in ("BOT", "SLD") or getattr(f.contract, "currency", None) != "USD":
                raise BrokerUnavailable("unsupported execution side or currency")
            report = getattr(f, "commissionReport", None)
            commission = getattr(report, "commission", None)
            exec_id = getattr(ex, "execId", "")
            if not exec_id:
                raise BrokerUnavailable("missing execution identity")
            if not ex.orderRef:
                raise BrokerUnavailable("missing order identity")
            if report is not None and getattr(report, "execId", exec_id) != exec_id:
                commission = None
            if commission is not None and abs(commission) >= 1e100:
                commission = None  # IBKR unset sentinel
            if commission is not None and getattr(report, "currency", None) != "USD":
                raise BrokerUnavailable("commission currency requires reconciliation")
            out.append(Fill(client_order_id=ex.orderRef or "", symbol=f.contract.symbol,
                            side="buy" if ex.side == "BOT" else "sell", qty=_whole(ex.shares),
                            price=float(ex.price), commission=None if commission is None else float(commission), ts=ts,
                            execution_id=str(getattr(ex, "execId", "") or "")))
        unique = {}
        for fill in out:
            prior = unique.get(fill.execution_id)
            if prior is not None:
                from dataclasses import replace
                if replace(prior, commission=None) != replace(fill, commission=None):
                    raise BrokerUnavailable("conflicting execution reports")
                if fill.commission is None:
                    continue
                if prior.commission is not None and prior.commission != fill.commission:
                    raise BrokerUnavailable("conflicting commission reports")
            unique[fill.execution_id] = fill
        return list(unique.values())

    # ---- writes ----------------------------------------------------------
    def place(self, req: OrderRequest) -> OrderStatus:
        existing = self._find(req.client_order_id)
        if existing is not None:                       # idempotent retry
            return self._status(existing)
        ib, contract = self._client(), self._contract(req.symbol)
        trade = ib.placeOrder(contract, self._order(req))
        self._wait(lambda: trade.orderStatus.status not in _UNSEEN)
        return self._checked(trade)

    def place_bracket(self, req: BracketRequest) -> list[OrderStatus]:
        cid = req.client_order_id
        ids = (cid, leg_id(cid, "stop"), leg_id(cid, "target"))
        if self._find(cid) is not None:
            return [s for s in (self.get_order(i) for i in ids) if s is not None]
        ib, lib, contract = self._client(), self._mod(), self._contract(req.symbol)
        common = dict(tif=req.tif.upper(), account=self.account_id)
        if req.entry_type == "limit":
            parent = lib.LimitOrder("BUY", req.qty, round_price(req.entry_limit), orderRef=cid,
                                    transmit=False, **common)
        else:
            parent = lib.MarketOrder("BUY", req.qty, orderRef=cid, transmit=False, **common)
        # IBKR can hold children until the parent fills. Require a complete entry.
        parent.allOrNone = True
        parent.orderId = ib.client.getReqId()
        exits = dict(parentId=parent.orderId, tif="GTC", account=self.account_id)
        target = lib.LimitOrder("SELL", req.qty, round_price(req.target_price),
                                orderRef=ids[2], transmit=False, **exits)
        target.orderId = ib.client.getReqId()
        stop = lib.StopOrder("SELL", req.qty, round_price(req.stop_price),
                             orderRef=ids[1], transmit=True, **exits)   # last leg sends all three
        stop.orderId = ib.client.getReqId()
        entry_trade = ib.placeOrder(contract, parent)
        target_trade = ib.placeOrder(contract, target)
        stop_trade = ib.placeOrder(contract, stop)
        self._wait(lambda: stop_trade.orderStatus.status not in _UNSEEN)
        return [self._checked(t) for t in (entry_trade, stop_trade, target_trade)]

    def modify_stop(self, client_order_id: str, new_stop: float) -> OrderStatus:
        t = self._find(client_order_id)
        if t is None:
            raise OrderNotFound(client_order_id)
        if t.order.orderType != "STP" or t.orderStatus.status not in ("Submitted", "PreSubmitted"):
            raise OrderRejected(f"{client_order_id} is not an open stop order")
        from copy import copy
        order = copy(t.order)               # ib_async writes the new price into its own order
        order.auxPrice = round_price(new_stop)              # only when IBKR has confirmed it
        trade = self._client().placeOrder(t.contract, order)
        self._wait(lambda: trade.order.auxPrice == order.auxPrice)
        return self._checked(trade)

    def cancel(self, client_order_id: str) -> None:
        t = self._find(client_order_id)
        if t is None:
            raise OrderNotFound(client_order_id)
        if t.orderStatus.status in _OPEN:
            self._client().cancelOrder(t.order)
            self._wait(lambda: t.orderStatus.status not in _OPEN)

    # ---- helpers ---------------------------------------------------------
    def _wait(self, done) -> None:
        """ib_async applies IBKR's answers only while its loop runs, so let it run until
        ``done()`` or ``_CONFIRM_S``. The caller still checks the state it gets."""
        listen = getattr(self._client(), "waitOnUpdate", None)
        end = time.monotonic() + _CONFIRM_S
        while listen and not done() and time.monotonic() < end:
            listen(timeout=0.25)

    def _contract(self, symbol: str):
        ib = self._client()
        contract = self._mod().Stock(symbol.upper(), "SMART", "USD")
        if not ib.qualifyContracts(contract):
            raise OrderRejected(f"IBKR does not know the US stock {symbol!r}")
        return contract

    def _order(self, req: OrderRequest):
        lib = self._mod()
        action = "BUY" if req.side == "buy" else "SELL"
        kw = dict(orderRef=req.client_order_id, tif=req.tif.upper(), outsideRth=req.outside_rth,
                  account=self.account_id)
        if req.type == "limit":
            return lib.LimitOrder(action, req.qty, round_price(req.limit_price), **kw)
        if req.type == "stop":
            return lib.StopOrder(action, req.qty, round_price(req.stop_price), **kw)
        return lib.MarketOrder(action, req.qty, **kw)

    def _find(self, client_order_id: str):
        ib = self._client()
        for t in ib.trades():
            if (t.order.orderRef == client_order_id
                    and (not self.account_id or getattr(t.order, "account", "") == self.account_id)):
                return t
        for t in ib.reqCompletedOrders(True):          # survives a reconnect
            if (t.order.orderRef == client_order_id
                    and (not self.account_id or getattr(t.order, "account", "") == self.account_id)):
                return t
        return None

    def _checked(self, trade) -> OrderStatus:
        st = self._status(trade)
        if st.state is OrderState.REJECTED:
            reason = "; ".join(e.message for e in getattr(trade, "log", []) if e.message)
            raise OrderRejected(f"IBKR rejected {st.client_order_id}: {reason or 'Inactive'}")
        return st

    @staticmethod
    def _status(trade) -> OrderStatus:
        o, s = trade.order, trade.orderStatus
        filled = float(s.filled or 0)
        return OrderStatus(
            client_order_id=o.orderRef or "", broker_order_id=str(o.permId or o.orderId),
            symbol=trade.contract.symbol, side="buy" if o.action == "BUY" else "sell",
            qty=_whole(o.totalQuantity), filled_qty=_whole(filled),
            avg_fill_price=float(s.avgFillPrice) if filled else None,
            active=s.status in ("Submitted", "PreSubmitted"),
            state=_state(s.status, filled), type=_TYPES.get(o.orderType, "market"),
            limit_price=float(o.lmtPrice) if o.orderType == "LMT" else None,
            stop_price=float(o.auxPrice) if o.orderType == "STP" else None)
