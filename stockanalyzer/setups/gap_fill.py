"""Gap-fill reclaim — an up-gap that fills back to the prior close and holds it, long.

Murphy (Technical Analysis of the Financial Markets, ch. 4): gaps act as support
once they are revisited, and a broken resistance level turns into support ("role
reversal"). After an up-gap, a fill that stops at the prior close and reclaims
the session VWAP says the old close held as support. 2026-11-27 (Black Friday) is
the case this came from: the semiconductors gapped +3–9%, sold off to the 11-25
close by 09:45–10:05, held it and rallied into the close.

Rules (pre-registered 2026-11-29, before the harness run; the same spec was first
screened off-repo on 46 tech tickers x 60 sessions: +19.4 R on 11-27 alone,
−0.03 R per trade on the other 26 gap days, so this enters as a hypothesis, H19):
- Gap: today's 09:30 open is at least +2% above the previous close.
- Fill and hold: the session low so far fills at least 75% of the gap, stays at or
  above the previous close −1%, and was printed by the 10:45 bar.
- Trigger: between 09:45 and 11:00, the first bar after that low that closes above
  the session VWAP **and** above the previous bar's high, without undercutting the
  low. Entry at that bar's close.
- Stop: 0.1% under the session low. Target: 2R. One trade per day.

Not modelled: earnings gaps (no calendar in the context), sector breadth (several
names filling together, the post-hoc feature that separated 11-27 from the losing
days), and volume (yfinance 5-min volume is a time-of-day clock, LEARNINGS
2026-10-21).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .base import STOP_BUFFER, SetupContext, SetupDecision, fire, hhmm, no

NAME = "gap_fill_reclaim"


@dataclass(frozen=True)
class GapFillConfig:
    name: str
    min_gap: float = 0.02          # 09:30 open ≥ prev close +2%
    min_fill: float = 0.75         # the low fills ≥ 75% of the gap ...
    hold_below: float = 0.01       # ... and stays ≥ prev close −1%
    low_by: str = "10:45"          # the fill low is printed by this bar
    entry_start: str = "09:45"
    entry_end: str = "11:00"
    target_r: float = 2.0


VARIANTS: list[GapFillConfig] = [GapFillConfig("gfr-2r")]


def session_vwap(h, l, c, v) -> np.ndarray:
    """Cumulative VWAP of the session's typical price; the plain running mean of the
    typical price where no volume has printed yet."""
    tp = (h + l + c) / 3.0
    cv = np.cumsum(v)
    mean_tp = np.cumsum(tp) / np.arange(1, len(tp) + 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        vw = np.cumsum(tp * v) / cv
    return np.where(cv > 0, vw, mean_tp)


def find_entry(o, h, l, c, v, t, prev_close: float, cfg: GapFillConfig):
    """``(i, entry, low)`` of the first reclaim in these bars, or ``None``. Uses only
    the bars it is given."""
    n = len(c)
    if n < 2 or not prev_close or prev_close <= 0:
        return None
    o0 = o[0]
    if o0 / prev_close - 1 < cfg.min_gap:
        return None
    vw = session_vwap(h, l, c, v)
    gap = o0 - prev_close
    for i in range(1, n):
        if t[i] > cfg.entry_end:
            return None
        if t[i] < cfg.entry_start:
            continue
        lo_i = int(np.argmin(l[:i]))
        lo = l[lo_i]
        if t[lo_i] > cfg.low_by:
            continue
        if (o0 - lo) / gap < cfg.min_fill or lo < prev_close * (1 - cfg.hold_below):
            continue
        if l[i] < lo:
            continue
        if c[i] > vw[i] and c[i] > h[i - 1]:
            return i, float(c[i]), float(lo)
    return None


def signal(ctx: SetupContext, cfg: GapFillConfig) -> SetupDecision:
    s = ctx.session
    if s is None or len(s) < 2:
        return no(cfg, NAME, "not enough session bars")
    if not ctx.prev_close:
        return no(cfg, NAME, "no previous close")
    o, h, l, c = (s[col].to_numpy(dtype=float) for col in ("open", "high", "low", "close"))
    v = s["volume"].to_numpy(dtype=float) if "volume" in s else np.zeros(len(s))
    gap = o[0] / ctx.prev_close - 1
    if gap < cfg.min_gap:
        return no(cfg, NAME, f"gap {gap * 100:+.1f}% < +{cfg.min_gap * 100:.0f}%")
    hit = find_entry(o, h, l, c, v, hhmm(s.index), float(ctx.prev_close), cfg)
    if hit is None or hit[0] != len(s) - 1:
        return no(cfg, NAME, "no held gap fill reclaiming VWAP now")
    _, entry, lo = hit
    stop = lo * (1 - STOP_BUFFER)
    return fire(cfg, NAME, f"gap {gap * 100:+.1f}% filled to ${lo:.2f}, held, VWAP reclaimed",
                entry, stop, entry + cfg.target_r * (entry - stop))
