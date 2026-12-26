from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import func, or_, select

from stockanalyzer.db.models import DailyReport, Trade
from stockanalyzer.db.session import session_scope


def _utc(moment: datetime) -> datetime:
    """SQLite hands back naive datetimes; every stored value is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# When the position was filled. Rows older than ``activated_ts`` fall back to the open.
_FILLED = func.coalesce(Trade.activated_ts, Trade.opened_ts)
_COLUMNS = (
    Trade.id, Trade.ticker, Trade.trader, Trade.entry, Trade.stop, Trade.target,
    Trade.init_stop, Trade.shares, Trade.stake, Trade.fee_usd, Trade.exit_price,
    Trade.close_reason, Trade.closed_ts, Trade.pnl_usd, Trade.pnl_pct, Trade.cohort_id,
    _FILLED.label("filled_ts"), Trade.snapshot["setup"].as_string().label("setup"),
)


class DailyReportRepository:
    """The frozen daily reports, and the light trade rows they are built from."""

    def owners(self) -> list[str]:
        """Users with at least one trade in the book."""
        with session_scope() as s:
            return list(s.scalars(select(Trade.user_id).distinct().order_by(Trade.user_id)))

    def positions(self, user_id: str, start: float, end: float) -> list[dict]:
        """Every position held at some moment in ``[start, end)``, oldest fill first.
        Armed orders that never filled are left out. The big ``snapshot`` stays in the
        database; only its setup name is read."""
        with session_scope() as s:
            rows = s.execute(select(*_COLUMNS).where(
                Trade.user_id == user_id, Trade.status.in_(("open", "closed")),
                or_(Trade.close_reason.is_(None), Trade.close_reason != "cancelled"),
                _FILLED < end, or_(Trade.closed_ts.is_(None), Trade.closed_ts >= start),
            ).order_by(_FILLED, Trade.id))
            return [dict(row._mapping) for row in rows]

    def get(self, user_id: str, day: date) -> dict | None:
        with session_scope() as s:
            row = s.get(DailyReport, (user_id, day))
            return {**row.payload, "updated_at": _utc(row.updated_at)} if row else None

    def save(self, user_id: str, day: date, payload: dict, now: datetime) -> None:
        with session_scope() as s:
            row = s.get(DailyReport, (user_id, day))
            if row is None:
                row = DailyReport(user_id=user_id, day=day)
                s.add(row)
            row.payload, row.updated_at = payload, now
