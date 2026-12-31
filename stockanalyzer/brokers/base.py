"""Broker-neutral types and the :class:`Broker` protocol.

Everything above this package (router, CLI, later the worker) talks to a broker
only through these types, so replacing IBKR with Alpaca or another broker is a
configuration change (``BROKER=...``), not a code change.

Orders are addressed by a ``client_order_id`` that *we* choose. It is the
idempotency key (placing the same id twice never creates a second order) and the
link back to the virtual-book trade. Bracket legs get derived ids
(:func:`leg_id`), so callers never need to store a broker's own order ids.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol, runtime_checkable

Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit", "stop"]
TIF = Literal["day", "gtc"]
Mode = Literal["paper", "live"]
Leg = Literal["stop", "target"]

MAX_CLIENT_ID_LEN = 48


class BrokerError(RuntimeError):
    """Base class for every broker failure."""


class BrokerConfigError(BrokerError):
    """Settings are missing or unsafe (e.g. live mode without the second switch)."""


class BrokerUnavailable(BrokerError):
    """The broker can't be reached right now (gateway down, weekly login pending).
    Safe to retry later."""


class OrderRejected(BrokerError):
    """The broker refused the order. Don't retry the same request."""


class OrderNotFound(BrokerError):
    """No order with this client_order_id is known to the broker."""


class OrderState(str, Enum):
    PENDING = "pending"            # accepted, working or waiting for its parent
    PARTIAL = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"

    @property
    def is_open(self) -> bool:
        return self in (OrderState.PENDING, OrderState.PARTIAL)


def leg_id(client_order_id: str, leg: Leg) -> str:
    """Client id of a bracket's exit leg: ``<entry id>-stop`` / ``<entry id>-target``."""
    return f"{client_order_id}-{leg}"


def round_price(price: float) -> float:
    """Round to the US-equity tick: $0.01 at or above $1, $0.0001 below."""
    p = float(price)
    if not math.isfinite(p) or p <= 0:
        raise ValueError(f"invalid price {price!r}")
    return round(p, 2) if p >= 1.0 else round(p, 4)


def _check_client_id(cid: str) -> None:
    if not cid or len(cid) > MAX_CLIENT_ID_LEN:
        raise ValueError(f"client_order_id must be 1..{MAX_CLIENT_ID_LEN} chars, got {cid!r}")


@dataclass(frozen=True)
class OrderRequest:
    client_order_id: str
    symbol: str
    side: Side
    qty: int
    type: OrderType = "market"
    limit_price: float | None = None
    stop_price: float | None = None
    tif: TIF = "day"
    outside_rth: bool = False

    def __post_init__(self) -> None:
        _check_client_id(self.client_order_id)
        if self.side not in ("buy", "sell"):
            raise ValueError(f"side must be buy or sell, got {self.side!r}")
        if int(self.qty) != self.qty or self.qty <= 0:
            raise ValueError(f"qty must be a positive whole number, got {self.qty!r}")
        if self.type == "limit" and self.limit_price is None:
            raise ValueError("a limit order needs limit_price")
        if self.type == "stop" and self.stop_price is None:
            raise ValueError("a stop order needs stop_price")
        if self.type not in ("market", "limit", "stop"):
            raise ValueError(f"unknown order type {self.type!r}")


@dataclass(frozen=True)
class BracketRequest:
    """A long entry with a protective stop and a profit target.

    The two exits are one-cancels-other and only become active once the entry
    fills. Leg ids are ``leg_id(client_order_id, "stop" | "target")``."""
    client_order_id: str
    symbol: str
    qty: int
    stop_price: float
    target_price: float
    entry_type: Literal["market", "limit"] = "market"
    entry_limit: float | None = None
    tif: TIF = "day"

    def __post_init__(self) -> None:
        _check_client_id(leg_id(self.client_order_id, "target"))
        if int(self.qty) != self.qty or self.qty <= 0:
            raise ValueError(f"qty must be a positive whole number, got {self.qty!r}")
        if self.entry_type == "limit" and self.entry_limit is None:
            raise ValueError("a limit entry needs entry_limit")
        if not self.stop_price < self.target_price:
            raise ValueError("stop_price must be below target_price for a long bracket")
        if self.entry_limit is not None and not (
                self.stop_price < self.entry_limit < self.target_price):
            raise ValueError("entry_limit must sit between stop_price and target_price")


@dataclass(frozen=True)
class OrderStatus:
    client_order_id: str
    broker_order_id: str
    symbol: str
    side: Side
    qty: int
    filled_qty: int
    avg_fill_price: float | None
    state: OrderState
    type: OrderType
    limit_price: float | None = None
    stop_price: float | None = None
    active: bool = True


@dataclass(frozen=True)
class Fill:
    client_order_id: str
    symbol: str
    side: Side
    qty: int
    price: float
    commission: float | None
    ts: float
    execution_id: str = ""


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: int
    avg_cost: float
    mark: float | None = None      # the broker's current price, None when it gives none


@dataclass(frozen=True)
class Account:
    account_id: str
    currency: str
    cash: float
    settled_cash: float | None     # None when the broker doesn't report it
    buying_power: float
    equity: float
    mode: Mode


@dataclass(frozen=True)
class Health:
    broker: str
    mode: Mode
    connected: bool
    detail: str = ""


@runtime_checkable
class Broker(Protocol):
    """What every broker connector implements. Connectors only execute or raise:
    no sizing, no gating, no decisions."""

    name: str
    mode: Mode

    def health(self) -> Health: ...
    def account(self) -> Account: ...
    def positions(self) -> list[Position]: ...
    def open_orders(self) -> list[OrderStatus]: ...
    def get_order(self, client_order_id: str) -> OrderStatus | None: ...
    def place(self, req: OrderRequest) -> OrderStatus: ...
    def place_bracket(self, req: BracketRequest) -> list[OrderStatus]: ...
    def modify_stop(self, client_order_id: str, new_stop: float) -> OrderStatus: ...
    def cancel(self, client_order_id: str) -> None: ...
    def fills(self, since_ts: float) -> list[Fill]: ...
    def close(self) -> None: ...
