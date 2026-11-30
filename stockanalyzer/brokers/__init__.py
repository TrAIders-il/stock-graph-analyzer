"""Broker connectors behind one interface.

    from stockanalyzer.brokers import get_broker
    broker = get_broker()          # BROKER=sim|ibkr|alpaca, BROKER_MODE=paper|live
    broker.health()

Nothing outside this package imports ``ib_async`` or ``alpaca``; those
libraries are optional (``pip install .[brokers]``) and only loaded when that
connector is used. See ``docs/brokers.md`` and
``docs/decisions/2026-11-29-broker-choice.md``.
"""
from __future__ import annotations

from .base import (
    Account, Broker, BracketRequest, BrokerConfigError, BrokerError, BrokerUnavailable, Fill,
    Health, OrderNotFound, OrderRejected, OrderRequest, OrderState, OrderStatus, Position,
    leg_id, round_price,
)
from .config import BrokerSettings, RouterSettings

__all__ = [
    "Account", "Broker", "BracketRequest", "BrokerConfigError", "BrokerError",
    "BrokerSettings", "BrokerUnavailable", "Fill", "Health", "OrderNotFound", "OrderRejected",
    "OrderRequest", "OrderState", "OrderStatus", "Position", "RouterSettings", "get_broker",
    "leg_id", "round_price",
]


def get_broker(settings: BrokerSettings | None = None) -> Broker:
    """Build the configured connector. It connects lazily, on the first call."""
    s = settings or BrokerSettings.from_env()
    if s.broker == "ibkr":
        from .ibkr import IBKRBroker
        return IBKRBroker(host=s.ibkr_host, port=s.ibkr_port, client_id=s.ibkr_client_id,
                          mode=s.mode, account=s.ibkr_account)
    if s.broker == "alpaca":
        from .alpaca import AlpacaBroker
        return AlpacaBroker(api_key=s.alpaca_api_key, secret_key=s.alpaca_secret_key, mode=s.mode)
    from .sim import SimBroker
    return SimBroker(mode=s.mode)
