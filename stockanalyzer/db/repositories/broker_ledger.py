from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from stockanalyzer.db.models import BrokerExecution, BrokerLedger, utcnow
from stockanalyzer.db.session import get_session_factory

EXECUTION_FIELDS = ("client_order_id", "symbol", "side", "qty", "price", "commission", "ts",
                    "execution_id")


class LockedLedger:
    """One account's rows, held by this client until its ``locked`` block ends."""

    def __init__(self, session: Session, account: str):
        self._session, self.account = session, account
        self._take()

    def _take(self) -> None:
        # The write itself is the lock: a row lock on PostgreSQL, the file's on SQLite.
        self._session.execute(update(BrokerLedger).where(BrokerLedger.account == self.account)
                              .values(revision=BrokerLedger.revision + 1))

    @property
    def pending(self) -> str | None:
        return self._session.scalar(select(BrokerLedger.pending_order)
                                    .where(BrokerLedger.account == self.account))

    def set_pending(self, order_id: str | None) -> None:
        """Commit at once, whatever happens next, then take the lock again. Another client
        that gets in between finds the pending order and stands aside."""
        self._session.execute(
            update(BrokerLedger).where(BrokerLedger.account == self.account)
            .values(pending_order=order_id, pending_since=utcnow() if order_id else None))
        self._session.commit()
        self._take()

    def executions(self) -> list[dict]:
        rows = self._session.scalars(
            select(BrokerExecution).where(BrokerExecution.account == self.account)
            .order_by(BrokerExecution.ts, BrokerExecution.execution_id))
        return [{f: getattr(r, f) for f in EXECUTION_FIELDS} for r in rows]

    def add(self, execution: dict) -> None:
        self._session.add(BrokerExecution(account=self.account, **execution))
        self._session.flush()

    def set_commission(self, execution_id: str, commission: float) -> None:
        self._session.get_one(BrokerExecution, (self.account, execution_id)).commission = commission
        self._session.flush()


class BrokerLedgerRepository:
    """Executions and the unconfirmed order of a real broker account.

    It always uses its own transaction, never an ambient ``transaction_scope``: the record
    that an order was sent must survive whatever happens to the caller's work."""

    @contextmanager
    def locked(self, account: str) -> Iterator[LockedLedger]:
        factory = get_session_factory()
        with factory() as session:
            if session.get(BrokerLedger, account) is None:
                session.add(BrokerLedger(account=account))
                try:
                    session.commit()
                except IntegrityError:              # another client created it first
                    session.rollback()
        with factory() as session:                  # closing without a commit rolls back
            yield LockedLedger(session, account)
            session.commit()
