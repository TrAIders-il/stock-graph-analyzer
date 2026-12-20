"""Turn a bot off or on from the app, without a redeploy.

A switch is per user: the owner's radar (app and radar worker) reads it on every
entry decision through ``virtualbook.has_open``, so a switched-off bot opens no new
trade from the next radar cycle on. Its open positions are still managed, marked and
closed as usual. Every bot is on until switched off (no row = on). The replay's
sandbox book has its own owner with no switches, so replays and A/B runs always see
every bot.
"""
from __future__ import annotations

from .db.repositories.bot_switches import BotSwitchRepository

_REPOSITORY = BotSwitchRepository()


def disabled(*, user_id: str) -> set[str]:
    return _REPOSITORY.disabled(user_id)


def is_enabled(trader: str, *, user_id: str) -> bool:
    return trader not in _REPOSITORY.disabled(user_id)


def set_enabled(trader: str, enabled: bool, *, user_id: str) -> None:
    """Switch a bot; a real flip is logged in ``bot_switch_events``."""
    _REPOSITORY.set(user_id, trader, enabled)


def history(*, user_id: str, limit: int | None = None) -> list[dict]:
    """Switch flips, newest first: ``{"trader", "enabled", "at"}``."""
    return _REPOSITORY.events(user_id, limit)


def since(*, user_id: str) -> dict[str, dict]:
    """Per bot that was ever flipped: its current state and when it took it."""
    out: dict[str, dict] = {}
    for event in history(user_id=user_id):           # newest first: first seen wins
        out.setdefault(event["trader"], {"enabled": event["enabled"], "at": event["at"]})
    return out
