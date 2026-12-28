"""VWAP continuation: a strong morning, a pullback to VWAP, and the turn back up, long.

A paper bot that collects data; it has **not** passed its rule (H27 in
``algolab/LEARNINGS.md``). On high-movement ETFs it averaged +0.64% a trade after costs
on $2,000 over the two months to 2026-12-22 (43 trades) and +0.36% over six months, but
the two-month figure is negative without its best day.

Rules (the screen's setting ``cont 2.0 3.0 am``, unchanged):
- VWAP and its standard deviation from 09:30, weighted by volume, on typical prices.
- Strong: three closes in a row above VWAP + 2 standard deviations.
- Pullback: a later bar trades down to VWAP. A close under VWAP - 2 deviations ends it.
- Entry: the first close above VWAP and above the bar before's high, 09:45 to 11:00.
- Stop: 0.1% under the pullback's low. Target: 3R, at least 1.5% away. Flat at the close,
  one trade a day.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .base import STOP_BUFFER, SetupContext, SetupDecision, fire, hhmm, no

NAME = "vwap_continuation"


@dataclass(frozen=True)
class VwapContinuationConfig:
    name: str
    band: float = 2.0               # standard deviations around VWAP
    strong_closes: int = 3
    window_start: str = "09:45"     # the entry bar's label
    window_end: str = "11:00"
    target_r: float = 3.0
    min_target: float = 0.015
    stake: float = 2000.0           # $ per trade (``setup_bots.stake_of``)


VARIANTS: list[VwapContinuationConfig] = [
    VwapContinuationConfig("vwap-cont-3r"),
]


def vwap_bands(high, low, close, volume) -> tuple[np.ndarray, np.ndarray]:
    """(VWAP, standard deviation) at each bar of one session."""
    price = (high + low + close) / 3
    x, w = price - price[0], np.maximum(volume, 1e-3)
    total = np.cumsum(w)
    mean = np.cumsum(w * x) / total
    sd = np.sqrt(np.maximum(np.cumsum(w * x * x) / total - mean ** 2, 0))
    sd[0] = 0.0
    return mean + price[0], sd


def pullback_low(s, cfg: VwapContinuationConfig) -> float | None:
    """The pullback's low when the turn back up comes on the session's last bar."""
    h, l, c, v = (s[k].to_numpy(dtype=float) for k in ("high", "low", "close", "volume"))
    vwap, sd = vwap_bands(h, l, c, v)
    upper, lower = vwap + cfg.band * sd, vwap - cfg.band * sd
    above, strong, low = 0, False, None              # low: set once the pullback began
    for i in range(1, len(c)):
        if sd[i] <= 0:
            continue
        if strong:
            if low is None and l[i] <= vwap[i]:
                low = l[i]
            if low is not None:
                low = min(low, l[i])
                if c[i] < lower[i]:
                    strong, low = False, None
                elif c[i] > vwap[i] and c[i] > h[i - 1]:
                    if i == len(c) - 1:
                        return float(low)
                    strong, low = False, None
        above = above + 1 if c[i] > upper[i] else 0
        if above >= cfg.strong_closes:
            strong, low = True, None
    return None


def signal(ctx: SetupContext, cfg: VwapContinuationConfig) -> SetupDecision:
    s = ctx.session
    if s is None or not len(s):
        return no(cfg, NAME, "no session bars")
    if not cfg.window_start <= hhmm(s.index[-1:])[0] <= cfg.window_end:
        return no(cfg, NAME, f"outside {cfg.window_start}-{cfg.window_end}")
    low = pullback_low(s, cfg)
    if low is None:
        return no(cfg, NAME, "no turn up from a pullback to VWAP")
    entry, stop = float(s["close"].iloc[-1]), low * (1 - STOP_BUFFER)
    target = entry + cfg.target_r * (entry - stop)
    if target < entry * (1 + cfg.min_target):
        return no(cfg, NAME, f"target under {cfg.min_target:.1%} away")
    return fire(cfg, NAME, "strong morning, pullback to VWAP, close back over the bar before",
                entry, stop, target)
