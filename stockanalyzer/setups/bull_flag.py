"""Bull flag — a sharp intraday pole, a short shallow pause, a break of the pole top, long.

Murphy (Technical Analysis of the Financial Markets, ch. 6, "Flags and pennants"):
a continuation pattern after a steep, almost vertical move; prices pause in a
small, tight range that drifts against the trend, then resume in the trend's
direction. The flag "flies at half-mast": the move after the break tends to
repeat the pole (the measuring rule). Scaled here from daily bars to 5-minute bars.

Rules (pre-registered 2026-11-29, before any run):
- Pole top P: a bar between 09:40 and 14:00 ET whose high is the session high so
  far. The pole is the rise from the lowest low of the 6 bars up to P to P's high;
  it must be at least 3x the median 5-min bar range of the 24 bars before the pole
  (the previous session's last bars fill in for an opening pole).
- Flag: at least 3 and at most 12 bars after P, none trading above P's high, and
  the flag's low retracing at most 50% of the pole.
- Entry: a buy-stop at P's high, filled by the first bar after the flag that trades
  above it (at its open if it gaps over), between 10:00 and 14:30. A deeper
  retrace or a too-early new high voids that pole; a later pole may still form.
- Stop: 0.1% under the flag's low. One trade per variant per day.
- Variants: ``flag-mm`` targets the measured move (entry + pole height);
  ``flag-2r`` targets 2R. The two are an A/B on the measuring rule.

Not modelled: volume (Murphy wants a heavy-volume pole and a light-volume flag;
yfinance 5-min volume is a time-of-day clock, LEARNINGS 2026-10-21) and the
pennant variant (converging trendlines).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .base import STOP_BUFFER, SetupContext, SetupDecision, fire, hhmm, no

NAME = "bull_flag"


@dataclass(frozen=True)
class BullFlagConfig:
    name: str
    pole_start: str = "09:40"      # earliest pole top
    pole_end: str = "14:00"        # latest pole top
    entry_start: str = "10:00"
    entry_end: str = "14:30"
    pole_bars: int = 6             # the pole rises within this many bars
    base_bars: int = 24            # "normal" bar = median range of this many bars
    pole_mult: float = 3.0         # pole ≥ 3x a normal bar
    min_flag: int = 3
    max_flag: int = 12
    max_retrace: float = 0.5       # the flag gives back ≤ 50% of the pole
    target: str = "measured"       # "measured" (entry + pole) or "r"
    target_r: float = 2.0


VARIANTS: list[BullFlagConfig] = [
    BullFlagConfig("flag-mm"),
    BullFlagConfig("flag-2r", target="r"),
]


def find_entry(o, h, l, t, base_ranges, cfg: BullFlagConfig):
    """``(e, entry, flag_low, pole_height, p)`` of the first flag break in these bars,
    or ``None``. ``base_ranges`` holds the bar ranges of earlier bars (the previous
    session's tail) that come before index 0. Uses only the bars it is given."""
    n = len(h)
    k = len(base_ranges)
    ranges = np.concatenate([base_ranges, h - l])
    run_high = np.maximum.accumulate(h)
    for p in range(1, n):
        if not (cfg.pole_start <= t[p] <= cfg.pole_end) or h[p] < run_high[p]:
            continue
        a = max(0, p - cfg.pole_bars)
        height = h[p] - l[a:p + 1].min()
        base = ranges[max(0, k + a - cfg.base_bars):k + a]
        if len(base) < cfg.base_bars // 2 or height < cfg.pole_mult * float(np.median(base)):
            continue
        floor = h[p] - cfg.max_retrace * height
        for e in range(p + 1, min(p + cfg.max_flag + 2, n)):
            if h[e] > h[p]:
                if e - p - 1 < cfg.min_flag:
                    break                       # broke out before a flag formed
                if not (cfg.entry_start <= t[e] <= cfg.entry_end):
                    break
                flag_low = float(l[p + 1:e].min())
                return e, float(max(h[p], o[e])), flag_low, float(height), p
            if l[e] < floor:
                break                           # too deep for a flag
    return None


def signal(ctx: SetupContext, cfg: BullFlagConfig) -> SetupDecision:
    s = ctx.session
    if s is None or len(s) < 5:
        return no(cfg, NAME, "not enough session bars")
    o, h, l = (s[col].to_numpy(dtype=float) for col in ("open", "high", "low"))
    prev = ctx.prev_session
    base = ((prev["high"] - prev["low"]).to_numpy(dtype=float)[-cfg.base_bars:]
            if prev is not None and len(prev) else np.zeros(0))
    hit = find_entry(o, h, l, hhmm(s.index), base, cfg)
    if hit is None or hit[0] != len(s) - 1:
        return no(cfg, NAME, "no bull flag breaking its pole top now")
    _, entry, flag_low, height, p = hit
    stop = flag_low * (1 - STOP_BUFFER)
    target = entry + height if cfg.target == "measured" else entry + cfg.target_r * (entry - stop)
    return fire(cfg, NAME, f"flag after the {hhmm(s.index)[p]} pole broke ${h[p]:.2f}",
                entry, stop, target, filled_intrabar=True)
