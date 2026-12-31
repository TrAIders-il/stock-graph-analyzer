"""What really happened at a broker account: its executions, what else moved its shares or
cash, the one unconfirmed order and the exits in progress.

No inferred trades and no synthetic fills. When the broker's history, its positions, its cash
and this ledger do not agree, these functions raise and the router places nothing. The rows
live in ``broker_ledgers`` and its tables (``db/repositories/broker_ledger.py``)."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, replace
from typing import Iterator

from .. import costs
from ..db.repositories.broker_ledger import BrokerLedgerRepository, LockedLedger
from .base import Fill

_REPOSITORY = BrokerLedgerRepository()

# Less than the commission of one order: an unseen order moves the cash by more than this,
# unless its gain happens to cancel its fees.
CASH_TOLERANCE_USD = 1.0
_CORRECTION = re.compile(r"(.+)\.(\d{2})")


@contextmanager
def account_lock(account: str) -> Iterator[LockedLedger]:
    """Only one client at a time reads, decides and places on ``account``."""
    with _REPOSITORY.locked(account) as book:
        yield book


def _revision(execution_id: str) -> tuple[str, int]:
    """``(execution, revision)``. IBKR repeats a corrected execution under the same id with a
    higher number after the last period (``â€¦.01`` then ``â€¦.02``); other ids have no revision."""
    found = _CORRECTION.fullmatch(execution_id)
    return (found[1], int(found[2])) if found else (execution_id, 0)


def store(book: LockedLedger, incoming) -> list[Fill]:
    """Store what the broker reports now and return every fill ever seen, in today's shares
    (``adjusted``). A fill reported twice counts once. A commission may arrive after its fill,
    and a numbered correction replaces the report it corrects; any other difference is for a
    person to look at. Only ``correct_commission`` replaces a commission that is known, and
    the amount it replaced is ignored when the broker repeats it."""
    known = {row["execution_id"]: Fill(**row) for row in book.executions()}
    current = {_revision(key)[0]: key for key in known}
    for fill in incoming:
        key = fill.execution_id
        if not key:
            raise ValueError("missing execution identity")
        if (not all(math.isfinite(x) and x > 0 for x in (fill.qty, fill.price, fill.ts))
                or fill.side not in ("buy", "sell") or not fill.client_order_id
                or (fill.commission is not None and not math.isfinite(fill.commission))):
            raise ValueError("invalid execution")
        root, revision = _revision(key)
        held = current.get(root)
        old = known.get(key)
        if held is not None and held != key:
            if revision < _revision(held)[1]:
                continue                            # the report that was corrected, again
            book.add(asdict(fill))
            book.supersede(held, key)
            del known[held]
        elif old is None:
            book.add(asdict(fill))
        elif replace(old, commission=0.0) != replace(fill, commission=0.0):
            raise ValueError("broker correction requires reconciliation")
        elif fill.commission is None or fill.commission == old.commission:
            continue                                # the same report, or one still without it
        elif old.commission is not None:
            if _plain(fill.commission) in {was for was, _ in _corrections(book, key)}:
                continue                                # the amount a person already corrected
            raise ValueError("broker correction requires reconciliation")
        else:
            book.set_commission(key, fill.commission)
        known[key], current[root] = fill, key
    return adjusted(sorted(known.values(), key=lambda f: f.ts), book.events())


def reconcile(book: LockedLedger, incoming, positions) -> list[Fill]:
    """``store``, then check that the fills add up to the shares the broker says it holds."""
    fills = store(book, incoming)
    shares: dict[str, float] = defaultdict(float)
    for fill in fills:
        shares[fill.symbol] += fill.qty * (1 if fill.side == "buy" else -1)
    reported = {p.symbol: p.qty for p in positions if p.qty}
    if any(abs(shares.get(s, 0) - reported.get(s, 0)) > 1e-6 for s in {*shares, *reported}):
        raise ValueError("position and fill history disagree")
    return fills


def _plain(usd: float) -> str:
    """One spelling per amount: a statement without a commission says -0.0."""
    return repr(float(usd) + 0.0)


def _corrections(book: LockedLedger, execution_id: str) -> list[tuple[str, str]]:
    """``(was, became)`` for each time a person corrected this execution's commission."""
    parts = [e["event_id"].rsplit(":", 3) for e in book.events() if e["kind"] == "fee"]
    return [(was, became) for head, _, was, became in parts if head == f"fee:{execution_id}"]


def correct_commission(book: LockedLedger, execution_id: str, *, was: float, commission: float,
                       positions, ts: float, note: str) -> bool:
    """Replace a commission the broker had already reported. ``store`` refuses such a change
    under the same execution id, so a person makes it here, from the broker's statement.

    ``was`` must be the amount on record, so a correction prepared against older data changes
    nothing. The fills must add up to ``positions`` first. The replaced amount, the new one,
    ``ts`` and ``note`` stay in ``broker_events``. False when this correction is already the
    last one made; nothing is written then."""
    if not math.isfinite(commission):
        raise ValueError("invalid commission")
    if not note.strip():
        raise ValueError("a commission correction needs its reason")
    fill = next((f for f in reconcile(book, [], positions) if f.execution_id == execution_id), None)
    if fill is None:
        raise ValueError("unknown or replaced execution")
    if fill.commission is None:
        raise ValueError("the broker has not reported this commission yet")
    past, change = _corrections(book, execution_id), (_plain(was), _plain(commission))
    if past and past[-1] == change and fill.commission == commission:
        return False
    if fill.commission != was:
        raise ValueError(f"the recorded commission is {fill.commission}, not {was}")
    if commission == was:
        raise ValueError("the commission is already that amount")
    book.add_event(dict(event_id=":".join((f"fee:{execution_id}", f"{len(past):03d}", *change)),
                        kind="fee", symbol=fill.symbol, ts=ts, ratio=None, cash=0.0, note=note))
    book.set_commission(execution_id, commission, source="corrected")
    return True


def adjusted(fills: list[Fill], events: list[dict]) -> list[Fill]:
    """The fills in today's shares: a split multiplies the shares bought or sold before it and
    divides their price, so what was paid does not change."""
    for split in (e for e in events if e["kind"] == "split"):
        k = split["ratio"]
        fills = [replace(f, qty=f.qty * k, price=f.price / k)
                 if f.symbol == split["symbol"] and f.ts < split["ts"] else f for f in fills]
    return fills


def record_split(book: LockedLedger, event_id: str, symbol: str, ts: float, ratio: float,
                 note: str = "") -> bool:
    """``ratio`` new shares for each old one (0.25 for a 1-for-4 reverse split)."""
    if not (math.isfinite(ratio) and ratio > 0 and ratio != 1):
        raise ValueError("invalid split ratio")
    return book.add_event(dict(event_id=event_id, kind="split", symbol=symbol.upper(), ts=ts,
                               ratio=float(ratio), cash=0.0, note=note))


def record_cash(book: LockedLedger, event_id: str, ts: float, amount: float,
                note: str = "") -> bool:
    """Money that moved without a trade: a deposit, interest, a dividend, an exchange, a fee."""
    if not math.isfinite(amount) or not amount:
        raise ValueError("invalid cash amount")
    return book.add_event(dict(event_id=event_id, kind="cash", symbol=None, ts=ts, ratio=None,
                               cash=float(amount), note=note))


def costed(fills):
    """The fills with every missing commission estimated: one order minimum per order, shared
    by its unreported parts."""
    groups = defaultdict(list)
    seen = {}
    for fill in fills:
        key = getattr(fill, "execution_id", "")
        if key and key in seen:
            if seen[key] != fill:
                raise ValueError("conflicting execution data")
            continue
        if key:
            seen[key] = fill
        groups[getattr(fill, "client_order_id", "")].append(fill)
    for group in groups.values():
        pending = sum(f.qty for f in group if f.commission is None)
        if not pending:
            yield from group
            continue
        paid = sum(f.commission or 0 for f in group)
        estimate = max(0, costs.order_fee(sum(f.qty for f in group)) - paid)
        for fill in group:
            yield replace(fill, commission=estimate * fill.qty / pending) if fill.commission is None else fill


def check_cash(book: LockedLedger, cash: float, fills: list[Fill]) -> None:
    """Does the account's cash follow from the fills and the recorded cash events?

    Shares alone can't show an order bought and sold while this program was offline: the
    position is flat again, but the cash moved. The first call sets the starting point."""
    charged = list(costed(fills))
    flow = sum((f.qty * f.price if f.side == "sell" else -f.qty * f.price) - f.commission
               for f in charged) + sum(e["cash"] for e in book.events())
    if book.opening_cash is None:
        book.set_opening_cash(cash - flow)
        return
    estimated = sum(f.commission for f in charged) - sum(f.commission or 0 for f in fills)
    gap = cash - (book.opening_cash + flow)
    if abs(gap) > CASH_TOLERANCE_USD + estimated:
        raise ValueError(f"cash and fill history disagree by {gap:.2f} USD: a missed execution, "
                         "or a deposit, interest or fee that was not recorded")


def unsettled(fills: list[Fill], now: float) -> float:
    """Proceeds of sales that have not settled yet (next bank day, ``schedule.settles``)."""
    from ..data.schedule import settles
    return sum(f.qty * f.price - f.commission for f in costed(fills)
               if f.side == "sell" and settles(f.ts) > now)


def reserve(book: LockedLedger, order_id: str) -> None:
    """Commit the intent before the order is sent. Until the broker confirms the order,
    nothing else may be placed on the account, also after a restart."""
    if book.pending is not None:
        raise ValueError("unconfirmed submission requires broker reconciliation")
    book.set_pending(order_id)


def acknowledge(book: LockedLedger, order_id: str) -> None:
    """The broker shows this order, so its outcome is no longer in doubt."""
    if book.pending == order_id:
        book.set_pending(None)
