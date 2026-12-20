from __future__ import annotations

from sqlalchemy import select

from stockanalyzer.db.models import BotSwitch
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
            if row is None:
                s.add(BotSwitch(user_id=user_id, trader=trader, enabled=bool(enabled)))
            else:
                row.enabled = bool(enabled)
