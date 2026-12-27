from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_, func, or_, select

from stockanalyzer.db.models import Trade, TradeOutcome
from stockanalyzer.db.session import session_scope

_FILLED = func.coalesce(Trade.activated_ts, Trade.opened_ts)


class TradeQualityRepository:
    """``trade_outcomes``: what the 5-minute bars say about each closed trade."""

    def pending(self, closed_before: float, version: int, *, retry_before: datetime,
                retry_from: float) -> list[dict]:
        """Closed trades of every user to measure, newest first: never measured,
        measured by an older version, or missing and worth another try (closed since
        ``retry_from``, last tried before ``retry_before``)."""
        missing = TradeOutcome.payload["missing"].as_string().is_not(None)
        with session_scope() as s:
            rows = s.execute(select(
                Trade.id, Trade.user_id, Trade.ticker, Trade.entry, Trade.init_stop, Trade.shares,
                Trade.exit_price, Trade.close_reason, Trade.closed_ts, _FILLED.label("filled_ts"),
            ).outerjoin(TradeOutcome, TradeOutcome.trade_id == Trade.id).where(
                Trade.status == "closed", Trade.closed_ts < closed_before,
                Trade.exit_price.is_not(None),
                or_(Trade.close_reason.is_(None), Trade.close_reason != "cancelled"),
                or_(TradeOutcome.trade_id.is_(None), TradeOutcome.version < version,
                    and_(missing, Trade.closed_ts >= retry_from,
                         TradeOutcome.computed_at < retry_before)),
            ).order_by(Trade.closed_ts.desc(), Trade.id))
            return [dict(row._mapping) for row in rows]

    def save(self, trade_id: str, version: int, payload: dict, now: datetime) -> None:
        with session_scope() as s:
            s.merge(TradeOutcome(trade_id=trade_id, version=version, payload=payload,
                                 computed_at=now))

    def outcomes(self, user_id: str, start: float) -> dict[str, dict]:
        """Results of the user's trades closed since ``start``, by trade id."""
        with session_scope() as s:
            rows = s.execute(select(TradeOutcome.trade_id, TradeOutcome.payload).join(
                Trade, Trade.id == TradeOutcome.trade_id).where(
                Trade.user_id == user_id, Trade.closed_ts >= start))
            return {trade_id: payload for trade_id, payload in rows}
