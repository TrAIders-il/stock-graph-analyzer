"""Check every saved broker account and record what it shows, for the Broker page.

Runs inside the radar worker on its own thread (``poller_thread``): the app
container can't reach the broker gateway, the worker can. Read-only: it calls
``health``, ``account``, ``positions`` and ``open_orders``, never places or
changes an order. It never raises into the worker, and a slow or unreachable
gateway only delays this thread, never the radar cycle.

ib_async keeps one asyncio loop per thread, so every connector built here lives
and dies on the poller thread.
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Iterator

from .base import Broker, BrokerError
from .config import BrokerSettings

log = logging.getLogger(__name__)

POLL_INTERVAL_S = 60.0      # a saved account is checked at least this often
TICK_S = 5.0                # how quickly a "Check now" request is noticed


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _default_broker(settings: BrokerSettings) -> Broker:
    from . import get_broker
    return get_broker(settings)


def snapshot(broker: Broker) -> dict:
    """What the page shows: connection, account values, positions, open orders."""
    health = broker.health()
    out = {"connected": bool(health.connected), "detail": health.detail,
           "account": None, "positions": [], "open_orders": []}
    if not health.connected:
        return out
    try:
        out["account"] = asdict(broker.account())
        out["positions"] = [asdict(p) for p in broker.positions()]
        out["open_orders"] = [{**asdict(o), "state": o.state.value} for o in broker.open_orders()]
    except BrokerError as exc:
        out["connected"] = False
        out["detail"] = f"connected, but reading the account failed: {exc}"
    return out


class BrokerPoller:
    """Keeps one connector per account and refreshes each account's status row."""

    def __init__(self, *, load_accounts: Callable[[], list[dict]],
                 save_status: Callable[..., None],
                 make_broker: Callable[[BrokerSettings], Broker] = _default_broker,
                 clock: Callable[[], datetime] = _now,
                 interval_s: float = POLL_INTERVAL_S):
        self.load_accounts = load_accounts
        self.save_status = save_status
        self.make_broker = make_broker
        self.clock = clock
        self.interval_s = interval_s
        self._brokers: dict[str, tuple[BrokerSettings, Broker]] = {}
        self._last: dict[str, datetime] = {}

    def due(self, account: dict, now: datetime) -> bool:
        last = self._last.get(account["user_id"])
        if last is None:
            return True
        requested = account.get("check_requested_at")
        if requested is not None and requested > last:
            return True
        return (now - last).total_seconds() >= self.interval_s

    def poll_due(self) -> int:
        """Check the accounts that are due. Returns how many were checked."""
        try:
            accounts = self.load_accounts()
        except Exception:
            log.warning("broker poller could not load accounts", exc_info=True)
            return 0
        live_ids = {a["user_id"] for a in accounts}
        for user_id in list(self._brokers):
            if user_id not in live_ids:       # account removed on the page
                self._drop(user_id)
        checked = 0
        for account in accounts:
            now = self.clock()
            if self.due(account, now):
                self.poll_one(account, now)
                checked += 1
        return checked

    def poll_one(self, account: dict, now: datetime | None = None) -> dict:
        now = now or self.clock()
        user_id = account["user_id"]
        self._last[user_id] = now
        try:
            broker = self._broker_for(account)
            snap = snapshot(broker)
        except Exception as exc:          # config errors, library missing, anything else
            snap = {"connected": False, "detail": str(exc) or type(exc).__name__,
                    "account": None, "positions": [], "open_orders": []}
        try:
            self.save_status(user_id=user_id, checked_at=now, **snap)
        except Exception:
            log.warning("broker status not saved user=%s", user_id, exc_info=True)
        return snap

    def close(self) -> None:
        for user_id in list(self._brokers):
            self._drop(user_id)

    def _broker_for(self, account: dict) -> Broker:
        settings = BrokerSettings.from_account(account)
        held = self._brokers.get(account["user_id"])
        if held is not None and held[0] == settings:
            return held[1]
        self._drop(account["user_id"])
        broker = self.make_broker(settings)
        self._brokers[account["user_id"]] = (settings, broker)
        return broker

    def _drop(self, user_id: str) -> None:
        held = self._brokers.pop(user_id, None)
        if held is not None:
            try:
                held[1].close()
            except Exception:
                log.debug("broker close failed user=%s", user_id, exc_info=True)


@contextmanager
def poller_thread(stop: threading.Event, poller: BrokerPoller | None = None,
                  tick_s: float = TICK_S) -> Iterator[threading.Thread]:
    """Run ``poller`` on its own daemon thread until ``stop`` is set."""
    if poller is None:
        from stockanalyzer import brokeraccounts
        poller = BrokerPoller(load_accounts=brokeraccounts.all_accounts,
                              save_status=brokeraccounts.save_status)

    def run() -> None:
        try:
            while not stop.is_set():
                try:
                    poller.poll_due()
                except Exception:
                    log.warning("broker poll failed", exc_info=True)
                stop.wait(tick_s)
        finally:
            poller.close()

    thread = threading.Thread(target=run, name="broker-poller", daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        stop.set()
        thread.join(timeout=15)
