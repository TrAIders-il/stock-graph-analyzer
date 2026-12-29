from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select

from stockanalyzer.db.models import DailyReport, ReportView, Trade, TradeEvent
from stockanalyzer.db.session import session_scope

_ET = ZoneInfo("America/New_York")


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
    Trade.snapshot["score"].as_string().label("score"), Trade.release,
    Trade.snapshot["drag_per_share"].as_float().label("drag_per_share"),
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
        database; only its setup, score and execution cost are read."""
        with session_scope() as s:
            rows = s.execute(select(*_COLUMNS).where(
                Trade.user_id == user_id, Trade.status.in_(("open", "closed")),
                or_(Trade.close_reason.is_(None), Trade.close_reason != "cancelled"),
                _FILLED < end, or_(Trade.closed_ts.is_(None), Trade.closed_ts >= start),
            ).order_by(_FILLED, Trade.id))
            return [dict(row._mapping) for row in rows]

    def position(self, user_id: str, trade_id: str) -> dict | None:
        """One position, in the shape of ``positions``."""
        with session_scope() as s:
            row = s.execute(select(*_COLUMNS).where(
                Trade.user_id == user_id, Trade.id == trade_id,
                Trade.status.in_(("open", "closed")))).first()
            return dict(row._mapping) if row else None

    def get(self, user_id: str, day: date) -> dict | None:
        with session_scope() as s:
            row = s.get(DailyReport, (user_id, day))
            return {**row.payload, "updated_at": _utc(row.updated_at)} if row else None

    def saved_days(self, user_id: str) -> set[date]:
        with session_scope() as s:
            return set(s.scalars(select(DailyReport.day).where(DailyReport.user_id == user_id)))

    def first_fill(self, user_id: str) -> float | None:
        with session_scope() as s:
            return s.scalar(select(func.min(_FILLED)).where(
                Trade.user_id == user_id, Trade.status.in_(("open", "closed"))))

    def closes(self, user_id: str, first: date, last: date) -> dict[date, dict[str, float]]:
        """The closing prices kept in the saved reports, ``{day: {ticker: close}}``."""
        with session_scope() as s:
            rows = s.execute(select(DailyReport.day, DailyReport.payload["held"]).where(
                DailyReport.user_id == user_id, DailyReport.day.between(first, last)))
            return {day: {r["ticker"]: r["price"] for r in held or [] if r["price"] is not None}
                    for day, held in rows}

    def detail(self, user_id: str, trade_id: str) -> dict | None:
        """Why one trade was opened, and what its exit rules did."""
        with session_scope() as s:
            row = s.scalar(select(Trade).where(Trade.id == trade_id, Trade.user_id == user_id))
            if row is None:
                return None
            snap = row.snapshot or {}
            events = s.scalars(select(TradeEvent).where(TradeEvent.trade_id == trade_id)
                               .order_by(TradeEvent.ts))
            return {"guidance": snap.get("guidance"), "failed_checks": snap.get("failed_checks"),
                    "events": [{
                        "at": datetime.fromtimestamp(e.ts, _ET).strftime("%Y-%m-%d %H:%M"),
                        "ts": e.ts, "kind": e.kind, "price": e.price, "old_stop": e.old_stop,
                        "new_stop": e.new_stop, "detail": e.detail} for e in events]}

    def views(self, user_id: str) -> dict[str, dict]:
        with session_scope() as s:
            return {v.name: v.settings for v in s.scalars(select(ReportView).where(
                ReportView.user_id == user_id).order_by(ReportView.name))}

    def save_view(self, user_id: str, name: str, settings: dict) -> None:
        with session_scope() as s:
            s.merge(ReportView(user_id=user_id, name=name, settings=settings))

    def delete_view(self, user_id: str, name: str) -> None:
        with session_scope() as s:
            if (row := s.get(ReportView, (user_id, name))) is not None:
                s.delete(row)

    def save(self, user_id: str, day: date, payload: dict, now: datetime) -> None:
        with session_scope() as s:
            row = s.get(DailyReport, (user_id, day))
            if row is None:
                row = DailyReport(user_id=user_id, day=day)
                s.add(row)
            row.payload, row.updated_at = payload, now
