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
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, replace

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError

from .. import costs
from ..data.market_session import Session, classify
from .base import (
    Broker, BracketRequest, BrokerError, Fill, OrderNotFound, OrderRequest, OrderStatus, leg_id, round_price,
)
from . import ledger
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
    if not all(math.isfinite(x) and x > 0 for x in (stake, entry, max_order_usd)):
        return 0
    return int(math.floor(min(float(stake), float(max_order_usd)) / float(entry) + 1e-9))


def _costed(fills):
    """Apply a single estimated minimum to a partially reported order."""
    groups = defaultdict(list)
    seen = {}
    for fill in fills:
        if fill.execution_id and fill.execution_id in seen:
            if seen[fill.execution_id] != fill:
                raise ValueError("conflicting execution data")
            continue
        if fill.execution_id:
            seen[fill.execution_id] = fill
        groups[fill.client_order_id].append(fill)
    for group in groups.values():
        pending = sum(f.qty for f in group if f.commission is None)
        if not pending:
            yield from group
            continue
        paid = sum(f.commission or 0 for f in group)
        estimate = max(0, costs.order_fee(sum(f.qty for f in group)) - paid)
        for fill in group:
            yield replace(fill, commission=estimate * fill.qty / pending) if fill.commission is None else fill


def realized(fills: list[Fill], since=0.0) -> costs.PnL:
    """What the shares sold since ``since`` made, from the broker's own executions:
    chronological FIFO including carry-in, commissions pro rata to the shares sold. These
    are ACTUAL costs. The spread and slippage are already inside the fill prices, so the
    modeled drag of the paper book is never added."""
    lots = defaultdict(deque)
    total = gross = 0.0
    for f in sorted(_costed(fills), key=lambda x: getattr(x, "ts", 0)):
        if (not all(math.isfinite(x) for x in (f.qty, f.price, f.commission))
                or f.qty <= 0 or f.price <= 0 or f.side not in ("buy", "sell")):
            raise ValueError("invalid execution")
        book = lots[f.symbol]
        if f.side == "buy":
            book.append([f.qty, f.price + f.commission / f.qty, f.price])
            continue
        left = f.qty
        while left:
            if not book:
                raise ValueError(f"missing opening lots for {f.symbol}")
            qty = min(left, book[0][0])
            if getattr(f, "ts", 0) >= since:
                total += qty * (f.price - f.commission / f.qty - book[0][1])
                gross += qty * (f.price - book[0][2])
            book[0][0] -= qty
            left -= qty
            if not book[0][0]:
                book.popleft()
    basis = costs.ACTUAL if all(f.commission is not None for f in fills) else costs.ESTIMATED
    return costs.PnL(basis, gross, gross - total, 0.0, total)


def realized_today(fills: list[Fill], since=0.0) -> float:
    """The net dollars of ``realized``, for the daily loss limit."""
    return realized(fills, since).net_usd


_ROUTING = threading.RLock()


def _et_day_start(now: float) -> float:
    ts = pd.Timestamp(now, unit="s", tz="UTC").tz_convert("America/New_York")
    return ts.normalize().timestamp()


class Router:
    """One user's broker account. ``user_id`` owns the ETF links that say which held tickers
    share an underlying; without it nothing is added while anything is held."""

    def __init__(self, broker: Broker, settings: RouterSettings | None = None, clock=time.time,
                 *, user_id: str | None = None):
        self.broker = broker
        self.settings = settings or RouterSettings.from_env()
        self.clock = clock
        self.user_id = user_id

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
        try:
            with _ROUTING:
                if self.broker.name == "sim":
                    return self._reserve_and_open(trade)
                acct = self.broker.account()
                key = f"{self.broker.name}/{acct.mode}/{acct.account_id}"
                with ledger.account_lock(key) as book:
                    return self._reserve_and_open(trade, book)
        except (BrokerError, TypeError, ValueError, KeyError, OSError, SQLAlchemyError) as exc:
            return self._failed(trade, exc)

    def _confirm_pending(self, book) -> bool:
        """Is every order this account sent accounted for? One the broker now shows, with its
        stop when it filled, is confirmed here. One it does not know stays in doubt."""
        pending = book.pending
        if pending is None:
            return True
        seen = self.broker.get_order(pending)
        if seen is None:
            return False
        if seen.filled_qty:
            stop = self.broker.get_order(leg_id(pending, "stop"))
            if (not stop or not stop.active or not stop.state.is_open or stop.type != "stop"
                    or stop.symbol != seen.symbol or stop.side != "sell"
                    or not stop.stop_price or stop.qty - stop.filled_qty != seen.filled_qty):
                return False
        elif seen.state.is_open:
            stop = self.broker.get_order(leg_id(pending, "stop"))
            if (not stop or not stop.state.is_open or stop.type != "stop" or stop.qty != seen.qty
                    or stop.symbol != seen.symbol or stop.side != "sell" or not stop.stop_price):
                return False
        ledger.acknowledge(book, pending)
        return True

    def _reserve_and_open(self, trade, book=None):
        now = float(self.clock())
        if not self.settings.allow_outside_rth and classify(
                pd.Timestamp(now, unit="s", tz="UTC")) is not Session.REGULAR:
            return self._skip("outside regular trading hours")
        if book is not None:
            stamp = (trade.get("snapshot") or {}).get("quote_ts")
            if not stamp or not 0 <= now - float(stamp) <= 60:
                return self._skip("missing or stale broker quote")
        entry, stop, target = (round_price(trade[k]) for k in ("entry", "stop", "target"))
        qty = plan_qty(trade.get("stake", self.settings.max_order_usd), entry,
                       self.settings.max_order_usd)
        if qty < 1:
            return self._skip(f"max order ${self.settings.max_order_usd:.0f} buys no whole share")
        # Recheck the economics at the actual whole-share quantity.
        worth = costs.entry_check(entry, stop, target, qty * entry)
        if not worth.ok:
            return self._skip(f"not worth the fee: {worth.reason}")
        try:
            acct = self.broker.account()
            if not math.isfinite(self.settings.daily_loss_limit_usd) or acct.currency != "USD":
                return self._skip("invalid account or risk budget")
            if self.broker.get_order(entry_id(trade["id"])) is not None:
                return self._skip("entry already submitted")
            positions = self.broker.positions()
            working = self.broker.open_orders()
            fills = self.broker.fills(0)
            day_start = _et_day_start(now)
            loss = 0.0
            if book is not None:
                if not self._confirm_pending(book):
                    return self._skip("unconfirmed submission requires broker reconciliation")
                fills = ledger.reconcile(book, fills, positions)
                if any(f.ts > now for f in fills):
                    raise ValueError("future execution timestamp")
            loss += realized_today(fills, day_start)
            # Do not use unrealized gains to offset realized losses.
            unrealized = acct.equity - acct.cash - sum(p.qty * p.avg_cost for p in positions)
            loss += min(0.0, unrealized)
            if loss <= -self.settings.daily_loss_limit_usd:
                return self._skip(f"daily loss limit hit ({loss:.2f} USD)")
            reserved = 0.0
            at_risk = 0.0
            for order in working:
                if order.side == "buy":
                    if not order.limit_price or order.filled_qty:
                        return self._skip("unresolved market or partial order")
                    reserved += order.limit_price * order.qty + costs.order_fee(order.qty)
                    # Do not assume a pending bracket is protected before activation.
                    at_risk += order.limit_price * order.qty + costs.order_fee(order.qty)
            for pos in positions:
                stops = [o for o in working if o.symbol == pos.symbol and o.side == "sell"
                         and o.active and o.type == "stop" and o.stop_price and o.qty - o.filled_qty == pos.qty]
                if len(stops) != 1 or pos.qty <= 0:
                    return self._skip("unreconciled position or missing protection")
                exits = [o for o in working if o.side == "sell" and o.symbol == pos.symbol]
                for order in exits:
                    if order is stops[0]:
                        continue
                    if (order.type != "limit" or order.qty - order.filled_qty != pos.qty
                            or not stops[0].client_order_id.endswith("-stop")
                            or order.client_order_id != stops[0].client_order_id[:-5] + "-target"):
                        return self._skip("unverified sibling exit order")
                at_risk += max(0, pos.avg_cost - stops[0].stop_price) * pos.qty + costs.round_trip_fee(pos.qty)
            if any(o.side == "sell" and not any(p.symbol == o.symbol for p in positions)
                   for o in working):
                return self._skip("orphan or inactive bracket legs")
            held = {p.symbol for p in positions} | {o.symbol for o in working if o.side == "buy"}
            if trade["ticker"] in held:
                return self._skip("existing symbol exposure")
            if held:
                from .. import etf_links
                owner = self.user_id
                if not owner or etf_links.related_held(etf_links.load(user_id=owner), trade["ticker"], held):
                    return self._skip("unverified or overlapping underlying exposure")
            spendable = acct.settled_cash if acct.settled_cash is not None else acct.cash
            if not all(math.isfinite(v) for v in (spendable, acct.cash, acct.equity, loss, at_risk)):
                return self._skip("invalid account marks")
            need = qty * entry + costs.order_fee(qty) + reserved
            if need > min(spendable, acct.cash):
                return self._skip(f"needs {need:.2f}, settled cash {spendable:.2f}")
            budget = self.settings.daily_loss_limit_usd + min(0, loss) - at_risk
            if qty * (entry - stop + costs.round_trip_cost(entry)) + costs.round_trip_fee(qty) > budget:
                return self._skip("daily loss limit including planned stop and fees")
            if book is not None:
                ledger.reserve(book, entry_id(trade["id"]))
            orders = self.broker.place_bracket(BracketRequest(
                client_order_id=entry_id(trade["id"]), symbol=trade["ticker"], qty=qty,
                stop_price=stop, target_price=target, entry_type="limit", entry_limit=entry))
            if book is not None and not self._confirm_pending(book):
                raise ValueError("unverified broker bracket")
        except (BrokerError, ValueError) as exc:
            return self._failed(trade, exc)
        return RouteResult("placed", f"{qty} sh", tuple(orders))

    def on_stop_moved(self, trade: dict) -> RouteResult:
        """The virtual stop moved (managed exits): move the broker stop too."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        sid = leg_id(entry_id(trade["id"]), "stop")
        try:
            st = self.broker.get_order(sid)
            if st is None or not st.state.is_open or not st.active or st.type != "stop":
                return self._skip("no open broker stop for this trade")
            if st.stop_price and float(trade["stop"]) <= st.stop_price:
                return self._skip("stop must tighten")
            moved = self.broker.modify_stop(sid, float(trade["stop"]))
            if not moved.active or not moved.state.is_open or moved.stop_price != round_price(trade["stop"]):
                return self._skip("stop replacement needs confirmation")
            return RouteResult("modified", "", (moved,))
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
            previous = self.broker.get_order(exit_id(trade["id"]))
            if previous is not None:
                if previous.filled_qty == previous.qty:
                    return RouteResult("closed", "exit filled", (previous,))
                return self._skip("exit pending or requires reconciliation")
            if entry.state.is_open:
                self._cancel_quietly(eid)
            for leg in ("target", "stop"):
                st = self.broker.get_order(leg_id(eid, leg))
                if st and st.state.is_open:
                    self._cancel_quietly(st.client_order_id)
            # Re-read after cancel. A leg may fill while the cancel is in flight.
            current = self.status(trade)
            if current["entry"] is None or any(st and st.state.is_open for st in current.values()):
                return self._skip("awaiting cancel confirmation")
            sold = sum(st.filled_qty for k, st in current.items() if st and k != "entry")
            remaining = current["entry"].filled_qty - sold
            if remaining < 0:
                raise ValueError("exit fills exceed entry")
            if remaining <= 0:
                return RouteResult("closed", "already flat at the broker")
            held = sum(p.qty for p in self.broker.positions() if p.symbol == trade["ticker"])
            if held != remaining:
                return self._skip("position mismatch, reconcile before selling")
            out = self.broker.place(OrderRequest(exit_id(trade["id"]), trade["ticker"], "sell",
                                                 remaining, "market"))
            if out.filled_qty < remaining:
                return RouteResult("placed", "exit awaiting fills", (out,))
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


__all__ = ["RouteResult", "Router", "entry_id", "exit_id", "plan_qty", "realized", "realized_today"]
