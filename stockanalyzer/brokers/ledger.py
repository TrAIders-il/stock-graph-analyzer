"""What really happened at a broker account: its executions and the one unconfirmed order.

No inferred trades and no synthetic fills. When the broker's history, its positions and this
ledger do not agree, these functions raise and the router places nothing. The rows live in
``broker_ledgers`` / ``broker_executions`` (``db/repositories/broker_ledger.py``)."""
from __future__ import annotations

import math
from contextlib import contextmanager
from dataclasses import asdict, replace
from typing import Iterator

from ..db.repositories.broker_ledger import BrokerLedgerRepository, LockedLedger
from .base import Fill

_REPOSITORY = BrokerLedgerRepository()


@contextmanager
def account_lock(account: str) -> Iterator[LockedLedger]:
    """Only one client at a time reads, decides and places on ``account``."""
    with _REPOSITORY.locked(account) as book:
        yield book


def reconcile(book: LockedLedger, incoming, positions) -> list[Fill]:
    """Store what the broker reports now and return every fill ever seen. A fill reported
    twice counts once. A commission may arrive after its fill; any other difference is a
    correction for a person to look at."""
    known = {row["execution_id"]: Fill(**row) for row in book.executions()}
    for fill in incoming:
        key = fill.execution_id
        if not key:
            raise ValueError("missing execution identity")
        if (not all(math.isfinite(x) and x > 0 for x in (fill.qty, fill.price, fill.ts))
                or fill.side not in ("buy", "sell") or not fill.client_order_id
                or (fill.commission is not None and not math.isfinite(fill.commission))):
            raise ValueError("invalid execution")
        old = known.get(key)
        if old is None:
            book.add(asdict(fill))
        elif replace(old, commission=0.0) != replace(fill, commission=0.0):
            raise ValueError("broker correction requires reconciliation")
        elif fill.commission is None or fill.commission == old.commission:
            continue                                # the same report, or one still without it
        elif old.commission is not None:
            raise ValueError("broker correction requires reconciliation")
        else:
            book.set_commission(key, fill.commission)
        known[key] = fill
    fills = sorted(known.values(), key=lambda f: f.ts)
    shares: dict[str, int] = {}
    for fill in fills:
        shares[fill.symbol] = shares.get(fill.symbol, 0) + fill.qty * (1 if fill.side == "buy" else -1)
    if {s: n for s, n in shares.items() if n} != {p.symbol: p.qty for p in positions if p.qty}:
        raise ValueError("position and fill history disagree")
    return fills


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
