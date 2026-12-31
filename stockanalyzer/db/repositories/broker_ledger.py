from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from stockanalyzer.db.models import BrokerEvent, BrokerExecution, BrokerExit, BrokerLedger, utcnow
from stockanalyzer.db.session import get_session_factory

EXECUTION_FIELDS = ("client_order_id", "symbol", "side", "qty", "price", "commission", "ts",
                    "execution_id")
EXIT_FIELDS = ("trade_id", "symbol", "kind", "state", "stop_price", "attempt", "detail")
EVENT_FIELDS = ("event_id", "kind", "symbol", "ts", "ratio", "cash", "note")


class LockedLedger:
    """One account's rows, held by this client until its ``locked`` block ends."""

    def __init__(self, session: Session, account: str):
        self._session, self.account = session, account
        self._take()

    def _take(self) -> None:
        # The write itself is the lock: a row lock on PostgreSQL, the file's on SQLite.
        self._session.execute(update(BrokerLedger).where(BrokerLedger.account == self.account)
                              .values(revision=BrokerLedger.revision + 1))

    def _commit(self) -> None:
        """Commit at once, whatever happens next, then take the lock again. Another client
        that gets in between finds what was written and stands aside."""
        self._session.commit()
        self._take()

    # ---- the unconfirmed order -------------------------------------------
    @property
    def pending(self) -> str | None:
        return self._session.scalar(select(BrokerLedger.pending_order)
                                    .where(BrokerLedger.account == self.account))

    def set_pending(self, order_id: str | None) -> None:
        self._session.execute(
            update(BrokerLedger).where(BrokerLedger.account == self.account)
            .values(pending_order=order_id, pending_since=utcnow() if order_id else None))
        self._commit()

    # ---- executions --------------------------------------------------------
    def executions(self) -> list[dict]:
        """The executions that count: a corrected report is left out."""
        rows = self._session.scalars(
            select(BrokerExecution)
            .where(BrokerExecution.account == self.account, BrokerExecution.superseded_by.is_(None))
            .order_by(BrokerExecution.ts, BrokerExecution.execution_id))
        return [{f: getattr(r, f) for f in EXECUTION_FIELDS} for r in rows]

    def add(self, execution: dict) -> None:
        self._session.add(BrokerExecution(
            account=self.account, **execution,
            commission_source="pending" if execution["commission"] is None else "reported"))
        self._session.flush()

    def set_commission(self, execution_id: str, commission: float, source: str = "reported") -> None:
        row = self._session.get_one(BrokerExecution, (self.account, execution_id))
        row.commission, row.commission_source = commission, source
        self._session.flush()

    def supersede(self, execution_id: str, by: str) -> None:
        self._session.get_one(BrokerExecution, (self.account, execution_id)).superseded_by = by
        self._session.flush()

    # ---- cash and what changes it without a fill ---------------------------
    @property
    def opening_cash(self) -> float | None:
        return self._session.scalar(select(BrokerLedger.opening_cash)
                                    .where(BrokerLedger.account == self.account))

    def set_opening_cash(self, cash: float) -> None:
        self._session.execute(update(BrokerLedger).where(BrokerLedger.account == self.account)
                              .values(opening_cash=cash))

    def events(self) -> list[dict]:
        rows = self._session.scalars(select(BrokerEvent).where(BrokerEvent.account == self.account)
                                     .order_by(BrokerEvent.ts, BrokerEvent.event_id))
        return [{f: getattr(r, f) for f in EVENT_FIELDS} for r in rows]

    def add_event(self, event: dict) -> bool:
        """False when this event is already recorded."""
        if self._session.get(BrokerEvent, (self.account, event["event_id"])) is not None:
            return False
        self._session.add(BrokerEvent(account=self.account, **event))
        self._session.flush()
        return True

    # ---- exits in progress ---------------------------------------------------
    def exit(self, trade_id: str) -> dict | None:
        row = self._session.get(BrokerExit, (self.account, trade_id), populate_existing=True)
        return None if row is None else {f: getattr(row, f) for f in EXIT_FIELDS}

    def unfinished_exits(self) -> list[dict]:
        rows = self._session.scalars(
            select(BrokerExit).where(BrokerExit.account == self.account, BrokerExit.state != "done")
            .order_by(BrokerExit.updated_at, BrokerExit.trade_id))
        return [{f: getattr(r, f) for f in EXIT_FIELDS} for r in rows]

    def save_exit(self, record: dict) -> None:
        self._session.merge(BrokerExit(account=self.account, updated_at=utcnow(), **record))
        self._commit()

    def drop_exit(self, trade_id: str) -> None:
        """Nothing was owed: the trade never reached the broker."""
        self._session.execute(delete(BrokerExit).where(BrokerExit.account == self.account,
                                                       BrokerExit.trade_id == trade_id))
        self._commit()


class BrokerLedgerRepository:
    """Executions, the unconfirmed order and the exits in progress of a real broker account.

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
