"""Alpaca connector via ``alpaca-py`` (REST, API keys, no gateway).

Paper vs live is chosen by the key pair and ``mode``. Alpaca names a bracket's
exit legs itself, so ``<id>-stop`` / ``<id>-target`` are resolved through the
parent order's legs. Alpaca does not report settled cash, so
``Account.settled_cash`` is ``None`` and the router works it out from the sales.
"""
from __future__ import annotations

import importlib
import time
from datetime import datetime, timezone
from typing import Any

from .base import (
    Account, BracketRequest, BrokerConfigError, BrokerError, BrokerUnavailable, Fill, Health,
    Mode, OrderNotFound, OrderRejected, OrderRequest, OrderState, OrderStatus, Position,
    round_price,
)

_FILLED = {"filled"}
_PARTIAL = {"partially_filled"}
_CANCELLED = {"canceled", "expired", "replaced", "done_for_day"}
_REJECTED = {"rejected", "suspended"}
_LEAVING = {"pending_cancel", "pending_replace"}  # may stop working at any moment
_CONFIRM_S = 3.0                                  # how long to wait for a cancel
_TYPES = {"market": "market", "limit": "limit", "stop": "stop"}


def _val(x) -> str:
    return str(getattr(x, "value", x) or "").lower()


def _f(x) -> float | None:
    return None if x in (None, "") else float(x)


def _state(status: str) -> OrderState:
    if status in _FILLED:
        return OrderState.FILLED
    if status in _PARTIAL:
        return OrderState.PARTIAL
    if status in _CANCELLED:
        return OrderState.CANCELLED
    if status in _REJECTED:
        return OrderState.REJECTED
    return OrderState.PENDING


def _wrap(exc: Exception) -> BrokerError:
    code = getattr(exc, "status_code", None)
    if code in (401, 403):
        return BrokerConfigError(f"Alpaca refused the API keys ({code}): {exc}")
    if isinstance(code, int) and 400 <= code < 500:
        return OrderRejected(f"Alpaca: {exc}")
    return BrokerUnavailable(f"Alpaca not reachable: {exc}")


class AlpacaBroker:
    name = "alpaca"

    def __init__(self, api_key: str = "", secret_key: str = "", mode: Mode = "paper",
                 client: Any = None, lib: Any = None):
        self.mode: Mode = mode
        self._key, self._secret = api_key, secret_key
        self._client_obj = client      # injected in tests
        self._lib = lib                # namespace with requests + enums (tests)

    # ---- plumbing --------------------------------------------------------
    def _mods(self):
        if self._lib is None:
            try:
                req = importlib.import_module("alpaca.trading.requests")
                enums = importlib.import_module("alpaca.trading.enums")
            except ImportError as exc:
                raise BrokerConfigError(
                    "the Alpaca connector needs alpaca-py: pip install '.[brokers]'") from exc
            self._lib = type("AlpacaLib", (), {**vars(req), **vars(enums)})
        return self._lib

    def _client(self):
        if self._client_obj is None:
            if not (self._key and self._secret):
                raise BrokerConfigError("set ALPACA_API_KEY and ALPACA_SECRET_KEY")
            try:
                client_mod = importlib.import_module("alpaca.trading.client")
            except ImportError as exc:
                raise BrokerConfigError(
                    "the Alpaca connector needs alpaca-py: pip install '.[brokers]'") from exc
            self._client_obj = client_mod.TradingClient(self._key, self._secret,
                                                        paper=self.mode == "paper")
        return self._client_obj

    def _call(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except BrokerError:
            raise
        except Exception as exc:                       # APIError, requests errors
            raise _wrap(exc) from exc

    def close(self) -> None:
        return None

    def health(self) -> Health:
        try:
            acct = self._call(self._client().get_account)
            return Health(self.name, self.mode, True,
                          f"account {acct.account_number} | {_val(acct.status)}")
        except BrokerError as exc:
            return Health(self.name, self.mode, False, str(exc))

    # ---- reads -----------------------------------------------------------
    def account(self) -> Account:
        a = self._call(self._client().get_account)
        return Account(account_id=str(a.account_number), currency=str(a.currency or "USD"),
                       cash=float(a.cash), settled_cash=None,
                       buying_power=float(a.buying_power), equity=float(a.equity),
                       mode=self.mode)

    def positions(self) -> list[Position]:
        return [Position(symbol=p.symbol, qty=int(float(p.qty)),
                         avg_cost=float(p.avg_entry_price), mark=_f(getattr(p, "current_price", None)))
                for p in self._call(self._client().get_all_positions)]

    def open_orders(self) -> list[OrderStatus]:
        lib = self._mods()
        orders = self._call(self._client().get_orders,
                            filter=lib.GetOrdersRequest(status=lib.QueryOrderStatus.OPEN,
                                                        nested=True))
        out = []
        for o in orders:
            out.extend(self._flat(o))
        return [s for s in out if s.state.is_open]

    def get_order(self, client_order_id: str) -> OrderStatus | None:
        o = self._raw(client_order_id)
        return self._status(o, client_order_id) if o is not None else None

    def fills(self, since_ts: float) -> list[Fill]:
        lib = self._mods()
        after = datetime.fromtimestamp(since_ts, tz=timezone.utc)
        orders = self._call(self._client().get_orders,
                            filter=lib.GetOrdersRequest(status=lib.QueryOrderStatus.CLOSED,
                                                        after=after, nested=True))
        if len(orders) >= 50:
            raise BrokerError("broker history may be truncated, reconcile executions")
        out = []
        for o in orders:
            for st, raw in self._flat_raw(o):
                # Alpaca reports an order's fills as one growing total: count it once it is final.
                if st.filled_qty and st.avg_fill_price is not None and not st.state.is_open:
                    ts = getattr(raw, "filled_at", None)
                    out.append(Fill(client_order_id=st.client_order_id, symbol=st.symbol,
                                    side=st.side, qty=st.filled_qty, price=st.avg_fill_price,
                                    commission=None, execution_id=str(getattr(raw, "id", "") or ""),
                                    ts=ts.timestamp() if ts else float(since_ts)))
        return out

    # ---- writes ----------------------------------------------------------
    def place(self, req: OrderRequest) -> OrderStatus:
        existing = self._raw(req.client_order_id)
        if existing is not None:                       # idempotent retry
            return self._status(existing, req.client_order_id)
        lib = self._mods()
        common = dict(symbol=req.symbol.upper(), qty=req.qty, client_order_id=req.client_order_id,
                      side=lib.OrderSide.BUY if req.side == "buy" else lib.OrderSide.SELL,
                      time_in_force=lib.TimeInForce.DAY if req.tif == "day" else lib.TimeInForce.GTC)
        if req.type == "limit":
            r = lib.LimitOrderRequest(limit_price=round_price(req.limit_price),
                                      extended_hours=req.outside_rth, **common)
        elif req.type == "stop":
            r = lib.StopOrderRequest(stop_price=round_price(req.stop_price), **common)
        else:
            r = lib.MarketOrderRequest(**common)
        return self._checked(self._call(self._client().submit_order, order_data=r),
                             req.client_order_id)

    def place_bracket(self, req: BracketRequest) -> list[OrderStatus]:
        cid = req.client_order_id
        ids = (cid, f"{cid}-stop", f"{cid}-target")
        if self._raw(cid) is not None:
            return [s for s in (self.get_order(i) for i in ids) if s is not None]
        lib = self._mods()
        common = dict(
            symbol=req.symbol.upper(), qty=req.qty, client_order_id=cid, side=lib.OrderSide.BUY,
            time_in_force=lib.TimeInForce.DAY if req.tif == "day" else lib.TimeInForce.GTC,
            order_class=lib.OrderClass.BRACKET,
            take_profit=lib.TakeProfitRequest(limit_price=round_price(req.target_price)),
            stop_loss=lib.StopLossRequest(stop_price=round_price(req.stop_price)))
        if req.entry_type == "limit":
            r = lib.LimitOrderRequest(limit_price=round_price(req.entry_limit), **common)
        else:
            r = lib.MarketOrderRequest(**common)
        parent = self._call(self._client().submit_order, order_data=r)
        self._checked(parent, cid)
        return [self._status(parent, cid)] + [
            s for s in (self.get_order(ids[1]), self.get_order(ids[2])) if s is not None]

    def modify_stop(self, client_order_id: str, new_stop: float) -> OrderStatus:
        o = self._raw(client_order_id)
        if o is None:
            raise OrderNotFound(client_order_id)
        st = self._status(o, client_order_id)
        if st.type != "stop" or not st.state.is_open:
            raise OrderRejected(f"{client_order_id} is not an open stop order")
        lib = self._mods()
        new = self._call(self._client().replace_order_by_id, o.id,
                         lib.ReplaceOrderRequest(stop_price=round_price(new_stop)))
        return self._status(new, client_order_id)

    def cancel(self, client_order_id: str) -> None:
        o = self._raw(client_order_id)
        if o is None:
            raise OrderNotFound(client_order_id)
        if self._status(o, client_order_id).state.is_open:
            self._call(self._client().cancel_order_by_id, o.id)
            end = time.monotonic() + _CONFIRM_S             # the cancel is only a request
            while (self._status(self._raw(client_order_id), client_order_id).state.is_open
                   and time.monotonic() < end):
                time.sleep(0.25)

    # ---- helpers ---------------------------------------------------------
    def _by_client_id(self, cid: str):
        try:
            return self._client().get_order_by_client_id(cid)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return None
            raise _wrap(exc) from exc

    def _raw(self, cid: str):
        """The raw order for ``cid``; bracket legs are found through their parent."""
        for leg, otype in (("-stop", "stop"), ("-target", "limit")):
            if cid.endswith(leg):
                parent = self._by_client_id(cid[: -len(leg)])
                if parent is None:
                    return None
                for child in getattr(parent, "legs", None) or []:
                    if _val(child.order_type) == otype:
                        return child
                return None
        return self._by_client_id(cid)

    def _flat_raw(self, o):
        cid = o.client_order_id
        yield self._status(o, cid), o
        for child in getattr(o, "legs", None) or []:
            leg = "stop" if _val(child.order_type) == "stop" else "target"
            yield self._status(child, f"{cid}-{leg}"), child

    def _flat(self, o) -> list[OrderStatus]:
        return [st for st, _ in self._flat_raw(o)]

    def _checked(self, o, cid: str) -> OrderStatus:
        st = self._status(o, cid)
        if st.state is OrderState.REJECTED:
            raise OrderRejected(f"Alpaca rejected {cid}")
        return st

    @staticmethod
    def _status(o, cid: str) -> OrderStatus:
        filled = int(float(o.filled_qty or 0))
        return OrderStatus(
            client_order_id=cid, broker_order_id=str(o.id), symbol=o.symbol,
            side="buy" if _val(o.side) == "buy" else "sell", qty=int(float(o.qty or 0)),
            filled_qty=filled, avg_fill_price=_f(o.filled_avg_price) if filled else None,
            state=_state(_val(o.status)), type=_TYPES.get(_val(o.order_type), "market"),
            limit_price=_f(o.limit_price), stop_price=_f(o.stop_price),
            active=_val(o.status) not in _LEAVING)
