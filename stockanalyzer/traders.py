"""Every trader in the virtual book, grouped for the Info tab.

``virtualbook.TRADER_RULES`` says what each trader does; this module says which
kind of trading it is and whether it is still live. A test fails when a trader is
added to ``TRADER_RULES`` without being classified here, so the Info tab can never
silently miss a bot.

**Names.** A trader's name is stored with every trade, so it is permanent: never rename
it or use it again. Its prefix says which setup it trades (``SETUP_OF_PREFIX``), so
every version of one setup is listed together. Once a bot has traded, its rules are
frozen: an optimization is a new bot with a new name under the same prefix, and
``BASED_ON`` names the bot it changes. Old and new run side by side until one retires.

**Retiring a bot**: take it out of its live list (``setup_bots.LIVE_VARIANTS`` for a
setup), add it to ``RETIRED`` and write "(retired YYYY-MM-DD)" in its ``TRADER_RULES``
text. Keep its row in the setup's ``VARIANTS`` so backtests can still compare against it.
A bot that another one copies (``scored_bots``) retires after its copy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from stockanalyzer.virtualbook import TRADER_RULES

DAY = "day"
LONG = "long"
MANUAL = "manual"

CATEGORIES = (DAY, LONG, MANUAL)
CATEGORY_LABELS = {
    DAY: "Day trade",
    LONG: "Long term (swing, held for days)",
    MANUAL: "Manual",
}

# Intraday bots enter and exit within one session (horizon 1 day); the swing-plan bots
# hold for days (horizon 3 days). "me" is the owner's own 📒 Virtual BUY button.
CATEGORY_OF = {
    "me": MANUAL,
    "bot-GO": LONG,
    "bot-70": LONG,
    "bot-BRK": LONG,
    "bot-gap-fixed": DAY,
    "bot-gap-mgd": DAY,
    "rev-trend-touch": DAY,
    "rev-trend-confirm": DAY,
    "rev-strong-touch": DAY,
    "rev-strong-confirm": DAY,
    "rev-trend-vol": DAY,
    "rev-strong-vol": DAY,
    "sb-am-bias": DAY,
    "sb-mkt": DAY,
    "xfade-dbl-bottom": DAY,
    "xfade-chop": DAY,
    "xfade-early-1r": DAY,
    "lvl-52w-s2": DAY,
    "brk-60m": DAY,
    "vwap-cont-3r": DAY,
    "prop-day-3r": DAY,
    "bot-gap-score": DAY,
    "xfade-score": DAY,
}

# Name prefix -> the setup, as the Info tab shows it. The first match wins.
SETUP_OF_PREFIX = (
    ("xfade-", "Double bottom"),
    ("rev-", "Reversal"),
    ("sb-", "Silver Bullet"),
    ("lvl-", "Level fade"),
    ("brk-", "Breakout candles"),
    ("vwap-", "VWAP continuation"),
    ("prop-", "Daily propulsion"),
    ("bot-gap-", "Gap and Go"),
    ("bot-", "Swing plan"),
    ("me", "Manual"),
)

# The bot each version was made from; absent = the first of its setup.
BASED_ON = {
    "rev-trend-vol": "rev-trend-confirm",
    "rev-strong-vol": "rev-strong-touch",
    "sb-mkt": "sb-am-bias",
    "xfade-chop": "xfade-dbl-bottom",
    "xfade-early-1r": "xfade-dbl-bottom",
    "xfade-score": "xfade-dbl-bottom",
    "bot-gap-score": "bot-gap-mgd",
}

# No longer open new trades. Their open positions are still marked and managed
# until they close, so they stay in the book.
RETIRED = frozenset({
    "bot-BRK", "bot-gap-fixed", "rev-trend-touch", "rev-strong-confirm",
})

# The day each trader started trading in the book (first in the code; for the setup
# bots, the day they went live). A test fails when a trader has no date.
ADDED = {
    "me": "2026-06-10",
    "bot-GO": "2026-06-10",
    "bot-70": "2026-06-10",
    "bot-BRK": "2026-06-10",
    "bot-gap-fixed": "2026-06-21",
    "bot-gap-mgd": "2026-06-21",
    "rev-trend-touch": "2026-07-22",
    "rev-trend-confirm": "2026-07-22",
    "rev-strong-touch": "2026-07-22",
    "rev-strong-confirm": "2026-07-22",
    "rev-trend-vol": "2026-11-26",
    "rev-strong-vol": "2026-11-26",
    "sb-am-bias": "2026-11-26",
    "sb-mkt": "2026-11-26",
    "xfade-dbl-bottom": "2026-11-26",
    "xfade-chop": "2026-11-26",
    "lvl-52w-s2": "2026-12-20",
    "bot-gap-score": "2026-12-23",
    "xfade-score": "2026-12-23",
    "xfade-early-1r": "2026-12-27",
    "brk-60m": "2026-12-28",
    "vwap-cont-3r": "2026-12-28",
    "prop-day-3r": "2026-12-28",
}


@dataclass(frozen=True)
class Trader:
    name: str
    category: str
    live: bool
    rule: str
    added: str | None = None
    retired: str | None = None


def registry() -> list[Trader]:
    """All traders, in ``TRADER_RULES`` order."""
    return [
        Trader(name=name, category=CATEGORY_OF.get(name, DAY),
               live=name not in RETIRED, rule=rule, added=ADDED.get(name),
               retired=retired_on(name))
        for name, rule in TRADER_RULES.items()
    ]


def retired_on(name: str) -> str | None:
    """The retirement date written in the trader's rule, "(retired YYYY-MM-DD)"."""
    if name not in RETIRED:
        return None
    m = re.search(r"\(retired (\d{4}-\d{2}-\d{2})\)", TRADER_RULES.get(name, ""))
    return m.group(1) if m else None


def setup_of(name: str) -> str:
    """The setup a trader belongs to, from its name's prefix; "Other" if none fits."""
    return next((label for prefix, label in SETUP_OF_PREFIX if name.startswith(prefix)),
                "Other")


def is_current(name: str) -> bool:
    """A trader that exists now: registered and not retired. Trades of anything else
    stay in the book for learning but are left out of the app's statistics."""
    return name in TRADER_RULES and name not in RETIRED


def split_current(positions: list[dict]) -> tuple[list[dict], list[dict]]:
    """(positions of current traders, positions of retired or unknown traders)."""
    cur = [p for p in positions if is_current(p["trader"])]
    old = [p for p in positions if not is_current(p["trader"])]
    return cur, old


def category_of(name: str) -> str:
    """The category of a trader; a trader this module doesn't know counts as day trade."""
    return CATEGORY_OF.get(name, DAY)


def by_category(category: str, *, live: bool | None = None) -> list[Trader]:
    return [t for t in registry()
            if t.category == category and (live is None or t.live == live)]
