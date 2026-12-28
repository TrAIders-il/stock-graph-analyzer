"""Daily propulsion: buy an uptrend's first dip to its 8-day average, long.

From John Carter's propulsion plays (*Mastering the Trade*, ch. 18), as a day trade. A
paper bot that collects data; it has **not** passed its rule (H28 in
``algolab/LEARNINGS.md``). On high-movement ETFs it averaged +0.47% a trade after costs
on $2,000 over the two months to 2026-12-22 (37 trades), all of it from one day, and it
lost 0.81% a trade over four months and 1.23% over six.

Rules (the screen's setting ``0.04 False 3.0 day``, unchanged):
- Trend: yesterday closed above the 8-day EMA, which is above the 21-day EMA. At least
  22 daily bars, the last one from the previous session.
- Entry: a limit 0.25% above yesterday's 8-day EMA, waiting from 09:30 to 15:00 (not in the
  last 55 minutes of a half day). It fills on the day's first touch, at the open when the bar
  opens under it. Only that first touch counts.
- Stop: the 21-day EMA or 4% under the entry, whichever is lower. Target: 3R. Flat at the
  close (the book holds for days; that version lost too), one trade a day.
- It may fill in the opening range (``OPENING_RANGE_OK``): that is when most dips come.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .base import SetupContext, SetupDecision, fire, hhmm, no, too_late_to_enter

NAME = "propulsion"
OPENING_RANGE_OK = True       # the limit waits from the open


@dataclass(frozen=True)
class PropulsionConfig:
    name: str
    fast: int = 8                   # daily EMAs
    slow: int = 21
    min_days: int = 22
    front: float = 0.0025           # the limit sits this far above the fast EMA
    stop_pct: float = 0.04
    window_end: str = "15:00"       # the last fill bar's label
    target_r: float = 3.0
    stake: float = 2000.0           # $ per trade (``setup_bots.stake_of``)


VARIANTS: list[PropulsionConfig] = [
    PropulsionConfig("prop-day-3r"),
]


def _date(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return (ts.tz_localize(None) if ts.tzinfo is not None else ts).normalize()


def signal(ctx: SetupContext, cfg: PropulsionConfig) -> SetupDecision:
    s = ctx.session
    if s is None or not len(s):
        return no(cfg, NAME, "no session bars")
    if hhmm(s.index[-1:])[0] > cfg.window_end or too_late_to_enter(s.index[-1]):
        return no(cfg, NAME, f"after {cfg.window_end}")
    if ctx.daily is None or len(ctx.daily) < cfg.min_days or ctx.prev_session is None:
        return no(cfg, NAME, "not enough daily bars")
    if _date(ctx.daily.index[-1]) != _date(ctx.prev_session.index[-1]):
        return no(cfg, NAME, "yesterday's daily bar is missing")
    closes = ctx.daily["close"].astype(float)
    fast, slow = (float(closes.ewm(span=n, adjust=False).mean().iloc[-1])
                  for n in (cfg.fast, cfg.slow))
    if not float(closes.iloc[-1]) > fast > slow:
        return no(cfg, NAME, "no daily uptrend")
    limit = fast * (1 + cfg.front)
    touched = np.flatnonzero(s["low"].to_numpy(dtype=float) <= limit)
    if not len(touched) or touched[0] != len(s) - 1:
        return no(cfg, NAME, "not the first dip to the 8-day average")
    entry = min(float(s["open"].iloc[-1]), limit)
    stop = min(slow, entry * (1 - cfg.stop_pct))
    return fire(cfg, NAME, "first dip to the 8-day average in a daily uptrend",
                entry, stop, entry + cfg.target_r * (entry - stop), filled_intrabar=True)
