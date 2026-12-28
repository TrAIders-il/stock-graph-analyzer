"""Breakout candles: three small hourly candles, then a big green one, long.

A paper bot that collects data; it has **not** passed its rule (H26 in
``algolab/LEARNINGS.md``). On high-movement ETFs it averaged +0.70% a trade after costs
on $2,000 over the two months to 2026-12-22 (41 trades), all of it from one day, and
+0.03% over six months.

Rules (the screen's setting ``breakout 12 False close day``, unchanged):
- Candles: 60 minutes on the clock from 09:30 (12 five-minute bars), over the previous
  sessions and today. A candle with a missing bar is left out, and so is the half-hour one
  at the end of a day.
- Average body: the mean body of the 20 candles before a candle.
- Signal: three candles in a row with a body of at most 0.6x their average, then a green
  candle with a body of at least 1.5x its average.
- Entry: that candle's close, 10:30 to 14:30 (none in the last 55 minutes of a half day).
- Stop: 0.1% under that candle's open. No target: sold at the close. The book needs a
  target price, so one is set ``target_r`` R away, out of reach. One trade a day.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .base import (STOP_BUFFER, SetupContext, SetupDecision, fire, hhmm, no,
                   too_late_to_enter)

NAME = "breakout_candles"
_OPEN_MINUTE = 9 * 60 + 30


@dataclass(frozen=True)
class BreakoutCandlesConfig:
    name: str
    candle_bars: int = 12           # 5-minute bars in a candle
    average_bars: int = 20          # candles in the average body
    small_bars: int = 3
    small_mult: float = 0.6
    big_mult: float = 1.5
    window_start: str = "09:45"     # the entry bar's label
    window_end: str = "15:00"
    target_r: float = 20.0          # a placeholder: the exit is the close
    stake: float = 2000.0           # $ per trade (``setup_bots.stake_of``)


VARIANTS: list[BreakoutCandlesConfig] = [
    BreakoutCandlesConfig("brk-60m"),
]


def candles(bars: pd.DataFrame, k: int) -> tuple[np.ndarray, np.ndarray, pd.DatetimeIndex]:
    """(opens, closes, label of each candle's last 5-minute bar) of the complete candles."""
    idx = bars.index
    slot = (idx.hour * 60 + idx.minute - _OPEN_MINUTE) // 5
    out = bars.assign(end=idx).groupby([idx.normalize(), slot // k]).agg(
        open=("open", "first"), close=("close", "last"), end=("end", "last"),
        n=("open", "size"))
    out = out[out["n"] == k]
    return (out["open"].to_numpy(dtype=float), out["close"].to_numpy(dtype=float),
            pd.DatetimeIndex(out["end"]))


def signal(ctx: SetupContext, cfg: BreakoutCandlesConfig) -> SetupDecision:
    s = ctx.session
    if s is None or not len(s):
        return no(cfg, NAME, "no session bars")
    now = s.index[-1]
    if not cfg.window_start <= hhmm(s.index[-1:])[0] <= cfg.window_end or too_late_to_enter(now):
        return no(cfg, NAME, f"outside {cfg.window_start}-{cfg.window_end}")
    if ((now.hour * 60 + now.minute - _OPEN_MINUTE) // 5 + 1) % cfg.candle_bars:
        return no(cfg, NAME, "no candle finished on this bar")
    if ctx.history is None or not len(ctx.history):
        return no(cfg, NAME, "no earlier sessions for the average candle")
    o, c, end = candles(pd.concat([ctx.history, s]), cfg.candle_bars)
    need = cfg.average_bars + cfg.small_bars + 1
    if len(c) < need or end[-1] != now:
        return no(cfg, NAME, "not enough complete candles")
    body = np.abs(c - o)[-need:]
    # average[m] = mean of the 20 bodies before candle m, for the last four candles
    average = np.array([body[m:m + cfg.average_bars].mean() for m in range(cfg.small_bars + 1)])
    last = body[-cfg.small_bars - 1:]
    if not (last[:-1] <= cfg.small_mult * average[:-1]).all():
        return no(cfg, NAME, "the three candles before are not all small")
    if not (c[-1] > o[-1] and last[-1] >= cfg.big_mult * average[-1]):
        return no(cfg, NAME, "no big green candle")
    entry, stop = float(c[-1]), float(o[-1] * (1 - STOP_BUFFER))
    return fire(cfg, NAME, f"a big green {5 * cfg.candle_bars}-min candle after three small ones",
                entry, stop, entry + cfg.target_r * (entry - stop))
