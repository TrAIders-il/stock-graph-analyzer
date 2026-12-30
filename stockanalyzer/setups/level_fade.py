"""Level fade: a 52-week extreme that sits on a round number is faded, then trailed.

The user's idea (2026-12-20, worked case ANT 2026-12-17: prior all-time high 134.57
next to $135, open 134.45, low 129.97 by 10:20, buyers back by 10:40). Levels are
read on the **underlying stock**, never on a leveraged ETF.

Rules (pre-registered 2026-12-20 in ``algolab/screens/level_fade_2026_12_20/``; the
screen's numbers are in ``docs/plans/2026-12-20-level-fade-plan.md``):

- Reference: the underlying (``ctx.ref_*``: the ETF's linked stock and the ETF's
  signed leverage). Without a reference the ticker is its own (leverage +1).
- Levels: the 52-week high / low from the reference's daily bars strictly before
  today (a stock listed < 1 year ago uses its whole history: all-time). The nearest
  round number ($5 steps for $10–1000, $1 for $5–10, $0.50 under $5) must be within
  1.5% of it. Zone = [min, max] of the two.
- Side (the book is long-only): leverage < 0 (an inverse ETF) fades the reference's
  **high**: a long in the inverse ETF is a short in the stock. Leverage > 0 (the
  stock itself, or a long ETF) buys the bounce at the reference's **low**.
- A touch 0.2% before the zone signals a possible trade. The first executable
  price after observing the signal determines entry. No retroactive ETF fill.
- Stop distance uses signed leverage and the reference's remaining distance to
  invalidation, measured from synchronized closing prints.
- Exit (``trail_stop``): the hard stop until the open profit reaches +1R; then the
  stop goes to the entry (breakeven); then it rises to each broken resistance: a
  confirmed 5-min pivot high (2 bars each side) that a completed bar closed above,
  minus a 0.3% pad. Ratchet-only. Whatever is left closes at the session close (a
  day trade). There is no profit target: the decision's target sits ``target_r``
  away only because ``base.fire`` requires one. Live bots open these rows
  ``managed`` (``MANAGED``) and ``TradeRepository.manage`` runs ``trail_stop``; the
  harness judges with ``judge_trade``, the same function bar by bar.

Not modelled: news, the market's direction, volume, 1-minute fills, an ETF's
tracking error beyond the stop approximation.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .base import SetupContext, SetupDecision, fire, hhmm, no

NAME = "level_fade"
OPENING_RANGE_OK = True       # may fire before 09:45 (the ORB freeze is not its rule)
MANAGED = True                # live rows are managed: the exit is ``trail_stop``


@dataclass(frozen=True)
class LevelFadeConfig:
    name: str
    stop_pct: float = 0.02        # beyond the far side of the zone
    lookback: int = 252           # daily bars: 52 weeks
    prox: float = 0.015           # round number within 1.5% of the extreme
    near: float = 0.002           # the resting order sits 0.2% before the zone
    pad: float = 0.003            # trail 0.3% beyond a broken level
    be_at: float = 1.0            # breakeven once +1R is reached
    last_entry: str = "15:00"
    target_r: float = 10.0        # no real target: the trail exits


# One variant: the screen's pick (H20). A 1% stop (``lvl-52w-s1``) was dropped on
# 2026-12-20: −0.21 R in the harness and −0.79 R on 4 NVDA days in the gate's A/B.
VARIANTS: list[LevelFadeConfig] = [
    LevelFadeConfig("lvl-52w-s2", stop_pct=0.02),
]
CONFIGS = {cfg.name: cfg for cfg in VARIANTS}


def round_step(price: float) -> float:
    if price >= 10:
        return 5.0
    if price >= 5:
        return 1.0
    return 0.5


def zone(extreme: float, prox: float) -> tuple[float, float, float] | None:
    """(zone_low, zone_high, round number), or None when no round number is near."""
    if not extreme or extreme <= 0:
        return None
    step = round_step(extreme)
    r = round(extreme / step) * step
    if abs(r - extreme) / extreme > prox:
        return None
    return min(r, extreme), max(r, extreme), r


def reference(ctx: SetupContext):
    """(session, daily, leverage) of the reference: the linked underlying when the
    context carries one, else the ticker itself at +1."""
    if ctx.ref_leverage is not None and ctx.ref_session is not None \
            and ctx.ref_daily is not None:
        return ctx.ref_session, ctx.ref_daily, float(ctx.ref_leverage)
    return ctx.session, ctx.daily, 1.0


def plan(daily: pd.DataFrame | None, lev: float, cfg: LevelFadeConfig):
    """The day's order on the reference: (side, zone_low, zone_high, round, extreme,
    entry, stop) with side -1 = fade the high, +1 = buy the low; or a reason string."""
    if daily is None or not len(daily):
        return "no daily history for the 52-week levels"
    prior = daily.iloc[-cfg.lookback:]
    if lev < 0:
        ext = float(prior["high"].max())
        z = zone(ext, cfg.prox)
        if z is None:
            return f"52-week high {ext:.2f} is not near a round number"
        zl, zh, r = z
        return -1, zl, zh, r, ext, zl * (1 - cfg.near), zh * (1 + cfg.stop_pct)
    ext = float(prior["low"].min())
    z = zone(ext, cfg.prox)
    if z is None:
        return f"52-week low {ext:.2f} is not near a round number"
    zl, zh, r = z
    return +1, zl, zh, r, ext, zh * (1 + cfg.near), zl * (1 - cfg.stop_pct)


def first_fill(o, h, l, t, side: int, zl: float, zh: float, entry: float, last: str):
    """(bar, reference fill price) of the day's first fill, or None (also when the
    session opened through the zone). Uses only the bars it is given."""
    if not len(o):
        return None
    if (side < 0 and o[0] > zh) or (side > 0 and o[0] < zl):
        return None                                  # the edge was already broken
    for k in range(len(o)):
        if t[k] > last:
            return None
        if k == 0 and ((side < 0 and o[0] >= entry) or (side > 0 and o[0] <= entry)):
            return 0, float(o[0])
        if (side < 0 and h[k] >= entry) or (side > 0 and l[k] <= entry):
            return k, float(entry)
    return None


def signal(ctx: SetupContext, cfg: LevelFadeConfig) -> SetupDecision:
    s = ctx.session
    if s is None or not len(s):
        return no(cfg, NAME, "no session bars")
    if ctx.reference_required and (ctx.ref_session is None or ctx.ref_daily is None
                                   or ctx.ref_leverage is None):
        return no(cfg, NAME, "missing required underlying")
    rs, daily, lev = reference(ctx)
    if not np.isfinite(lev) or lev == 0:
        return no(cfg, NAME, "zero leverage")
    if rs is not s:
        rs = rs.reindex(s.index)
        if rs[["open", "high", "low", "close"]].isna().any().any():
            return no(cfg, NAME, "the underlying's bars don't line up with this ticker's")
    p = plan(daily, lev, cfg)
    if isinstance(p, str):
        return no(cfg, NAME, p)
    side, zl, zh, rnd, ext, r_entry, r_stop = p
    ro, rh, rl, rc = (rs[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close"))
    hit = first_fill(ro, rh, rl, hhmm(s.index), side, zl, zh, r_entry, cfg.last_entry)
    k = len(s) - 1
    if hit is None or hit[0] != k:
        return no(cfg, NAME, f"no fill at the {'52w high' if side < 0 else '52w low'} "
                             f"zone {zl:.2f}–{zh:.2f} now")
    r_fill = hit[1]
    if lev == 1.0 and rs is s:
        entry, stop = r_fill, r_stop
    else:
        # Translate remaining structural risk only. The fund quote sets the
        # decision price. The actual entry waits for the next tradable print.
        entry = float(s["close"].iloc[-1])
        if rc[k] <= 0 or (rc[k] - r_stop) * lev <= 0:
            return no(cfg, NAME, "underlying invalidated before the decision")
        stop = entry * (1 + lev * (r_stop / rc[k] - 1))
    what = "high" if side < 0 else "low"
    why = (f"{'fade' if side < 0 else 'bounce at'} the 52-week {what} {ext:.2f} + round "
           f"{rnd:g} (zone {zl:.2f}–{zh:.2f}, stop {r_stop:.2f} on the underlying)")
    return fire(cfg, NAME, why, entry, stop, entry + cfg.target_r * (entry - stop),
                filled_intrabar=rs is s)


# ── the exit ───────────────────────────────────────────────────────────────── #

def pivot_highs(h: np.ndarray, w: int = 2) -> list[float]:
    """Confirmed pivot highs: a bar's high ≥ the ``w`` before it and > the ``w`` after.
    The last ``w`` bars can't be pivots yet (their right side hasn't printed)."""
    return [float(h[i]) for i in range(w, len(h) - w)
            if h[i] >= h[i - w:i].max() and h[i] > h[i + 1:i + w + 1].max()]


def trail_stop(entry: float, init_stop: float, cur_stop: float,
               after_fill: pd.DataFrame, session: pd.DataFrame,
               cfg: LevelFadeConfig) -> tuple[float, str] | None:
    """The new (higher) stop for a long and why, or None. ``after_fill``: completed
    bars from the fill bar on; ``session``: today's completed regular bars."""
    risk = entry - init_stop
    if risk <= 0 or not len(session):
        return None
    armed = cur_stop >= entry - 1e-9 or (
        len(after_fill) and float(after_fill["high"].max()) >= entry + cfg.be_at * risk)
    if not armed:
        return None
    new, why = max(cur_stop, entry), f"+{cfg.be_at:g}R reached: stop to breakeven (entry, before costs)"
    h = session["high"].to_numpy(dtype=float)
    last = float(session["close"].iloc[-1])
    broken = [p for p in pivot_highs(h) if last > p]
    if broken:
        lvl = max(broken) * (1 - cfg.pad)
        if lvl > new:
            new, why = lvl, f"closed above the {max(broken):.2f} swing high: stop under it"
    if cur_stop + 1e-9 < new < last:
        return round(new, 4), why
    return None


def judge_trade(dec: SetupDecision, sess: pd.DataFrame, j: int, cfg: LevelFadeConfig,
                spread: float, target_first: bool = False) -> dict:
    """The harness's judge for this setup: ``trail_stop`` bar by bar from fill bar
    ``j``, stop-first, flat at the last bar's close. Same keys as ``harness.judge``.
    ``target_first`` gives the optimistic bound of a bar that holds both prices."""
    o, h, l, c = (sess[x].to_numpy(dtype=float) for x in ("open", "high", "low", "close"))
    t = sess.index.strftime("%H:%M")
    entry, init = float(dec.entry), float(dec.stop)
    risk = entry - init
    cur = init
    status, px, k_exit = None, None, len(sess) - 1

    def stopped(k):
        return l[k] <= cur and not (target_first and h[k] >= dec.target and o[k] > cur)

    if stopped(j):
        status, px, k_exit = "stop", min(cur, o[j]), j
    elif not dec.filled_intrabar and h[j] >= dec.target:
        status, px, k_exit = "target", dec.target, j
    else:
        upd = trail_stop(entry, init, cur, sess.iloc[j:j + 1], sess.iloc[:j + 1], cfg)
        cur = upd[0] if upd else cur
        from ..data.market_session import last_bar_clock
        cutoff = last_bar_clock(sess.index[j])
        for k in range(j + 1, len(sess)):
            if t[k] == cutoff and cur < o[k] < dec.target:
                status, px, k_exit = "eod", o[k], k
                break
            if o[k] >= dec.target:
                status, px, k_exit = "target", dec.target, k
                break
            if stopped(k):
                status = "trail" if cur > init + 1e-9 else "stop"
                px, k_exit = min(cur, o[k]), k
                break
            if h[k] >= float(dec.target):
                status, px, k_exit = "target", float(dec.target), k
                break
            upd = trail_stop(entry, init, cur, sess.iloc[j:k + 1], sess.iloc[:k + 1], cfg)
            cur = upd[0] if upd else cur
        else:
            status, px = "eod", float(c[-1])
    from .. import costs
    gross = (px - entry) / risk
    return {"status": status, "gross_r": float(gross), "net_r": costs.net_r(entry, init, gross, drag=spread),
            "risk_pct": risk / entry * 100, "exit_t": t[k_exit]}
