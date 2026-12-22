from __future__ import annotations

from sqlalchemy import select

from stockanalyzer.db.models import BotSwitch, BotSwitchEvent
from stockanalyzer.db.session import session_scope


class BotSwitchRepository:
    def disabled(self, user_id: str) -> set[str]:
        """The traders this user switched off."""
        with session_scope() as s:
            return set(s.scalars(select(BotSwitch.trader).where(
                BotSwitch.user_id == user_id, BotSwitch.enabled.is_(False))))

    def set(self, user_id: str, trader: str, enabled: bool) -> None:
        with session_scope() as s:
            row = s.scalar(select(BotSwitch).where(BotSwitch.user_id == user_id,
                                                   BotSwitch.trader == trader))
            was = True if row is None else row.enabled
            if row is None:
                s.add(BotSwitch(user_id=user_id, trader=trader, enabled=bool(enabled)))
            else:
                row.enabled = bool(enabled)
            if was != bool(enabled):          # log real flips only
                s.add(BotSwitchEvent(user_id=user_id, trader=trader, enabled=bool(enabled)))

    def events(self, user_id: str, limit: int | None = None) -> list[dict]:
        """This user's switch flips, newest first."""
        with session_scope() as s:
            q = (select(BotSwitchEvent).where(BotSwitchEvent.user_id == user_id)
                 .order_by(BotSwitchEvent.at.desc(), BotSwitchEvent.id.desc()))
            if limit:
                q = q.limit(limit)
            return [{"trader": e.trader, "enabled": e.enabled, "at": e.at}
                    for e in s.scalars(q)]
