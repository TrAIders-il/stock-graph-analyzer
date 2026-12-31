"""The contract every context-based intraday setup implements.

A setup is a pure as-of decision: given today's regular-session bars up to and
including the bar that just closed, plus the prior-day context, does it fire,
and with what entry / stop / target? No I/O, no ``now()``, no Streamlit, so the
backtest harness can step it bar by bar and a test can prove it never peeks
ahead (see ``tests/test_setups.py``).

A setup module exposes:
- ``NAME`` (str) and a frozen config dataclass with the knobs it sweeps over;
- ``VARIANTS`` — the config rows the harness (and any future bot) iterates,
  the same "add a row, everything picks it up" rule as ``reversal.REVERSAL_VARIANTS``;
- ``signal(ctx: SetupContext, cfg) -> SetupDecision``.

``fired`` means "a position would be open now": either at the as-of bar's close
(``filled_intrabar=False``) or at a resting order's price that the as-of bar
traded through (``filled_intrabar=True``; the judge then checks that same bar's
low against the stop, stop-first).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

STOP_BUFFER = 0.001        # hard stop sits 0.1% beyond the invalidation level
MIN_RR      = 1.0          # skip any trade whose target is < 1R away


@dataclass(frozen=True)
class SetupContext:
    session: pd.DataFrame                 # today's 09:30.. ET bars, as-of bar last
    prev_session: pd.DataFrame | None     # the previous regular session's bars
    premarket: pd.DataFrame | None        # today's 04:00–09:25 ET bars
    prev_close: float | None
    daily: pd.DataFrame | None            # daily bars strictly before today
    # Optional context, added 2026-11-10; a setup that needs one and doesn't get it
    # stands aside. All strictly as-of: nothing after the session's last bar.
    history: pd.DataFrame | None = None   # regular bars of up to 14 prior sessions (unused since orb-sip failed its screen)
    market: pd.DataFrame | None = None    # QQQ's regular bars today, up to the as-of bar
    market_sign: int = 1                  # -1 for an inverse ETF (the market works against it)
    # The underlying a leveraged / inverse ETF tracks (added 2026-12-20 for
    # ``level_fade``, which reads its levels on the stock, never on the ETF): its
    # regular bars today on the same clock, its daily bars before today, and this
    # ticker's signed leverage to it. None = no reference; setups that don't read
    # it are unaffected.
    ref_session: pd.DataFrame | None = None
    ref_daily: pd.DataFrame | None = None
    ref_leverage: float | None = None
    reference_required: bool = False

    @property
    def asof(self) -> pd.Timestamp:
        """The printed START of the last completed bar."""
        return self.session.index[-1]

    @property
    def decision_at(self) -> pd.Timestamp:
        """The instant this context may be acted on: the end of that bar."""
        from ..analysis.asof import decision_at
        return decision_at(self.asof)


@dataclass(frozen=True)
class SetupDecision:
    fired: bool
    reason: str                           # why it did / didn't fire (plain English)
    setup: str
    variant: str
    entry: float | None = None
    stop: float | None = None
    target: float | None = None
    rr: float | None = None
    filled_intrabar: bool = False


def executable(dec: SetupDecision, price: float, when) -> SetupDecision | None:
    """First observed quote after the signal. No inferred historical limit fills."""
    from dataclasses import replace
    from .. import session
    if not dec.fired or not price or not np.isfinite(price):
        return None
    price = round(float(price), 4)
    if when >= session.entry_cutoff(when):
        return None
    if not 0 < dec.stop < price < dec.target:
        return None
    # The midpoint is a maximum purchase price, never chase a missed limit.
    if dec.setup == "silver_bullet" and price > dec.entry:
        return None
    return replace(dec, entry=price, rr=(dec.target - price) / (price - dec.stop),
                   filled_intrabar=False)


def fill_in_bar(dec: SetupDecision, bar, when, cost_gate: bool = True) -> SetupDecision | None:
    """The fill a simulator books in the five minutes after a signal.

    The live bot looks again every few seconds of that bar and buys at the first quote it
    accepts. So: at the open when it is acceptable. When the open is only too expensive (the
    target no longer pays for the fee, or the limit is lower), at the highest price that is
    acceptable, if the bar traded down to it. An open at or below the stop ends the signal."""
    from .. import costs

    def take(price):
        d = executable(dec, price, when)
        return d if d and (not cost_gate or costs.entry_check(d.entry, d.stop, d.target).ok) else None

    opening, low = float(bar["open"]), float(bar["low"])
    at_open = take(opening)
    if at_open or not dec.fired or not np.isfinite(opening) or opening <= dec.stop:
        return at_open
    # In whole cents: every price at or below the answer (and above the stop) is acceptable.
    lo, hi = int(np.floor(dec.stop * 100)) + 1, int(np.floor(min(opening, dec.target) * 100))
    if lo > hi or take(lo / 100) is None:
        return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if take(mid / 100) else (lo, mid - 1)
    return take(lo / 100) if low <= lo / 100 else None


def after_fill(dec: SetupDecision, sess: pd.DataFrame, k: int, best: bool = False) -> pd.DataFrame:
    """``sess`` as a position bought in bar ``k`` lives it. Bought below the open, that bar's
    high may have come first: only its close is known to be later. ``best`` keeps the high,
    for the optimistic bound."""
    if round(float(sess["open"].iloc[k]), 4) <= dec.entry:
        return sess
    out = sess.copy()
    at = out.index[k]
    out.loc[at, "open"] = dec.entry
    if not best:
        out.loc[at, "high"] = max(dec.entry, float(out.loc[at, "close"]))
    return out


def in_opening_freeze(mod, when) -> bool:
    """May this setup not decide yet? Before 09:45 only the ones marked
    ``OPENING_RANGE_OK`` may. One rule for the harness, the replay and the live bots."""
    from ..session import market_phase
    return market_phase(when) == "opening_range" and not getattr(mod, "OPENING_RANGE_OK", False)


def no(cfg, setup: str, reason: str) -> SetupDecision:
    return SetupDecision(False, reason, setup, cfg.name)


def fire(cfg, setup: str, reason: str, entry: float, stop: float, target: float,
         *, filled_intrabar: bool = False) -> SetupDecision:
    """A fired decision, or a refusal when the geometry is degenerate / < MIN_RR."""
    if (not all(np.isfinite(x) for x in (entry, stop, target))
            or not 0 < round(stop, 4) < round(entry, 4) < round(target, 4)):
        return no(cfg, setup, "degenerate geometry — stop ≥ entry")
    rr = (target - entry) / (entry - stop)
    if rr < MIN_RR - 1e-9:                 # tolerance: an exact 1R target is 1R
        return no(cfg, setup, f"target only {rr:.2f}R away (need ≥ {MIN_RR:g}R)")
    return SetupDecision(True, reason, setup, cfg.name, entry=round(entry, 4),
                         stop=round(stop, 4), target=round(target, 4),
                         rr=round(rr, 2), filled_intrabar=filled_intrabar)


def hhmm(index: pd.DatetimeIndex) -> np.ndarray:
    return np.asarray(index.strftime("%H:%M"))


def bar_ranges(df: pd.DataFrame) -> np.ndarray:
    return (df["high"] - df["low"]).to_numpy(dtype=float)


def daily_atr(daily: pd.DataFrame | None, length: int = 14) -> float | None:
    """Wilder ATR of the daily bars (days before today), or None."""
    if daily is None or len(daily) < length + 1:
        return None
    from ..analysis.indicators import atr
    v = atr(daily["high"].astype(float), daily["low"].astype(float),
            daily["close"].astype(float), length).iloc[-1]
    return float(v) if np.isfinite(v) and v > 0 else None


def market_agrees(ctx: SetupContext) -> bool | None:
    """Is the market proxy (QQQ) on the trade's side of its 09:30 open at the as-of
    bar? Long: above the open; inverse ETF (``market_sign`` -1): below. None when
    there is no market bar for this clock."""
    m = ctx.market
    if m is None or not len(m):
        return None
    m = m[m.index <= ctx.asof]
    if (not len(m) or m.index[-1] != ctx.asof or not m.index.is_unique
            or m.index[0].date() != ctx.asof.date() or m.index[0].strftime("%H:%M") != "09:30"
            or not float(m["open"].iloc[0]) > 0):
        return None
    move = float(m["close"].iloc[-1]) / float(m["open"].iloc[0]) - 1
    return bool(move * ctx.market_sign > 0)


def daily_bias_up(daily: pd.DataFrame | None, sma: int = 20) -> bool | None:
    """Last daily close above its ``sma``-day mean; None without enough history."""
    if daily is None or len(daily) < sma:
        return None
    closes = daily["close"].astype(float)
    return bool(closes.iloc[-1] > closes.iloc[-sma:].mean())
