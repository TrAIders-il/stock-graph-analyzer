"""Broker settings, read from the environment.

Switching broker is one variable: ``BROKER=ibkr`` / ``alpaca`` / ``sim``.
Live trading needs two switches: ``BROKER_MODE=live`` **and**
``BROKER_ALLOW_LIVE=1``; anything else stays on paper.

Secrets (Alpaca keys) come from the environment only, never from the database
or the repository. IBKR needs no secret here: the login lives in the IB Gateway
container.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .base import BrokerConfigError, Mode

BROKERS = ("sim", "ibkr", "alpaca")

# IB Gateway API ports. The gnzsnz/ib-gateway image relays 4004 (paper) and
# 4003 (live) to other containers; a desktop Gateway listens on 4002 / 4001.
IBKR_DEFAULT_PORT = {"paper": 4002, "live": 4001}


def _flag(name: str, env) -> bool:
    return str(env.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class BrokerSettings:
    broker: str = "sim"
    mode: Mode = "paper"
    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = IBKR_DEFAULT_PORT["paper"]
    ibkr_client_id: int = 17
    ibkr_account: str = ""
    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""

    @classmethod
    def from_env(cls, env=None) -> "BrokerSettings":
        env = os.environ if env is None else env
        broker = str(env.get("BROKER", "sim")).strip().lower() or "sim"
        if broker not in BROKERS:
            raise BrokerConfigError(f"BROKER must be one of {', '.join(BROKERS)}, got {broker!r}")
        mode = str(env.get("BROKER_MODE", "paper")).strip().lower() or "paper"
        if mode not in ("paper", "live"):
            raise BrokerConfigError(f"BROKER_MODE must be paper or live, got {mode!r}")
        if mode == "live" and not _flag("BROKER_ALLOW_LIVE", env):
            raise BrokerConfigError("BROKER_MODE=live also needs BROKER_ALLOW_LIVE=1")
        port_raw = str(env.get("IBKR_PORT", "")).strip()
        try:
            port = int(port_raw) if port_raw else IBKR_DEFAULT_PORT[mode]
            client_id = int(str(env.get("IBKR_CLIENT_ID", "17")).strip() or 17)
        except ValueError as exc:
            raise BrokerConfigError(f"IBKR_PORT / IBKR_CLIENT_ID must be integers: {exc}") from exc
        return cls(
            broker=broker, mode=mode,  # type: ignore[arg-type]
            ibkr_host=str(env.get("IBKR_HOST", "127.0.0.1")).strip() or "127.0.0.1",
            ibkr_port=port, ibkr_client_id=client_id,
            ibkr_account=str(env.get("IBKR_ACCOUNT", "")).strip(),
            alpaca_api_key=str(env.get("ALPACA_API_KEY", "")).strip(),
            alpaca_secret_key=str(env.get("ALPACA_SECRET_KEY", "")).strip(),
        )

    @classmethod
    def from_account(cls, account: dict, env=None) -> "BrokerSettings":
        """Settings for a user's saved broker account (``brokeraccounts``).

        Empty host / port / client id fall back to the server's ``IBKR_*`` variables,
        so the same saved account works on the desktop and in Docker. Live still
        needs ``BROKER_ALLOW_LIVE=1`` on the server."""
        env = os.environ if env is None else env
        broker = str(account.get("broker") or "ibkr").lower()
        mode = str(account.get("mode") or "paper").lower()
        base = cls.from_env({**dict(env), "BROKER": broker, "BROKER_MODE": mode})
        return cls(
            broker=base.broker, mode=base.mode,
            ibkr_host=account.get("ibkr_host") or base.ibkr_host,
            ibkr_port=int(account.get("ibkr_port") or base.ibkr_port),
            ibkr_client_id=int(account["ibkr_client_id"]
                               if account.get("ibkr_client_id") is not None
                               else base.ibkr_client_id),
            ibkr_account=account.get("ibkr_account") or base.ibkr_account,
            alpaca_api_key=base.alpaca_api_key, alpaca_secret_key=base.alpaca_secret_key,
        )


@dataclass(frozen=True)
class RouterSettings:
    """Which virtual-book trades get copied to the broker, and the hard limits."""
    enabled: bool = False
    traders: frozenset[str] = frozenset()
    max_order_usd: float = 300.0
    daily_loss_limit_usd: float = 30.0
    allow_outside_rth: bool = False
    # How far below its stop a sale is assumed to fill when the loss limit is checked (0.02 =
    # 2%). 0 assumes it fills at the stop, so a gap can then lose more than the limit.
    gap_stress: float = 0.0

    @classmethod
    def from_env(cls, env=None) -> "RouterSettings":
        env = os.environ if env is None else env
        traders = frozenset(t.strip() for t in str(env.get("BROKER_MIRROR_TRADERS", "")).split(",")
                            if t.strip())
        try:
            max_usd = float(str(env.get("BROKER_MAX_ORDER_USD", "300")).strip() or 300)
            loss = float(str(env.get("BROKER_DAILY_LOSS_LIMIT_USD", "30")).strip() or 30)
            gap = float(str(env.get("BROKER_GAP_STRESS_PCT", "0")).strip() or 0) / 100
        except ValueError as exc:
            raise BrokerConfigError(f"broker limits must be numbers: {exc}") from exc
        if max_usd <= 0 or loss <= 0:
            raise BrokerConfigError("BROKER_MAX_ORDER_USD and BROKER_DAILY_LOSS_LIMIT_USD must be > 0")
        if not 0 <= gap < 1:
            raise BrokerConfigError("BROKER_GAP_STRESS_PCT must be from 0 to below 100")
        return cls(enabled=_flag("BROKER_TRADING_ENABLED", env), traders=traders,
                   max_order_usd=max_usd, daily_loss_limit_usd=loss,
                   allow_outside_rth=_flag("BROKER_ALLOW_OUTSIDE_RTH", env), gap_stress=gap)

    @classmethod
    def from_account(cls, account: dict, env=None) -> "RouterSettings":
        """Limits for a user's saved account. Copying needs the account's own switch
        **and** the server kill switch ``BROKER_TRADING_ENABLED=1``; the account's
        limits can only be lower than the server's."""
        server = cls.from_env(env)
        return cls(
            enabled=server.enabled and bool(account.get("copy_enabled")),
            traders=frozenset(account.get("linked_traders") or ()),
            max_order_usd=min(float(account.get("max_order_usd") or server.max_order_usd),
                              server.max_order_usd),
            daily_loss_limit_usd=min(float(account.get("daily_loss_limit_usd")
                                           or server.daily_loss_limit_usd),
                                     server.daily_loss_limit_usd),
            allow_outside_rth=server.allow_outside_rth, gap_stress=server.gap_stress,
        )
