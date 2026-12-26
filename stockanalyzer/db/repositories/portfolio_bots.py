from __future__ import annotations

import copy
from datetime import datetime, timezone

from stockanalyzer.db.models import PortfolioBot
from stockanalyzer.db.session import session_scope


def _utc(moment: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; every stored value is UTC."""
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _row(row: PortfolioBot) -> dict:
    return {"bot": row.bot, "name": row.name, "last_day": row.last_day,
            "state": copy.deepcopy(row.state), "updated_at": _utc(row.updated_at)}


class PortfolioBotRepository:
    """The portfolio bot accounts. Only the portfolio-bots worker writes them."""

    def get(self, bot: str) -> dict | None:
        with session_scope() as s:
            row = s.get(PortfolioBot, bot)
            return _row(row) if row else None

    def all(self) -> list[dict]:
        with session_scope() as s:
            return [_row(r) for r in s.query(PortfolioBot).order_by(PortfolioBot.bot)]

    def save(self, bot: str, *, name: str, state: dict, now: datetime) -> None:
        """Create or replace the account."""
        with session_scope() as s:
            row = s.get(PortfolioBot, bot)
            if row is None:
                row = PortfolioBot(bot=bot)
                s.add(row)
            row.name, row.last_day = name, state["last_day"]
            row.state = copy.deepcopy(state)
            row.updated_at = now
