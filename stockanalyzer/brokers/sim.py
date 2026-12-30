"""In-memory broker for tests, replays and dry runs.

Prices come from :meth:`SimBroker.set_price`; resting orders are checked on each
price update. Stops fill at the triggering quote. Limits respect price improvement.
It does not track settlement: ``settled_cash`` is None and the router works it out.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .base import (
    Account, BracketRequest, Fill, Health, Mode, OrderNotFound, OrderRejected, OrderRequest,
    OrderState, OrderStatus, Position, leg_id, round_price,
)


@dataclass
class _Order:
    req: OrderRequest
    broker_order_id: str
    state: OrderState = OrderState.PENDING
    filled_qty: int = 0
    avg_fill_price: float | None = None
    parent: str | None = None          # entry id; legs wait for it to fill
    oca: str | None = None             # legs of one bracket share a group
    active: bool = True

    def status(self) -> OrderStatus:
        r = self.req
        return OrderStatus(client_order_id=r.client_order_id, broker_order_id=self.broker_order_id,
                           symbol=r.symbol, side=r.side, qty=r.qty, filled_qty=self.filled_qty,
                           avg_fill_price=self.avg_fill_price, state=self.state, type=r.type,
                           limit_price=r.limit_price, stop_price=r.stop_price, active=self.active)


@dataclass
class SimBroker:
    cash: float = 1000.0
    mode: Mode = "paper"
    commission_per_order: float | None = None
    clock: object = time.time
    name: str = "sim"
    _prices: dict[str, float] = field(default_factory=dict)
    _orders: dict[str, _Order] = field(default_factory=dict)
    _fills: list[Fill] = field(default_factory=list)
    _positions: dict[str, tuple[int, float]] = field(default_factory=dict)
    _seq: int = 0

    def _fee(self, qty):
        from ..costs import order_fee
        return order_fee(qty) if self.commission_per_order is None else self.commission_per_order

    # ---- market ----------------------------------------------------------
    def set_price(self, symbol: str, price: float) -> list[Fill]:
        """Move the market and fill whatever this price triggers."""
        sym = symbol.upper()
        if not 0 < float(price) < float("inf"):
            raise ValueError("invalid market price")
        self._prices[sym] = float(price)
        before = len(self._fills)
        for o in list(self._orders.values()):
            if o.req.symbol == sym and o.active and o.state.is_open:
                self._try_fill(o)
        return self._fills[before:]

    # ---- Broker protocol -------------------------------------------------
    def health(self) -> Health:
        return Health(broker=self.name, mode=self.mode, connected=True, detail="in-memory")

    def account(self) -> Account:
        equity = self.cash + sum(q * self._prices.get(s, c) for s, (q, c) in self._positions.items())
        return Account(account_id="SIM", currency="USD", cash=round(self.cash, 2),
                       settled_cash=None, buying_power=round(self.cash, 2),
                       equity=round(equity, 2), mode=self.mode)

    def positions(self) -> list[Position]:
        return [Position(symbol=s, qty=q, avg_cost=round(c, 4), mark=self._prices.get(s))
                for s, (q, c) in sorted(self._positions.items()) if q]

    def open_orders(self) -> list[OrderStatus]:
        return [o.status() for o in self._orders.values() if o.state.is_open]

    def get_order(self, client_order_id: str) -> OrderStatus | None:
        o = self._orders.get(client_order_id)
        return o.status() if o else None

    def place(self, req: OrderRequest) -> OrderStatus:
        if req.client_order_id in self._orders:            # idempotent retry
            return self._orders[req.client_order_id].status()
        req = self._normalize(req)
        if req.type == "market" and req.symbol not in self._prices:
            raise OrderRejected(f"no price for {req.symbol}")
        self._check_cash(req)
        o = self._new(req)
        self._try_fill(o)
        return o.status()

    def place_bracket(self, req: BracketRequest) -> list[OrderStatus]:
        cid = req.client_order_id
        if cid in self._orders:
            return [self._orders[c].status()
                    for c in (cid, leg_id(cid, "stop"), leg_id(cid, "target")) if c in self._orders]
        sym = req.symbol.upper()
        entry = OrderRequest(cid, sym, "buy", req.qty, req.entry_type, limit_price=req.entry_limit,
                             tif=req.tif)
        if entry.type == "market" and sym not in self._prices:
            raise OrderRejected(f"no price for {sym}")
        self._check_cash(self._normalize(entry))
        stop = OrderRequest(leg_id(cid, "stop"), sym, "sell", req.qty, "stop",
                            stop_price=req.stop_price, tif="gtc")
        target = OrderRequest(leg_id(cid, "target"), sym, "sell", req.qty, "limit",
                              limit_price=req.target_price, tif="gtc")
        e = self._new(self._normalize(entry))
        for leg in (stop, target):
            self._new(self._normalize(leg), parent=cid, oca=cid, active=False)
        self._try_fill(e)
        return [self._orders[c].status() for c in (cid, stop.client_order_id, target.client_order_id)]

    def modify_stop(self, client_order_id: str, new_stop: float) -> OrderStatus:
        o = self._orders.get(client_order_id)
        if o is None:
            raise OrderNotFound(client_order_id)
        if o.req.type != "stop" or not o.state.is_open:
            raise OrderRejected(f"{client_order_id} is not an open stop order")
        o.req = OrderRequest(**{**o.req.__dict__, "stop_price": round_price(new_stop)})
        if o.active:
            self._try_fill(o)
        return o.status()

    def cancel(self, client_order_id: str) -> None:
        o = self._orders.get(client_order_id)
        if o is None:
            raise OrderNotFound(client_order_id)
        if o.state.is_open:
            o.state = OrderState.CANCELLED
        for child in self._orders.values():                # cancelling an entry kills its legs
            if child.parent == client_order_id and child.state.is_open:
                child.state = OrderState.CANCELLED

    def fills(self, since_ts: float) -> list[Fill]:
        return [f for f in self._fills if f.ts >= since_ts]

    def close(self) -> None:
        return None

    # ---- internals -------------------------------------------------------
    @staticmethod
    def _normalize(req: OrderRequest) -> OrderRequest:
        d = dict(req.__dict__)
        d["symbol"] = req.symbol.upper()
        for k in ("limit_price", "stop_price"):
            if d[k] is not None:
                d[k] = round_price(d[k])
        return OrderRequest(**d)

    def _new(self, req: OrderRequest, parent=None, oca=None, active=True) -> _Order:
        self._seq += 1
        o = _Order(req=req, broker_order_id=f"SIM{self._seq}", parent=parent, oca=oca,
                   active=active)
        self._orders[req.client_order_id] = o
        return o

    def _check_cash(self, req: OrderRequest) -> None:
        if req.side != "buy":
            held = self._positions.get(req.symbol, (0, 0.0))[0]
            if held < req.qty:
                raise OrderRejected(f"sell {req.qty} {req.symbol} but only {held} held")
            return
        px = req.limit_price or req.stop_price or self._prices.get(req.symbol)
        cost = req.qty * float(px) + self._fee(req.qty)
        reserved = sum((o.req.qty - o.filled_qty) * o.req.limit_price + self._fee(o.req.qty)
                       for o in self._orders.values() if o.state.is_open and
                       o.req.side == "buy" and o.req.limit_price)
        if cost + reserved > self.cash + 1e-9:
            raise OrderRejected(f"needs ${cost:.2f}, cash ${self.cash:.2f}")

    def _try_fill(self, o: _Order) -> None:
        px = self._prices.get(o.req.symbol)
        if px is None or not o.active or not o.state.is_open:
            return
        r = o.req
        fill_px = None
        if r.type == "market":
            fill_px = px
        elif r.type == "limit":
            if (r.side == "buy" and px <= r.limit_price) or (r.side == "sell" and px >= r.limit_price):
                fill_px = px
        elif r.type == "stop":
            if (r.side == "sell" and px <= r.stop_price) or (r.side == "buy" and px >= r.stop_price):
                fill_px = px
        if fill_px is not None:
            self._fill(o, fill_px)

    def _fill(self, o: _Order, price: float) -> None:
        r = o.req
        qty, avg = self._positions.get(r.symbol, (0, 0.0))
        if r.side == "buy":
            self.cash -= r.qty * price + self._fee(r.qty)
            new_qty = qty + r.qty
            avg = (qty * avg + r.qty * price) / new_qty
        else:
            self.cash += r.qty * price - self._fee(r.qty)
            new_qty = qty - r.qty
            if new_qty == 0:
                avg = 0.0
        self._positions[r.symbol] = (new_qty, avg)
        o.state, o.filled_qty, o.avg_fill_price = OrderState.FILLED, r.qty, price
        self._fills.append(Fill(client_order_id=r.client_order_id, symbol=r.symbol, side=r.side,
                                qty=r.qty, price=price, commission=self._fee(r.qty),
                                ts=float(self.clock()), execution_id=r.client_order_id))
        for other in self._orders.values():
            if other.parent == r.client_order_id:              # entry filled → arm the legs
                other.active = True
            elif o.oca and other.oca == o.oca and other is not o and other.state.is_open:
                other.state = OrderState.CANCELLED             # one exit filled → cancel the other
        for other in list(self._orders.values()):
            if other.parent == r.client_order_id:
                self._try_fill(other)
