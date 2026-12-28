"""Long-term portfolio bots: $10,000 paper accounts that trade whole stock indexes on
finished daily bars (Rebound Select 50, Momentum 10, Momentum 3 Markets).

They are separate from the virtual book: no user radar, no $1,000 stakes, no intraday
marks. One worker process (``python -m stockanalyzer.portfoliobots loop``, the
``portfolio-bots`` Compose service) brings every account up to date after each close
and stores it in ``portfolio_bots``; the Info page only reads it.

On its first run each account starts from its bundled history (``seed/<bot>.json``,
the account as it stood when it was added here) and replays every day since. An account
that started with more than ``costs.CAPITAL_USD`` (the bundled ones had $100,000) is scaled
down to it on its next run, with its returns unchanged.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from importlib import resources

import pandas as pd

from stockanalyzer.costs import CAPITAL_USD
from stockanalyzer.db.repositories.portfolio_bots import PortfolioBotRepository

from . import engine, rules
from .engine import BOTS, MARKET_NAMES

logger = logging.getLogger(__name__)
_REPOSITORY = PortfolioBotRepository()
EVENT_DAYS = 30                 # daily event lists kept per account (the page shows the latest)

__all__ = ["BOTS", "MARKET_NAMES", "accounts", "due", "run_once", "seed_state", "import_state", "rules"]


def accounts() -> list[dict]:
    """Every stored account, in ``BOTS`` order."""
    rows = {r["bot"]: r for r in _REPOSITORY.all()}
    return [rows[b] for b in BOTS if b in rows]


def seed_state(bot: str) -> dict:
    """The bundled starting history of a bot."""
    with resources.files(__package__).joinpath("seed", f"{bot}.json").open(encoding="utf-8") as f:
        return json.load(f)


def _last_days(st: dict) -> dict[str, str]:
    if "parts" in st:
        return {m: pt["last_day"] for m, pt in st["parts"].items()}
    return {"us": st["last_day"]}


def _expected_day(mkt: str, now: pd.Timestamp) -> pd.Timestamp:
    """The latest weekday whose bar should be final by `now` (holidays not known here)."""
    tz, done = (engine.IL, engine.TA_DONE) if mkt == "ta" else (engine.ET, engine.US_DONE)
    local = now.tz_convert(tz)
    day = pd.Timestamp(local.date())
    if local.time() < done:
        day -= pd.Timedelta(days=1)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day


def due(now: pd.Timestamp | None = None) -> bool:
    """True when some account (or its bundled seed) is behind the latest finished weekday,
    or still has to be scaled down to ``CAPITAL_USD``."""
    now = now or pd.Timestamp.now(tz="UTC")
    stored = {r["bot"]: r["state"] for r in accounts()}
    for bot in BOTS:
        st = stored.get(bot) or seed_state(bot)
        if st["start_cash"] > CAPITAL_USD:
            return True
        if any(pd.Timestamp(d) < _expected_day(m, now) for m, d in _last_days(st).items()):
            return True
    return False


def _trim(st: dict) -> None:
    ev = st.get("events", {})
    for d in sorted(ev)[:-EVENT_DAYS]:
        del ev[d]


def run_once(now: pd.Timestamp | None = None, loader=engine.download) -> dict[str, list[str]]:
    """Bring every account up to date and store it. ``loader(tickers)`` returns daily bars
    (tests pass a fake). Returns {bot: days replayed}. A bot with a held or planned stock
    that has no prices is left as it was (logged) rather than guessed."""
    now = now or pd.Timestamp.now(tz="UTC")
    prices = engine.Prices(loader(engine.all_tickers()))
    stored = {r["bot"]: r["state"] for r in accounts()}
    out = {}
    for bot, cfg in BOTS.items():
        st = stored.get(bot) or seed_state(bot)
        missing = engine.missing_prices(st, prices)
        if missing:
            logger.error("%s: no prices for %s; not updated", bot, ", ".join(missing))
            out[bot] = []
            continue
        resized = st["start_cash"] > CAPITAL_USD
        if resized:
            logger.info("%s: scaled from $%s to $%s", bot, f"{st['start_cash']:,.0f}", f"{CAPITAL_USD:,.0f}")
            rules.resize(st, CAPITAL_USD)
        splits = engine.apply_splits(st, prices)
        if splits:
            logger.info("%s: split-adjusted %s", bot, ", ".join(splits))
        out[bot] = engine.catch_up(bot, st, prices, now)
        _trim(st)
        if out[bot] or bot not in stored or splits or resized:
            _REPOSITORY.save(bot, name=cfg["name"], state=st, now=datetime.now(timezone.utc))
        logger.info("%s: %d day(s) replayed, last day %s, equity %s",
                    bot, len(out[bot]), st["last_day"], f"${rules.equity(st):,.0f}")
    return out


def import_state(bot: str, state: dict) -> None:
    """Replace an account with an exported one (e.g. a fresher copy of its history)."""
    if bot not in BOTS:
        raise ValueError(f"unknown portfolio bot {bot!r}")
    _REPOSITORY.save(bot, name=BOTS[bot]["name"], state=state, now=datetime.now(timezone.utc))
