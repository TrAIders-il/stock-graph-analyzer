"""Copy virtual-book trades to a real (or paper) broker account.

The virtual book stays the source of truth for judging the algorithm. The router
only mirrors chosen trades, sized down to the account's limits, and never raises
into its caller: every outcome is a :class:`RouteResult` the caller can log.

Not wired into the radar worker yet. Calling it from the bot paths changes *how
bots execute*, so that wiring ships in its own ``[ALGO]`` PR (see CLAUDE.md).

Id convention (a trade's orders are found by id alone):
    entry   sa-<trade id>
    stop    sa-<trade id>-stop      target  sa-<trade id>-target
    exit    sa-<trade id>-exit
    after a failed exit, attempt n: sa-<trade id>-stop-<n> (new stop), sa-<trade id>-exit-<n>

**Exits.** Selling means taking the protective stop away first, so every exit and stop move
is recorded in the account's ledger before anything is cancelled (``broker_exits``), under
the same account lock as the entries. When the sale is refused or its outcome is unknown,
the router looks again and puts a new stop on the shares the broker still holds. If it can't
confirm one, the result is an ``emergency``. Until :meth:`Router.recover` finishes it, no new
entry is placed. The caller must run ``recover`` at start and on every cycle.

**An order the broker does not list proves nothing.** IBKR lists finished orders for the
current day only, so the entry of a share held overnight is gone the next morning. The
executions then say what was bought and sold (``_from_fills``); when they don't either, it is
an emergency, never "nothing to sell".
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError

from .. import costs
from ..data.market_session import Session, classify
from .base import (
    Broker, BracketRequest, BrokerError, Fill, OrderNotFound, OrderRequest, OrderState, OrderStatus,
    Position, leg_id, round_price,
)
from . import ledger
from .config import RouterSettings

log = logging.getLogger(__name__)

ID_PREFIX = "sa-"
MAX_ATTEMPTS = 8            # sales tried for one trade before only a person may continue


def entry_id(trade_id: str) -> str:
    return f"{ID_PREFIX}{trade_id}"


def exit_id(trade_id: str, attempt: int = 1) -> str:
    return f"{ID_PREFIX}{trade_id}-exit" + (f"-{attempt}" if attempt > 1 else "")


@dataclass(frozen=True)
class RouteResult:
    # placed | modified | closed | skipped | failed | emergency (shares without protection)
    action: str
    reason: str = ""
    orders: tuple[OrderStatus, ...] = field(default_factory=tuple)


def plan_qty(stake: float, entry: float, max_order_usd: float) -> int:
    """Whole shares for ``min(stake, max_order_usd)`` at ``entry``."""
    if not all(math.isfinite(x) and x > 0 for x in (stake, entry, max_order_usd)):
        return 0
    return int(math.floor(min(float(stake), float(max_order_usd)) / float(entry) + 1e-9))


def _fifo(fills):
    """``(sales, open lots)``, first in first out. A sale is ``(sell fill, shares, buy fill)``;
    an open lot is ``[shares left, buy fill]``."""
    lots, sales = defaultdict(deque), []
    # A bracket can buy and sell within one second: the buy came first.
    for f in sorted(ledger.costed(fills), key=lambda x: (getattr(x, "ts", 0), x.side != "buy")):
        if (not all(math.isfinite(x) for x in (f.qty, f.price, f.commission))
                or f.qty <= 0 or f.price <= 0 or f.side not in ("buy", "sell")):
            raise ValueError("invalid execution")
        book = lots[f.symbol]
        if f.side == "buy":
            book.append([f.qty, f])
            continue
        left = f.qty
        while left > 1e-9:
            if not book:
                raise ValueError(f"missing opening lots for {f.symbol}")
            qty = min(left, book[0][0])
            sales.append((f, qty, book[0][1]))
            book[0][0] -= qty
            left -= qty
            if book[0][0] <= 1e-9:
                book.popleft()
    return sales, lots


def _cost(fill) -> float:
    """What a bought share cost, commission included."""
    return fill.price + fill.commission / fill.qty


def _proceeds(fill) -> float:
    return fill.price - fill.commission / fill.qty


def realized(fills: list[Fill], since=0.0) -> costs.PnL:
    """What the shares sold since ``since`` made, from the broker's own executions:
    chronological FIFO including carry-in, commissions pro rata to the shares sold. These
    are ACTUAL costs. The spread and slippage are already inside the fill prices, so the
    modeled drag of the paper book is never added."""
    total = gross = 0.0
    for sale, qty, lot in _fifo(fills)[0]:
        if getattr(sale, "ts", 0) >= since:
            total += qty * (_proceeds(sale) - _cost(lot))
            gross += qty * (sale.price - lot.price)
    basis = costs.ACTUAL if all(f.commission is not None for f in fills) else costs.ESTIMATED
    return costs.PnL(basis, gross, gross - total, 0.0, total)


def realized_today(fills: list[Fill], since=0.0) -> float:
    """The net dollars of ``realized``."""
    return realized(fills, since).net_usd


@dataclass(frozen=True)
class DayLoss:
    """Today's result in dollars against one reference per share: what it cost if it was
    bought today (the paid fee included), its previous close if it was held overnight."""
    realized: float           # shares sold today
    open_now: float           # shares held, at the broker's current price, losses only
    open_worst: float         # the same after selling at the stop, or lower if it trades lower

    @property
    def now(self) -> float:
        return self.realized + self.open_now


def exit_drag(price: float) -> float:
    """The part of the modeled round-trip cost a held share still has to pay."""
    return costs.round_trip_cost(price) / 2


def day_loss(fills: list[Fill], positions: list[Position], stops: dict[str, float], since: float,
             prev_close: Callable[[str], float | None] | None = None,
             gap_stress: float = 0.0) -> DayLoss:
    """Measure the day once: a loss already in the current price is part of the loss at the
    stop, not added to it. A gain on one position never pays for the risk of another.

    An overnight share sold today without a known previous close is measured from its cost.
    One still held has no reference then, and a position without a current price has no
    value: both raise instead of guessing. ``gap_stress`` fills each stop that fraction lower."""
    def previous(symbol):
        close = prev_close(symbol) if prev_close else None
        return float(close) if close and math.isfinite(close) and close > 0 else None

    sales, lots = _fifo(fills)
    closed = 0.0
    for sale, qty, lot in sales:
        if sale.ts >= since:
            overnight = previous(sale.symbol) if lot.ts < since else None
            closed += qty * (_proceeds(sale) - (_cost(lot) if overnight is None else overnight))
    now = worst = 0.0
    for pos in positions:
        if pos.mark is None or not math.isfinite(pos.mark) or pos.mark <= 0:
            raise ValueError(f"no current price for the held {pos.symbol}")
        reference = 0.0
        for qty, lot in lots[pos.symbol]:
            start = _cost(lot) if lot.ts >= since else previous(pos.symbol)
            if start is None:
                raise ValueError(f"no previous close for {pos.symbol}, held overnight")
            reference += qty * start
        at_mark = pos.qty * pos.mark - reference
        price = min(pos.mark, stops[pos.symbol] * (1 - gap_stress))
        at_stop = pos.qty * (price - exit_drag(price)) - costs.order_fee(pos.qty) - reference
        now += min(0.0, at_mark)
        worst += min(0.0, at_stop)
    return DayLoss(closed, now, worst)


_ROUTING = threading.RLock()
_ERRORS = (BrokerError, TypeError, ValueError, KeyError, OSError, SQLAlchemyError)


def _et_day_start(now: float) -> float:
    ts = pd.Timestamp(now, unit="s", tz="UTC").tz_convert("America/New_York")
    return ts.normalize().timestamp()


class _Memory:
    """The exit records of the simulated broker. A real account keeps them in its ledger."""
    pending = None

    def __init__(self):
        self._exits: dict[str, dict] = {}

    def exit(self, trade_id):
        return self._exits.get(trade_id)

    def unfinished_exits(self):
        return [r for r in self._exits.values() if r["state"] != "done"]

    def save_exit(self, record):
        self._exits[record["trade_id"]] = dict(record)

    def drop_exit(self, trade_id):
        self._exits.pop(trade_id, None)


class Router:
    """One user's broker account. ``user_id`` owns the ETF links that say which held tickers
    share an underlying; without it nothing is added while anything is held. ``prev_close``
    gives a ticker's previous regular close, the day's reference for a share held overnight."""

    def __init__(self, broker: Broker, settings: RouterSettings | None = None, clock=time.time,
                 *, user_id: str | None = None,
                 prev_close: Callable[[str], float | None] | None = None):
        self.broker = broker
        self.settings = settings or RouterSettings.from_env()
        self.clock = clock
        self.user_id = user_id
        self.prev_close = prev_close
        self._memory = _Memory()
        self._account: str | None = None

    # ---- decisions about mirroring (limits, not trading logic) ----------
    def wants(self, trade: dict) -> bool:
        s = self.settings
        return s.enabled and trade.get("trader") in s.traders

    def _skip(self, reason: str) -> RouteResult:
        log.info("broker router skipped: %s", reason)
        return RouteResult("skipped", reason)

    # ---- one client at a time ----------------------------------------------
    @contextmanager
    def _book(self):
        """The account's records. While they are held, no other thread or process reads,
        decides or sends anything on this account."""
        with _ROUTING:
            if self.broker.name == "sim":
                yield self._memory
                return
            if self._account is None:
                self._account = self._key(self.broker.account())
            with ledger.account_lock(self._account) as book:
                yield book

    def _key(self, acct) -> str:
        return f"{self.broker.name}/{acct.mode}/{acct.account_id}"

    def _locked(self, trade: dict, act) -> RouteResult:
        try:
            with self._book() as book:
                return act(trade, book)
        except _ERRORS as exc:
            return self._failed(trade, exc)

    # ---- events from the virtual book -----------------------------------
    def on_open(self, trade: dict) -> RouteResult:
        """A virtual position became open: place a bracket for it."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        if trade.get("status") != "open":
            return self._skip(f"trade status is {trade.get('status')!r}, not open")
        return self._locked(trade, self._reserve_and_open)

    def on_stop_moved(self, trade: dict) -> RouteResult:
        """The virtual stop moved (managed exits): move the broker stop too."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        return self._locked(trade, self._move_stop)

    def on_close(self, trade: dict) -> RouteResult:
        """The virtual position closed: cancel what's working, sell what's left. Safe to
        repeat: a finished exit answers "closed" and sends nothing."""
        if not self.wants(trade):
            return self._skip("trader not mirrored or router disabled")
        return self._locked(trade, self._close)

    def recover(self) -> list[RouteResult]:
        """Finish every exit or stop move that was interrupted, one result for each. Run it at
        start and on every cycle. Trading switched off means nothing is sent: what is still
        owed is then only reported."""
        try:
            with self._book() as book:
                self._remember(book)
                owed = book.unfinished_exits()
        except _ERRORS as exc:
            return [self._failed({}, exc)]
        out = []
        for rec in owed:
            if not self.settings.enabled:
                log.critical("broker exit not finished and trading is off: %s %s %s",
                             rec["symbol"], rec["trade_id"], rec["detail"])
                out.append(RouteResult("emergency", f"{rec['symbol']}: trading is switched off, "
                                                    "finish this exit by hand"))
                continue
            trade = {"id": rec["trade_id"], "ticker": rec["symbol"], "stop": rec["stop_price"]}
            out.append(self._locked(trade, self._close if rec["kind"] == "exit" else self._move_stop))
        return out

    # ---- entries -------------------------------------------------------------
    def _confirm_pending(self, book) -> bool:
        """Is every order this account sent accounted for? One the broker now shows is
        confirmed here when each share it bought is protected or already sold again. One it
        does not know stays in doubt."""
        pending = book.pending
        if pending is None:
            return True
        entry = self.broker.get_order(pending)
        if entry is None:
            return False
        stop, target = (self.broker.get_order(leg_id(pending, leg)) for leg in ("stop", "target"))
        legs = [o for o in (stop, target) if o]
        if entry.filled_qty:
            left = entry.filled_qty - sum(o.filled_qty for o in legs)
            if left == 0:
                sound = not any(o.state.is_open for o in (entry, *legs))
            else:
                sound = (_works(stop, left) and stop.symbol == entry.symbol)
        elif entry.state.is_open:
            sound = bool(stop and stop.state.is_open and stop.type == "stop" and stop.stop_price
                         and stop.qty == entry.qty and stop.symbol == entry.symbol
                         and stop.side == "sell")
        else:
            sound = True                            # it ended without buying anything
        if sound:
            ledger.acknowledge(book, pending)
        return sound

    def _read_account(self):
        """Account, positions, working orders and fills that belong together."""
        def state():
            acct = self.broker.account()
            return acct, self.broker.positions()

        acct, positions = state()
        working, fills = self.broker.open_orders(), self.broker.fills(0)
        after, held = state()
        if (self._account not in (None, self._key(acct)) or after.cash != acct.cash
                or [(p.symbol, p.qty) for p in held] != [(p.symbol, p.qty) for p in positions]):
            raise ValueError("the account changed while it was read, try again")
        return after, held, working, fills

    @staticmethod
    def _protective_stops(positions, working) -> tuple[dict[str, float], str]:
        """``({symbol: stop price}, "")`` when each held share has exactly one working stop and
        no other sell order but that bracket's target. Otherwise ``({}, what is wrong)``."""
        stops = {}
        for pos in positions:
            exits = [o for o in working if o.side == "sell" and o.symbol == pos.symbol]
            found = [o for o in exits if _works(o, pos.qty)]
            if len(found) != 1 or pos.qty <= 0:
                return {}, "unreconciled position or missing protection"
            for order in exits:
                if order is not found[0] and (
                        order.type != "limit" or order.qty - order.filled_qty != pos.qty
                        or not found[0].client_order_id.endswith("-stop")
                        or order.client_order_id != found[0].client_order_id[:-5] + "-target"):
                    return {}, "unverified sibling exit order"
            stops[pos.symbol] = found[0].stop_price
        if any(o.side == "sell" and o.symbol not in stops for o in working):
            return {}, "orphan or inactive bracket legs"
        return stops, ""

    def _reserve_and_open(self, trade, book) -> RouteResult:
        limits, real = self.settings, book is not self._memory
        now = float(self.clock())
        if not limits.allow_outside_rth and classify(
                pd.Timestamp(now, unit="s", tz="UTC")) is not Session.REGULAR:
            return self._skip("outside regular trading hours")
        if real:
            stamp = (trade.get("snapshot") or {}).get("quote_ts")
            if not stamp or not 0 <= now - float(stamp) <= 60:
                return self._skip("missing or stale broker quote")
        entry, stop, target = (round_price(trade[k]) for k in ("entry", "stop", "target"))
        qty = plan_qty(trade.get("stake", limits.max_order_usd), entry, limits.max_order_usd)
        if qty < 1:
            return self._skip(f"max order ${limits.max_order_usd:.0f} buys no whole share")
        # Recheck the economics at the actual whole-share quantity.
        worth = costs.entry_check(entry, stop, target, qty * entry)
        if not worth.ok:
            return self._skip(f"not worth the fee: {worth.reason}")
        if book.unfinished_exits():
            return self._skip("an earlier exit or stop move is not finished")
        acct, positions, working, fills = self._read_account()
        if not math.isfinite(limits.daily_loss_limit_usd) or acct.currency != "USD":
            return self._skip("invalid account or risk budget")
        if self.broker.get_order(entry_id(trade["id"])) is not None:
            return self._skip("entry already submitted")
        if real:
            if not self._confirm_pending(book):
                return self._skip("unconfirmed submission requires broker reconciliation")
            fills = ledger.reconcile(book, fills, positions)
            if any(f.client_order_id == entry_id(trade["id"]) for f in fills):
                return self._skip("entry already submitted")    # on a day no longer listed
            if any(f.ts > now for f in fills):
                raise ValueError("future execution timestamp")
            ledger.check_cash(book, acct.cash, fills)
        reserved = 0.0
        for order in working:
            if order.side == "buy":
                if not order.limit_price or order.filled_qty:
                    return self._skip("unresolved market or partial order")
                # Its bracket protects nothing yet, so all of it counts as at risk below.
                reserved += order.limit_price * order.qty + costs.order_fee(order.qty)
        stops, wrong = self._protective_stops(positions, working)
        if wrong:
            return self._skip(wrong)
        loss = day_loss(fills, positions, stops, _et_day_start(now), self.prev_close,
                        limits.gap_stress)
        if loss.now <= -limits.daily_loss_limit_usd:
            return self._skip(f"daily loss limit hit ({loss.now:.2f} USD)")
        held = {p.symbol for p in positions} | {o.symbol for o in working if o.side == "buy"}
        if trade["ticker"] in held:
            return self._skip("existing symbol exposure")
        if held:
            from .. import etf_links
            links = etf_links.load(user_id=self.user_id) if self.user_id else []
            if (etf_links.unverified(links, {trade["ticker"], *held})
                    or etf_links.related_held(links, trade["ticker"], held)):
                return self._skip("unverified or overlapping underlying exposure")
        # A cash account: only settled money buys. The broker's own number and the ledger's
        # (sales settle the next bank day) must both allow it.
        spendable = acct.cash - ledger.unsettled(fills, now)
        if acct.settled_cash is not None:
            spendable = min(spendable, acct.settled_cash)
        if not all(math.isfinite(v) for v in (spendable, acct.cash, acct.equity, loss.now, loss.open_worst)):
            return self._skip("invalid account marks")
        need = qty * entry + costs.order_fee(qty) + reserved
        if need > min(spendable, acct.cash):
            return self._skip(f"needs {need:.2f}, settled cash {spendable:.2f}")
        budget = limits.daily_loss_limit_usd + min(0.0, loss.realized) + loss.open_worst - reserved
        planned = (qty * (entry - stop * (1 - limits.gap_stress) + costs.round_trip_cost(entry))
                   + costs.round_trip_fee(qty))
        if planned > budget:
            return self._skip("daily loss limit including planned stop and fees")
        if real:
            ledger.reserve(book, entry_id(trade["id"]))
        orders = self.broker.place_bracket(BracketRequest(
            client_order_id=entry_id(trade["id"]), symbol=trade["ticker"], qty=qty,
            stop_price=stop, target_price=target, entry_type="limit", entry_limit=entry))
        if real and not self._confirm_pending(book):
            raise ValueError("unverified broker bracket")
        return RouteResult("placed", f"{qty} sh", tuple(orders))

    # ---- exits -------------------------------------------------------------------
    def _move_stop(self, trade, book) -> RouteResult:
        want = round_price(trade["stop"])
        rec = book.exit(trade["id"])
        if rec and rec["kind"] == "exit":
            return self._skip("the trade is being closed")
        attempt = rec["attempt"] if rec else 0
        orders = self._orders(trade["id"], attempt, book)
        if orders["entry"] is None:
            if any(orders.values()) or (rec and rec["state"] != "done"):
                return self._emergency(book, rec or dict(
                    trade_id=trade["id"], symbol=trade["ticker"], kind="stop", state="started",
                    stop_price=want, attempt=attempt, detail=""), "entry unavailable during stop move")
            return self._skip("no open broker stop for this trade")
        if self._left(orders) <= 0:
            if rec and rec["state"] != "done":
                if self._held(rec["symbol"]):
                    return self._emergency(book, rec, "order fills disagree with broker position")
                return self._done(book, rec, "closed", "already flat at the broker")
            return self._skip("no open broker stop for this trade")
        cover = self._cover(orders)
        if cover and cover.stop_price >= want:
            if rec and rec["state"] != "done":
                return self._done(book, rec, "modified", "", (cover,))
            return self._skip("stop must tighten")
        rec = dict(trade_id=trade["id"], symbol=trade["ticker"], kind="stop", state="started",
                   stop_price=want, attempt=attempt, detail="")
        book.save_exit(rec)
        if cover is None:
            return self._secure(book, rec, "no working stop at the broker")
        try:
            moved = self.broker.modify_stop(cover.client_order_id, want)
        except (BrokerError, ValueError) as exc:
            return self._secure(book, rec, f"{type(exc).__name__}: {exc}")
        if _works(moved, self._left(orders)) and moved.stop_price == want:
            return self._done(book, rec, "modified", "", (moved,))
        return self._secure(book, rec, "stop replacement needs confirmation")

    def _close(self, trade, book) -> RouteResult:
        tid, symbol = trade["id"], trade["ticker"]
        rec = book.exit(tid)
        if rec and rec["kind"] == "exit" and rec["state"] == "done":
            return RouteResult("closed", rec["detail"])
        # Owed from here on, before the first question to the broker: if that already fails,
        # ``recover`` asks again. "asked" = nothing yet shows that this trade was ever placed.
        if rec is None:
            rec = dict(trade_id=tid, symbol=symbol, kind="exit", state="asked",
                       stop_price=round_price(trade["stop"]), attempt=0, detail="")
        rec = {**rec, "kind": "exit"}
        book.save_exit(rec)
        orders = self._orders(tid, rec["attempt"], book)
        entry = orders["entry"]
        if entry is None:
            if rec["state"] != "asked" or any(orders.values()):
                return self._emergency(book, rec, "entry unavailable during exit")
            if book.pending == entry_id(tid):
                raise ValueError("the entry is still unconfirmed, its exit is owed")
            book.drop_exit(tid)
            return self._skip("trade was never placed at the broker")
        cover = self._cover(orders)
        rec = {**rec, "state": "started", "detail": "",
               "stop_price": (cover.stop_price if cover else None) or rec["stop_price"]}
        book.save_exit(rec)
        if entry.state.is_open:
            self._cancel_quietly(entry.client_order_id)         # nothing more may be bought
            orders = self._orders(tid, rec["attempt"], book)
            if orders["entry"] is None:
                return self._emergency(book, rec, "entry cancellation unconfirmed")
            if orders["entry"].state.is_open:
                return self._skip("awaiting cancel confirmation")
        if any(o.state.is_open for o in _named(orders, "exit")):
            return self._skip("exit pending or requires reconciliation")
        left = self._left(orders)
        if left and self._held(symbol) != left:
            return self._skip("position mismatch, reconcile before selling")
        if left and rec["attempt"] >= MAX_ATTEMPTS:
            return self._secure(book, rec, f"{MAX_ATTEMPTS} attempts failed")
        try:
            # The stop goes last: it guards the shares until the sale can be sent.
            for leg in ("target", "stop"):
                asked = {o.client_order_id for o in _named(orders, leg) if o.state.is_open}
                for cid in asked:
                    self._cancel_quietly(cid)
                orders = self._orders(tid, rec["attempt"], book)
                if orders["entry"] is None:
                    return self._emergency(book, rec, f"entry unavailable after cancelling {leg}")
                if asked - {o.client_order_id for o in _named(orders, leg)}:
                    return self._emergency(book, rec, f"the {leg} is not listed after its cancel "
                                                      "and may still work")
                if any(o.state.is_open for o in _named(orders, leg)):
                    return self._skip("awaiting cancel confirmation")
            left = self._left(orders)                           # a leg may have filled meanwhile
            if not left:
                if self._held(symbol):
                    return self._emergency(book, rec, "order fills disagree with broker position")
                return self._done(book, rec, "closed", "already flat at the broker"
                                  if not _named(orders, "exit") else "exit filled")
            if self._held(symbol) != left:
                raise ValueError("position mismatch after the cancel")
            if self._strays(symbol, orders):
                return self._emergency(book, rec, "another sell order still works, a sale now "
                                                  "could sell the shares twice")
            rec["attempt"] += 1
            book.save_exit(rec)
            out = self.broker.place(OrderRequest(exit_id(tid, rec["attempt"]), symbol, "sell",
                                                 left, "market"))
        except (BrokerError, ValueError) as exc:
            return self._secure(book, rec, f"{type(exc).__name__}: {exc}")
        if out.filled_qty == left:
            return self._done(book, rec, "closed", f"sold {left} sh", (out,))
        if out.state.is_open:
            return RouteResult("placed", "exit awaiting fills", (out,))
        return self._secure(book, rec, "the exit order ended without selling everything")

    def _secure(self, book, rec, why: str) -> RouteResult:
        """An exit or stop move failed, or its outcome is unknown. Look at the broker again,
        and put a stop on every share it still holds and nobody sells or guards."""
        tid, symbol = rec["trade_id"], rec["symbol"]
        try:
            for may_place in (True, False):
                orders = self._orders(tid, rec["attempt"], book)
                left = self._left(orders)
                if not left:
                    if self._held(symbol):
                        return self._emergency(book, rec, "order fills disagree with broker position")
                    return self._done(book, rec, "closed", "already flat at the broker")
                selling = [o for o in _named(orders, "exit") if o.state.is_open]
                if selling:
                    return RouteResult("placed", "exit awaiting fills", tuple(selling))
                cover = self._cover(orders)
                if cover:
                    book.save_exit({**rec, "state": "protected", "detail": why})
                    log.error("broker exit not finished for %s %s: %s", symbol, tid, why)
                    return RouteResult("failed", f"{why}. A stop at {cover.stop_price} still "
                                                 f"protects {left} sh", (cover,))
                if not may_place or rec["attempt"] > MAX_ATTEMPTS:
                    break
                if self._held(symbol) != left:
                    why += "; position mismatch"
                    break
                if self._strays(symbol, orders):
                    why += "; another sell order still works"
                    break
                rec["attempt"] = max(rec["attempt"], 1) + 1     # attempt 1 is the bracket's own
                book.save_exit(rec)
                self.broker.place(OrderRequest(_stop_id(tid, rec["attempt"]), symbol, "sell", left,
                                               "stop", stop_price=rec["stop_price"], tif="gtc"))
        except (BrokerError, ValueError) as exc:
            why += f"; no new stop: {type(exc).__name__}: {exc}"
        return self._emergency(book, rec, why)

    @staticmethod
    def _emergency(book, rec, why: str) -> RouteResult:
        symbol, tid = rec["symbol"], rec["trade_id"]
        book.save_exit({**rec, "state": "emergency", "detail": why})
        log.critical("broker shares without confirmed protection: %s %s: %s", symbol, tid, why)
        return RouteResult("emergency", f"{symbol} may be held without a stop: {why}")

    @staticmethod
    def _done(book, rec, action, reason, orders=()) -> RouteResult:
        book.save_exit({**rec, "state": "done", "detail": reason})
        return RouteResult(action, reason, tuple(orders))

    def status(self, trade: dict) -> dict[str, OrderStatus | None]:
        """Broker state of every order that belongs to ``trade``."""
        with self._book() as book:
            rec = book.exit(trade["id"])
            return self._orders(trade["id"], rec["attempt"] if rec else 0, book)

    # ---- helpers ---------------------------------------------------------
    def _orders(self, tid: str, attempts: int, book) -> dict[str, OrderStatus | None]:
        eid = entry_id(tid)
        ids = {"entry": eid, "stop": leg_id(eid, "stop"), "target": leg_id(eid, "target"),
               "exit": exit_id(tid)}
        for n in range(2, attempts + 1):
            ids |= {f"stop-{n}": _stop_id(tid, n), f"exit-{n}": exit_id(tid, n)}
        found = {k: self.broker.get_order(v) for k, v in ids.items()}
        return found if found["entry"] else self._from_fills(found, ids, book)

    def _from_fills(self, found, ids, book) -> dict[str, OrderStatus | None]:
        """The entry is not listed. Complete the finished orders from the executions, the
        broker's and the ledger's. Without a recorded purchase nothing is made up. Every
        caller still compares what is left with the position before it sells."""
        fills = self.broker.fills(0)
        if book is not self._memory:
            fills = ledger.store(book, fills)
        out = dict(found)
        for key, cid in ids.items():
            mine = [f for f in fills if f.client_order_id == cid]
            if found[key] or not mine:
                continue
            qty = sum(f.qty for f in mine)
            if abs(qty - round(qty)) > 1e-6:
                raise ValueError("fractional shares after a split")
            out[key] = OrderStatus(
                client_order_id=cid, broker_order_id="", symbol=mine[0].symbol, side=mine[0].side,
                qty=round(qty), filled_qty=round(qty), state=OrderState.FILLED, active=False,
                type={"stop": "stop", "exit": "market"}.get(key.split("-")[0], "limit"),
                avg_fill_price=sum(f.qty * f.price for f in mine) / qty)
        return out if out["entry"] else found

    def _remember(self, book) -> None:
        """Keep today's executions: tomorrow the broker no longer lists them, and an exit
        needs them. A disagreement is for the entries to refuse, it never stops an exit."""
        if book is self._memory:
            return
        try:
            ledger.store(book, self.broker.fills(0))
        except (BrokerError, ValueError) as exc:
            log.error("broker executions not recorded: %s: %s", type(exc).__name__, exc)

    def _strays(self, symbol: str, orders) -> list[OrderStatus]:
        """Working sell orders for ``symbol`` that are not among this trade's listed ones."""
        mine = {o.client_order_id for o in orders.values() if o}
        return [o for o in self.broker.open_orders()
                if o.side == "sell" and o.symbol == symbol and o.client_order_id not in mine]

    @staticmethod
    def _left(orders) -> int:
        """Shares the entry bought and none of the trade's own orders sold."""
        entry = orders["entry"]
        if entry is None:
            raise ValueError("entry unavailable, remaining quantity unknown")
        left = entry.filled_qty - sum(
            o.filled_qty for k, o in orders.items() if o and k != "entry")
        if left < 0:
            raise ValueError("exit fills exceed entry")
        return left

    def _cover(self, orders) -> OrderStatus | None:
        """The working stop that guards every share left, if there is one."""
        left = self._left(orders)
        return next((o for o in _named(orders, "stop") if left and _works(o, left)), None)

    def _held(self, symbol: str) -> int:
        return sum(p.qty for p in self.broker.positions() if p.symbol == symbol)

    def _cancel_quietly(self, cid: str) -> None:
        try:
            self.broker.cancel(cid)
        except OrderNotFound:
            pass

    @staticmethod
    def _failed(trade: dict, exc: Exception) -> RouteResult:
        log.warning("broker router failed for %s %s: %s", trade.get("ticker"), trade.get("id"), exc)
        return RouteResult("failed", f"{type(exc).__name__}: {exc}")


def _stop_id(trade_id: str, attempt: int) -> str:
    return f"{leg_id(entry_id(trade_id), 'stop')}-{attempt}"


def _named(orders: dict, kind: str) -> list[OrderStatus]:
    return [o for k, o in orders.items() if o and k.split("-")[0] == kind]


def _works(order: OrderStatus | None, qty: int) -> bool:
    """Is this a stop order the broker works right now for exactly ``qty`` shares?"""
    return bool(order and order.type == "stop" and order.side == "sell" and order.active
                and order.state.is_open and order.stop_price
                and order.qty - order.filled_qty == qty)


__all__ = ["DayLoss", "RouteResult", "Router", "day_loss", "entry_id", "exit_id", "plan_qty",
           "realized", "realized_today"]
