"""Each user's broker account: connection settings, linked bots, and the last status.

The Broker page saves settings here; the radar worker reads them, connects, and
writes what it saw back with ``save_status``. Nothing here places an order.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from stockanalyzer import traders
from stockanalyzer.brokers.config import RouterSettings, _flag
from stockanalyzer.db.repositories.broker_accounts import BrokerAccountRepository

_REPOSITORY = BrokerAccountRepository()

SUPPORTED = ("ibkr",)           # brokers the page can connect today
DEFAULTS = {
    "broker": "ibkr", "mode": "paper", "ibkr_account": "", "ibkr_host": None,
    "ibkr_port": None, "ibkr_client_id": None, "copy_enabled": False,
    "linked_traders": [], "max_order_usd": 300.0, "daily_loss_limit_usd": 30.0,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def linkable_traders() -> list[traders.Trader]:
    """Bots that still open trades (not retired, not the owner's own button)."""
    return [t for t in traders.registry() if t.live and t.category != traders.MANUAL]


def live_allowed(*, is_admin: bool, env=None) -> bool:
    env = os.environ if env is None else env
    return bool(is_admin) and _flag("BROKER_ALLOW_LIVE", env)


def server_caps(env=None) -> tuple[float, float]:
    """The server's hard limits (max order $, daily loss $); an account can only go lower."""
    s = RouterSettings.from_env(env)
    return s.max_order_usd, s.daily_loss_limit_usd


def validate(fields: dict, *, is_admin: bool, env=None) -> dict:
    """Clean a form submission, or raise ``ValueError`` with a message for the page."""
    out = {**DEFAULTS, **{k: v for k, v in fields.items() if k in DEFAULTS}}
    if out["broker"] not in SUPPORTED:
        raise ValueError(f"Only {', '.join(SUPPORTED).upper()} can be connected for now.")
    if out["mode"] not in ("paper", "live"):
        raise ValueError("Mode must be paper or live.")
    if out["mode"] == "live" and not live_allowed(is_admin=is_admin, env=env):
        raise ValueError("Live trading needs an admin account and BROKER_ALLOW_LIVE=1 on the server.")
    out["ibkr_account"] = str(out["ibkr_account"] or "").strip().upper()[:32]
    if out["ibkr_account"] and not out["ibkr_account"].isalnum():
        raise ValueError("The IBKR account id is letters and digits, e.g. DU1234567.")
    out["ibkr_host"] = (str(out["ibkr_host"]).strip() or None) if out["ibkr_host"] else None
    for key, lo, hi in (("ibkr_port", 1, 65535), ("ibkr_client_id", 0, 2**31 - 1)):
        value = out[key]
        if value in (None, ""):
            out[key] = None
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key.replace('ibkr_', '').replace('_', ' ')} must be a whole number.")
        if not lo <= value <= hi:
            raise ValueError(f"{key.replace('ibkr_', '').replace('_', ' ')} must be {lo}–{hi}.")
        out[key] = value
    max_cap, loss_cap = server_caps(env)
    for key, cap in (("max_order_usd", max_cap), ("daily_loss_limit_usd", loss_cap)):
        try:
            value = float(out[key])
        except (TypeError, ValueError):
            raise ValueError("Limits must be numbers.")
        if not 0 < value <= cap:
            raise ValueError(f"{key.replace('_usd', '').replace('_', ' ').capitalize()} "
                             f"must be above $0 and at most ${cap:,.0f} (server limit).")
        out[key] = value
    allowed = {t.name for t in linkable_traders()}
    linked = [str(t) for t in out["linked_traders"] or []]
    bad = sorted(set(linked) - allowed)
    if bad:
        raise ValueError(f"These bots can't be linked: {', '.join(bad)}.")
    out["linked_traders"] = sorted(set(linked))
    out["copy_enabled"] = bool(out["copy_enabled"])
    return out


def get(*, user_id: str) -> dict | None:
    return _REPOSITORY.get(user_id)


def save(fields: dict, *, user_id: str, is_admin: bool, env=None) -> dict:
    """Validate and store; asks the worker to check the connection right away."""
    account = _REPOSITORY.save(user_id, validate(fields, is_admin=is_admin, env=env))
    _REPOSITORY.request_check(user_id, _now())
    return account


def disconnect(*, user_id: str) -> None:
    _REPOSITORY.delete(user_id)


def request_check(*, user_id: str) -> bool:
    return _REPOSITORY.request_check(user_id, _now())


def status(*, user_id: str) -> dict | None:
    return _REPOSITORY.status(user_id)


def all_accounts() -> list[dict]:
    """Every saved account (the worker's poll list)."""
    return _REPOSITORY.all()


def save_status(*, user_id: str, connected: bool, detail: str, account: dict | None = None,
                positions: list[dict] | None = None, open_orders: list[dict] | None = None,
                checked_at: datetime | None = None) -> None:
    _REPOSITORY.save_status(user_id, checked_at=checked_at or _now(), connected=connected,
                            detail=detail, account=account, positions=positions or [],
                            open_orders=open_orders or [])
