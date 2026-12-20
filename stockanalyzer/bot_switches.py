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
    _REPOSITORY.set(user_id, trader, enabled)
