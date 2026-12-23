"""Copy virtual-book trades to a real (or paper) broker account.

The virtual book stays the source of truth for judging the algorithm. The router
only mirrors chosen trades, sized down to the account's limits, and never raises
into its caller: every outcome is a :class:`RouteResult` the caller can log.

Not wired into the radar worker yet. Calling it from the bot paths changes *how
bots execute*, so that wiring ships in its own ``[ALGO]`` PR (see CLAUDE.md).

Id convention (no extra table needed to find a trade's orders):
    entry   sa-<trade id>
    stop    sa-<trade id>-stop      target  sa-<trade id>-target
    exit    sa-<trade id>-exit
"""
from __future__ import annotations

import logging
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

import pandas as pd

from .. import costs
from ..data.market_session import Session, classify
from .base import (
    Broker, BracketRequest, BrokerError, Fill, OrderNotFound, OrderRequest, OrderStatus, leg_id,
)
from .config import RouterSettings

log = logging.getLogger(__name__)

ID_PREFIX = "sa-"


def entry_id(trade_id: str) -> str:
    return f"{ID_PREFIX}{trade_id}"


def exit_id(trade_id: str) -> str:
    return f"{ID_PREFIX}{trade_id}-exit"


@dataclass(frozen=True)
class RouteResult:
    action: str                          # placed | modified | closed | skipped | failed
    reason: str = ""
    orders: tuple[OrderStatus, ...] = field(default_factory=tuple)


def plan_qty(stake: float, entry: float, max_order_usd: float) -> int:
    """Whole shares for ``min(stake, max_order_usd)`` at ``entry``."""
    if not entry or entry <= 0:
        return 0
    return int(math.floor(min(float(stake), float(max_order_usd)) / float(entry) + 1e-9))


def realized_today(fills: list[Fill]) -> float:
    """Net $ of today's round trips that are flat again (open lots are ignored)."""
    by_sym: dict[str, list[Fill]] = defaultdict(list)
    for f in fills:
        by_sym[f.symbol].append(f)
    total = 0.0
    for fs in by_sym.values():
        bought = sum(f.qty for f in fs if f.side == "buy")
        sold = sum(f.qty for f in fs if f.side == "sell")
        if bought and bought == sold:
            total += (sum(f.qty * f.price for f in fs if f.side == "sell")
                      - sum(f.qty * f.price for f in fs if f.side == "buy")
                      - sum(f.commission for f in fs))
    return total


def _et_day_start(now: float) -> float:
    ts = pd.Timestamp(now, unit="s", tz="UTC").tz_convert("America/New_York")
    return ts.normalize().timestamp()


class Router:
    def __init__(self, broker: Broker, settings: RouterSettings | None = None, clock=time.time):
        self.broker = broker
        self.settings = settings or RouterSettings.from_env()
        self.clock = clock

    # ---- decisions about mirroring (limits, not trading logic) ----------
    def wants(self, trade: dict) -> bool:
        s = self.settings
        return s.enabled and trade.get("trader") in s.traders

    def _skip(self, reason: str) -> RouteResult:
        log.info("broker router skipped: %s", reason)
        return RouteResult("skipped", reason)

    # ---- events from the virtual book -----------------------------------
    def on_open(self, trade: dict) -> RouteResult:
        """A virtual position became open: place a bracket for it."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        if trade.get("status") != "open":
            return self._skip(f"trade status is {trade.get('status')!r}, not open")
        now = float(self.clock())
        if not self.settings.allow_outside_rth and classify(
                pd.Timestamp(now, unit="s", tz="UTC")) is not Session.REGULAR:
            return self._skip("outside regular trading hours")
        entry, stop, target = (float(trade[k]) for k in ("entry", "stop", "target"))
        qty = plan_qty(trade.get("stake") or self.settings.max_order_usd, entry,
                       self.settings.max_order_usd)
        if qty < 1:
            return self._skip(f"max order ${self.settings.max_order_usd:.0f} buys no whole share")
        # The fee is fixed, so an order smaller than the virtual stake needs a further target.
        worth = costs.entry_check(entry, stop, target, qty * entry)
        if not worth.ok:
            return self._skip(f"not worth the fee: {worth.reason}")
        try:
            today = self.broker.fills(_et_day_start(now))
            loss = realized_today(today)
            if loss <= -self.settings.daily_loss_limit_usd:
                return self._skip(f"daily loss limit hit ({loss:.2f} USD)")
            acct = self.broker.account()
            spendable = acct.settled_cash if acct.settled_cash is not None else acct.cash
            if qty * entry > spendable:
                return self._skip(f"needs ${qty * entry:.2f}, settled cash ${spendable:.2f}")
            orders = self.broker.place_bracket(BracketRequest(
                client_order_id=entry_id(trade["id"]), symbol=trade["ticker"], qty=qty,
                stop_price=stop, target_price=target))
        except (BrokerError, ValueError) as exc:     # unavailable, rejected, bad prices
            return self._failed(trade, exc)
        return RouteResult("placed", f"{qty} sh", tuple(orders))

    def on_stop_moved(self, trade: dict) -> RouteResult:
        """The virtual stop moved (managed exits): move the broker stop too."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        sid = leg_id(entry_id(trade["id"]), "stop")
        try:
            st = self.broker.get_order(sid)
            if st is None or not st.state.is_open:
                return self._skip("no open broker stop for this trade")
            return RouteResult("modified", "", (self.broker.modify_stop(sid, float(trade["stop"])),))
        except (BrokerError, ValueError) as exc:
            return self._failed(trade, exc)

    def on_close(self, trade: dict) -> RouteResult:
        """The virtual position closed: cancel what's working, sell what's left."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        eid = entry_id(trade["id"])
        try:
            entry = self.broker.get_order(eid)
            if entry is None:
                return self._skip("trade was never placed at the broker")
            sold = 0
            for leg in ("stop", "target"):
                st = self.broker.get_order(leg_id(eid, leg))
                if st is None:
                    continue
                sold += st.filled_qty
                if st.state.is_open:
                    self._cancel_quietly(st.client_order_id)
            if entry.state.is_open:
                self._cancel_quietly(eid)
            remaining = entry.filled_qty - sold
            if remaining <= 0:
                return RouteResult("closed", "already flat at the broker")
            out = self.broker.place(OrderRequest(exit_id(trade["id"]), trade["ticker"], "sell",
                                                 remaining, "market"))
            return RouteResult("closed", f"sold {remaining} sh", (out,))
        except (BrokerError, ValueError) as exc:
            return self._failed(trade, exc)

    def status(self, trade: dict) -> dict[str, OrderStatus | None]:
        """Broker state of every order that belongs to ``trade``."""
        eid = entry_id(trade["id"])
        ids = {"entry": eid, "stop": leg_id(eid, "stop"), "target": leg_id(eid, "target"),
               "exit": exit_id(trade["id"])}
        return {k: self.broker.get_order(v) for k, v in ids.items()}

    # ---- helpers ---------------------------------------------------------
    def _cancel_quietly(self, cid: str) -> None:
        try:
            self.broker.cancel(cid)
        except OrderNotFound:
            pass

    @staticmethod
    def _failed(trade: dict, exc: Exception) -> RouteResult:
        log.warning("broker router failed for %s %s: %s", trade.get("ticker"), trade.get("id"), exc)
        return RouteResult("failed", f"{type(exc).__name__}: {exc}")


__all__ = ["RouteResult", "Router", "entry_id", "exit_id", "plan_qty", "realized_today"]
