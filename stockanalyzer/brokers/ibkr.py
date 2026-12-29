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
import warnings
from typing import Any

from .base import (
    Account, BracketRequest, BrokerConfigError, BrokerUnavailable, Fill, Health, Mode,
    OrderNotFound, OrderRejected, OrderRequest, OrderState, OrderStatus, Position, leg_id,
    round_price,
)

_OPEN = {"PendingSubmit", "ApiPending", "PreSubmitted", "Submitted", "PendingCancel"}
_CANCELLED = {"Cancelled", "ApiCancelled"}
_TYPES = {"MKT": "market", "LMT": "limit", "STP": "stop"}


def _state(status: str, filled: float) -> OrderState:
    if status == "Filled":
        return OrderState.FILLED
    if status in _CANCELLED:
        return OrderState.CANCELLED
    if status == "Inactive":
        return OrderState.REJECTED
    return OrderState.PARTIAL if filled else OrderState.PENDING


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
        acct = self.account_id or (ib.managedAccounts() or [""])[0]
        usd: dict[str, float] = {}
        base: dict[str, float] = {}
        for v in ib.accountValues(acct):
            bucket = usd if v.currency == "USD" else base if v.currency == "BASE" else None
            if bucket is None:
                continue
            try:
                bucket[v.tag] = float(v.value)
            except (TypeError, ValueError):
                continue
        values = {**base, **usd}      # USD wins; BASE only fills gaps (set base currency to USD)
        return Account(account_id=acct, currency="USD",
                       cash=values.get("TotalCashValue", 0.0),
                       settled_cash=values.get("SettledCash"),
                       buying_power=values.get("BuyingPower", 0.0),
                       equity=values.get("NetLiquidation", 0.0), mode=self.mode)

    def positions(self) -> list[Position]:
        ib = self._client()
        return [Position(symbol=p.contract.symbol, qty=int(p.position), avg_cost=float(p.avgCost))
                for p in ib.positions() if p.position
                and (not self.account_id or p.account == self.account_id)]

    def open_orders(self) -> list[OrderStatus]:
        return [self._status(t) for t in self._client().openTrades()]

    def get_order(self, client_order_id: str) -> OrderStatus | None:
        t = self._find(client_order_id)
        return self._status(t) if t is not None else None

    def fills(self, since_ts: float) -> list[Fill]:
        out = []
        for f in self._client().reqExecutions():
            ts = f.time.timestamp()
            if ts < since_ts:
                continue
            ex = f.execution
            if self.account_id and getattr(ex, "acctNumber", self.account_id) != self.account_id:
                continue
            commission = getattr(getattr(f, "commissionReport", None), "commission", 0.0) or 0.0
            out.append(Fill(client_order_id=ex.orderRef or "", symbol=f.contract.symbol,
                            side="buy" if ex.side == "BOT" else "sell", qty=int(ex.shares),
                            price=float(ex.price), commission=float(commission), ts=ts,
                            execution_id=str(getattr(ex, "execId", "") or "")))
        return out

    # ---- writes ----------------------------------------------------------
    def place(self, req: OrderRequest) -> OrderStatus:
        existing = self._find(req.client_order_id)
        if existing is not None:                       # idempotent retry
            return self._status(existing)
        ib, contract = self._client(), self._contract(req.symbol)
        trade = ib.placeOrder(contract, self._order(req))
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
        parent.orderId = ib.client.getReqId()
        exits = dict(parentId=parent.orderId, tif="GTC", account=self.account_id)
        target = lib.LimitOrder("SELL", req.qty, round_price(req.target_price),
                                orderRef=ids[2], transmit=False, **exits)
        target.orderId = ib.client.getReqId()
        stop = lib.StopOrder("SELL", req.qty, round_price(req.stop_price),
                             orderRef=ids[1], transmit=True, **exits)   # last leg sends all three
        stop.orderId = ib.client.getReqId()
        trades = [ib.placeOrder(contract, o) for o in (parent, stop, target)]
        return [self._checked(t) for t in trades]

    def modify_stop(self, client_order_id: str, new_stop: float) -> OrderStatus:
        t = self._find(client_order_id)
        if t is None:
            raise OrderNotFound(client_order_id)
        if t.order.orderType != "STP" or t.orderStatus.status not in _OPEN:
            raise OrderRejected(f"{client_order_id} is not an open stop order")
        t.order.auxPrice = round_price(new_stop)
        return self._checked(self._client().placeOrder(t.contract, t.order))

    def cancel(self, client_order_id: str) -> None:
        t = self._find(client_order_id)
        if t is None:
            raise OrderNotFound(client_order_id)
        if t.orderStatus.status in _OPEN:
            self._client().cancelOrder(t.order)

    # ---- helpers ---------------------------------------------------------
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
            if t.order.orderRef == client_order_id:
                return t
        for t in ib.reqCompletedOrders(True):          # survives a reconnect
            if t.order.orderRef == client_order_id:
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
            qty=int(o.totalQuantity), filled_qty=int(filled),
            avg_fill_price=float(s.avgFillPrice) if filled else None,
            state=_state(s.status, filled), type=_TYPES.get(o.orderType, "market"),
            limit_price=float(o.lmtPrice) if o.orderType == "LMT" else None,
            stop_price=float(o.auxPrice) if o.orderType == "STP" else None)
