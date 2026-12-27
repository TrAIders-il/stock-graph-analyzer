from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select

from stockanalyzer.db.models import BotDecision, BotSwitchEvent, WorkerSession
from stockanalyzer.db.session import session_scope


def _rows(statement) -> list[dict]:
    with session_scope() as s:
        return [{c.name: getattr(row, c.name) for c in row.__table__.columns}
                for row in s.scalars(statement)]


class ActivityRepository:
    """What the worker did besides trading: why bots stood aside, and when it ran."""

    def decisions(self, user_id: str, first: date, last: date) -> list[dict]:
        return _rows(select(BotDecision).where(
            BotDecision.user_id == user_id, BotDecision.day.between(first, last)
        ).order_by(BotDecision.day, BotDecision.ticker, BotDecision.bot))

    def sessions(self, first: date, last: date) -> list[dict]:
        return _rows(select(WorkerSession).where(
            WorkerSession.day.between(first, last)).order_by(WorkerSession.day))

    def switches(self, user_id: str, start: datetime, end: datetime) -> list[dict]:
        return _rows(select(BotSwitchEvent).where(
            BotSwitchEvent.user_id == user_id, BotSwitchEvent.at >= start,
            BotSwitchEvent.at < end).order_by(BotSwitchEvent.at.desc()))
