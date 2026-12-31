"""Scored twins of two day-trade bots: same entry, but the score decides take and size.

``bot-gap-score`` copies ``bot-gap-mgd`` and ``xfade-score`` copies ``xfade-dbl-bottom``
(entry, stop, target and exit). The originals are untouched; the twins sit beside them so
the book shows whether the score helps.

**Entry score, 0-100** = market conditions + sector:
- *Conditions*: the swing score's own checks and weights, without the ones that judge the
  swing plan itself (``PLAN_ONLY``). Those cap the score at 40 whenever the swing target
  is under 3%, which says nothing about a day trade and hit half of all entries.
- *Sector*: up to 8 points either way (``sectors``), about the weight ADX has here (5 of
  73, 7%), growing with the strength of the sector's move.

The twin is judged once, when its original opens, on bars that had closed by then: a double
bottom fills inside a bar, and scoring that bar would size trades on their own first move.
So switching an original off also pauses its twin.

**Size**: weak = no trade, medium = $1,000, strong = $2,000. The cut-offs are the 25th and
75th percentiles of the condition score at each bot's entries over the 60 sessions to
2026-12-22, 128 double bottoms and only 22 gaps (gap strong is 45, one above its 75th
percentile of 44, because a quarter of its entries tie at 44) (``algolab/screens/sector_weight_2026_12_23/scores_at_entry.py``). They come
from how often scores occur, never from how the trades ended. On the app's own 55 / 75
levels the gap bot would never have been strong.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from . import sectors

log = logging.getLogger(__name__)

MEDIUM_STAKE, STRONG_STAKE = 1000.0, 2000.0
PLAN_ONLY = ("Valid setup", "Reward", "Clear path", "Not betting on", "Not fading",
             "News/analyst")
_OHLCV = ["open", "high", "low", "close", "volume"]


@dataclass(frozen=True)
class ScoredBot:
    name: str
    base: str               # the bot whose entry it copies
    medium: float           # score from which it trades
    strong: float           # score from which it doubles the stake


BOTS = (
    ScoredBot("bot-gap-score", "bot-gap-mgd", medium=36, strong=45),
    ScoredBot("xfade-score", "xfade-dbl-bottom", medium=43, strong=59),
)
BY_BASE = {b.base: b for b in BOTS}


@dataclass(frozen=True)
class Verdict:
    bot: ScoredBot
    score: float
    conditions: float
    sector: sectors.SectorRead

    @property
    def tier(self) -> str:
        return ("strong" if self.score >= self.bot.strong else
                "medium" if self.score >= self.bot.medium else "weak")

    @property
    def stake(self) -> float | None:
        """None = no trade."""
        return {"strong": STRONG_STAKE, "medium": MEDIUM_STAKE}.get(self.tier)

    def snapshot(self, base: dict) -> dict:
        """The original bot's snapshot plus the score. ``score`` itself stays as it was
        (None): that column holds swing scores, and mixing scales would spoil H2."""
        return {**base, "entry_score": self.score, "entry_conditions": self.conditions,
                "entry_tier": self.tier, "sector": self.sector.as_dict()}


def conditions_score(checks) -> float | None:
    """0-100 from swing checks (``SwingCheck`` objects or snapshot dicts), or None."""
    earned = total = 0.0
    for c in checks or ():
        get = c.get if isinstance(c, dict) else lambda k, c=c: getattr(c, k)
        weight = get("weight")
        if not weight or get("name").startswith(PLAN_ONLY):
            continue
        total += weight / 2 if get("na") else weight        # as the swing score counts n/a
        earned += weight if get("ok") and not get("na") else 0
    return earned / total * 100 if total else None


def judge(bot: ScoredBot, conditions: float, sector: sectors.SectorRead) -> Verdict:
    score = min(100.0, max(0.0, conditions + sector.points))
    return Verdict(bot, round(score, 1), round(conditions, 1), sector)


def _half_hours(i5: pd.DataFrame, i30: pd.DataFrame, decided: pd.Timestamp) -> pd.DataFrame:
    """30-minute bars as of ``decided``: the finished ones, then the forming one rebuilt
    from closed 5-minute bars (the fetched bar may already hold later prices)."""
    from .analysis.asof import half_hours
    return half_hours(i5, i30, decided)


def conditions_at(i5, i30, daily: dict, decided) -> float | None:
    """The condition score from bars that had closed by ``decided``. No news sentiment, so
    the app, the worker and the replay score a trade alike."""
    from .analysis import asof
    from .data.schema import Timeframe as T
    from .explain import UseCase
    from .explain.swing import build_swing_plan
    from .strategy import SwingPace
    from .verdict.aggregate import build_verdict
    decided = pd.Timestamp(decided)
    decided = decided.tz_convert(asof.ET) if decided.tzinfo else decided.tz_localize(asof.ET)
    i5, i30 = (sectors.eastern(f[_OHLCV]) for f in (i5, i30))
    # The same frames on both sides: the live caller hands over these three, a replay all.
    daily = {k: daily[k][_OHLCV].set_axis(asof.naive_dates(pd.DatetimeIndex(daily[k].index)))
             for k in (T.M1, T.M6, T.Y1) if daily.get(k) is not None}
    last = i5.index[i5.index + sectors.BAR <= decided]
    if not len(last):
        return None
    reports = asof.asof_reports(i5, i30, daily,
                                decided.tz_localize(None).normalize(), last[-1])
    rep = asof.decision_rep(reports)
    if rep is None:
        return None
    investor = round((build_verdict(reports).score + 1) / 2 * 100)
    plan = build_swing_plan(rep, UseCase.BUY, SwingPace.FAST, all_reports=reports,
                            price_override=float(i5["close"].loc[last[-1]]),
                            context={"investor_pct": investor})
    return conditions_score(plan.checks) if plan is not None else None


def live_verdict(base: str, ticker: str, reports, user_id: str, decided) -> Verdict | None:
    """The twin of ``base`` takes this entry at ``Verdict.stake``, or None: no twin, already
    entered or switched off, weak score, or no score. Call it once, when ``base`` opens.
    Never raises, so it can't disturb the original bot."""
    bot = BY_BASE.get(base)
    if bot is None:
        return None
    try:
        from . import virtualbook
        from .data.schema import Timeframe as T
        if virtualbook.has_open(ticker, bot.name, user_id=user_id):
            return None                                 # before any work or network read
        frames = {tf: reports[tf].df for tf in (T.D1, T.D5, T.M1, T.M6, T.Y1)
                  if reports.get(tf) is not None}
        base_score = conditions_at(frames[T.D1], frames[T.D5],
                                   {tf: frames.get(tf) for tf in (T.M1, T.M6, T.Y1)}, decided)
        if base_score is None:
            return None
        verdict = judge(bot, base_score, sectors.live_read(ticker, user_id, decided))
        return verdict if verdict.stake else None
    except Exception:
        log.exception("%s could not score %s", bot.name, ticker)
        return None


def replay_verdicts(bar, ticker: str, i5, i30, daily: dict, legs: dict | None, ref=None) -> tuple:
    """Every twin's verdict (weak ones too) at a replay bar where its original fired."""
    from .analysis.asof import decision_at
    from .data.schema import Timeframe
    fired = {"bot-gap-mgd": decision_at(bar.t)} if bar.bots.orb.fired else {}
    # a resting order filled inside this bar: only what was known at its start counts
    fired |= {d.variant: bar.t if d.filled_intrabar else decision_at(bar.t)
              for d in bar.bots.fired_setups}
    out = []
    for base, decided in fired.items():
        if base not in BY_BASE:
            continue
        score = conditions_at(i5, i30, daily, decided)
        if score is not None:
            if ref:
                if ref.get("missing") and ref.get("ticker"):
                    continue
                read = (sectors.SectorRead(reason="no_benchmark") if ref.get("missing") else
                        sectors.read(ref["ticker"], (ref["i5"], ref["daily"]),
                                     ref.get("sector") or {}, decided,
                                     -1 if ref["leverage"] < 0 else 1))
            else:
                read = sectors.read(ticker, (i5, daily.get(Timeframe.Y1)), legs or {}, decided)
            out.append(judge(BY_BASE[base], score, read))
    return tuple(out)
