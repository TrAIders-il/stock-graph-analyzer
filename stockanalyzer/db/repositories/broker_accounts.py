from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from stockanalyzer.db.models import BrokerAccount, BrokerStatus
from stockanalyzer.db.session import session_scope

ACCOUNT_FIELDS = (
    "broker", "mode", "ibkr_account", "ibkr_host", "ibkr_port", "ibkr_client_id",
    "copy_enabled", "linked_traders", "max_order_usd", "daily_loss_limit_usd",
)


def _utc(moment: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; every stored value is UTC."""
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _account(row: BrokerAccount) -> dict:
    out = {f: getattr(row, f) for f in ACCOUNT_FIELDS}
    out["linked_traders"] = list(row.linked_traders or [])
    out.update(user_id=row.user_id, check_requested_at=_utc(row.check_requested_at),
               updated_at=_utc(row.updated_at))
    return out


def _status(row: BrokerStatus) -> dict:
    return {
        "user_id": row.user_id, "checked_at": _utc(row.checked_at),
        "connected": bool(row.connected), "detail": row.detail or "",
        "account": row.account, "positions": list(row.positions or []),
        "open_orders": list(row.open_orders or []),
    }


class BrokerAccountRepository:
    """One broker account per user, plus what the worker last saw on it.

    The app writes ``broker_accounts``; only the radar worker writes ``broker_status``."""

    def get(self, user_id: str) -> dict | None:
        with session_scope() as s:
            row = s.get(BrokerAccount, user_id)
            return _account(row) if row else None

    def all(self) -> list[dict]:
        with session_scope() as s:
            return [_account(r) for r in s.scalars(select(BrokerAccount))]

    def save(self, user_id: str, fields: dict) -> dict:
        unknown = set(fields) - set(ACCOUNT_FIELDS)
        if unknown:
            raise ValueError(f"unknown broker account fields: {sorted(unknown)}")
        with session_scope() as s:
            row = s.get(BrokerAccount, user_id)
            if row is None:
                row = BrokerAccount(user_id=user_id)
                s.add(row)
            for key, value in fields.items():
                setattr(row, key, list(value) if key == "linked_traders" else value)
            s.flush()
            return _account(row)

    def delete(self, user_id: str) -> None:
        with session_scope() as s:
            for model in (BrokerStatus, BrokerAccount):
                row = s.get(model, user_id)
                if row is not None:
                    s.delete(row)

    def request_check(self, user_id: str, now: datetime) -> bool:
        with session_scope() as s:
            row = s.get(BrokerAccount, user_id)
            if row is None:
                return False
            row.check_requested_at = now
            return True

    def status(self, user_id: str) -> dict | None:
        with session_scope() as s:
            row = s.get(BrokerStatus, user_id)
            return _status(row) if row else None

    def save_status(self, user_id: str, *, checked_at: datetime, connected: bool,
                    detail: str, account: dict | None, positions: list[dict],
                    open_orders: list[dict]) -> None:
        with session_scope() as s:
            row = s.get(BrokerStatus, user_id)
            if row is None:
                row = BrokerStatus(user_id=user_id)
                s.add(row)
            row.checked_at, row.connected, row.detail = checked_at, connected, detail[:2000]
            row.account, row.positions, row.open_orders = account, positions, open_orders
