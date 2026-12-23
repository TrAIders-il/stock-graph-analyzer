"""How hard is the stock's sector pushing in the trade's direction, right now?

``read`` turns the sector's move since 09:30 into points, at most ``MAX_POINTS`` either
way, that a scored bot adds to its 0-100 entry score (``scored_bots``; plan and evidence
in ``docs/plans/2026-12-23-sector-weight-plan.md``):

    points = MAX_POINTS x direction x coupling x tide

- **tide**, -1..+1: the benchmark's move since 09:30, divided by its usual move by this
  time of day. Full strength at 1.5 "sigma" (median absolute move / 0.6745).
- **coupling**, 0..1: the 60-day correlation of the stock with the benchmark. Nothing at
  R2 <= 25%, faded in up to 35%, so a stock the sector doesn't explain gets no points.
- **direction**: -1 for an inverse ETF.

The stock's own weight is taken out of its benchmark. Only bars that had closed by
``decided`` and days before today are read. Anything missing or stale gives 0 points and
says why. ``read`` is pure; ``live_read`` fetches the frames and never raises.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .analysis import asof
from .data.market_session import regular_bars

log = logging.getLogger(__name__)

MAX_POINTS = 8.0
# Benchmark legs per underlying; several legs are averaged as percentage moves.
BENCHMARKS: dict[str, tuple[str, ...]] = {
    "NVDA": ("SOXX",), "AMD": ("SOXX",), "MU": ("SOXX",), "INTC": ("SOXX",),
    "SNDK": ("SOXX",), "NBIS": ("CRWV", "IREN"),
}
# The stock's weight in SOXX on 2026-12-23 (top-10 holdings; not listed = not in it).
OWN_WEIGHT = {"NVDA": 0.068, "AMD": 0.089, "MU": 0.070, "INTC": 0.065}

COUPLING_DAYS, USUAL_DAYS = 60, 40
R2_NONE, R2_FULL = 0.25, 0.35
FULL_TIDE = 1.5                 # "sigmas" for a full-strength tide
MIN_USUAL = 0.002
# A move since the open grows with time^0.3 through the day (SOXL, 2020-2022: 0.36% by
# 09:35, 0.52% by 09:50, 0.76% by 11:05, 1.20% by the close).
CLOCK_POWER = 0.3
STALE = pd.Timedelta(minutes=10)
BAR = pd.Timedelta(minutes=5)
REFRESH_S = 30.0


@dataclass(frozen=True)
class SectorRead:
    points: float = 0.0
    reason: str = "ok"              # ok | no_benchmark | missing | stale | too_early | ...
    benchmark: str | None = None
    move_pct: float | None = None   # the benchmark since 09:30, own weight removed
    tide: float | None = None
    coupling: float | None = None

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def eastern(df: pd.DataFrame) -> pd.DataFrame:
    idx = pd.DatetimeIndex(df.index)
    out = df.copy()
    out.index = idx.tz_convert(asof.ET) if idx.tz is not None else idx.tz_localize(asof.ET)
    return out


def _since_open(i5: pd.DataFrame, decided: pd.Timestamp) -> tuple[float, pd.Timestamp] | str:
    """(move since 09:30, close time of the last bar) from bars closed by ``decided``."""
    bars = eastern(i5)
    bars = regular_bars(bars[(bars.index + BAR <= decided)
                             & (bars.index.normalize() == decided.normalize())])
    if not len(bars):
        return "too_early"
    if bars.index[0].strftime("%H:%M") != asof.REG_START:
        return "missing"
    end = bars.index[-1] + BAR
    if decided - end > STALE:
        return "stale"
    return float(bars["close"].iloc[-1]) / float(bars["open"].iloc[0]) - 1, end


def _days(daily: pd.DataFrame, today: pd.Timestamp) -> pd.DataFrame:
    d = daily[["open", "close"]].astype(float).copy()
    d.index = asof.naive_dates(pd.DatetimeIndex(daily.index))
    d = d[(d.index < today) & (d["open"] > 0)]
    d = d[~d.index.duplicated(keep="last")]
    return pd.DataFrame({"day": d["close"].pct_change(), "session": d["close"] / d["open"] - 1})


def read(ticker: str, stock: tuple[pd.DataFrame, pd.DataFrame],
         legs: dict[str, tuple[pd.DataFrame, pd.DataFrame]], decided, sign: int = 1) -> SectorRead:
    """The sector's push on a trade in ``ticker`` (the underlying), decided at ``decided``.

    ``stock`` and each leg are ``(5-minute bars, daily bars)``. ``sign`` is the traded
    instrument's side of the underlying (-1 = inverse ETF)."""
    names = BENCHMARKS.get(ticker.upper())
    if not names:
        return SectorRead(reason="no_benchmark")
    label = "+".join(names)
    frames = [stock, *(legs.get(n) for n in names)]
    if any(f is None or any(x is None or not len(x) for x in f) for f in frames):
        return SectorRead(reason="missing", benchmark=label)
    decided = pd.Timestamp(decided)
    decided = decided.tz_convert(asof.ET) if decided.tzinfo else decided.tz_localize(asof.ET)
    today = decided.tz_localize(None).normalize()

    now = [_since_open(f[0], decided) for f in frames]
    bad = next((x for x in now if isinstance(x, str)), None)
    if bad:
        return SectorRead(reason=bad, benchmark=label)
    w = OWN_WEIGHT.get(ticker.upper(), 0.0) if names == ("SOXX",) else 0.0
    move = (float(np.mean([x[0] for x in now[1:]])) - w * now[0][0]) / (1 - w)

    own, *rest = [_days(f[1], today) for f in frames]
    joined = pd.concat([own, sum(r.reindex(own.index) for r in rest) / len(rest)],
                       axis=1, keys=["s", "b"]).dropna()
    if len(joined) < COUPLING_DAYS:
        return SectorRead(reason="short_history", benchmark=label, move_pct=round(move * 100, 2))
    bench = (joined["b"] - w * joined["s"]) / (1 - w)
    last = slice(-COUPLING_DAYS, None)
    corr = float(np.corrcoef(joined["s"]["day"].iloc[last], bench["day"].iloc[last])[0, 1])
    fade = min(1.0, max(0.0, (corr ** 2 - R2_NONE) / (R2_FULL - R2_NONE)))
    if not corr > 0 or not fade:
        return SectorRead(reason="uncoupled", benchmark=label, move_pct=round(move * 100, 2),
                          coupling=0.0)

    minutes = max(5.0, (min(x[1] for x in now[1:]) - decided.normalize()).total_seconds() / 60 - 570)
    usual = float(bench["session"].iloc[-USUAL_DAYS:].abs().median()) * min(1.0, minutes / 390) ** CLOCK_POWER
    tide = float(np.clip(move / (max(usual, MIN_USUAL) / 0.6745) / FULL_TIDE, -1, 1))
    coupling = corr * fade
    return SectorRead(points=round(MAX_POINTS * sign * coupling * tide, 2), benchmark=label,
                      move_pct=round(move * 100, 2), tide=round(tide, 3),
                      coupling=round(coupling, 3))


# --------------------------------------------------------------------------- #
# Live frames.
# --------------------------------------------------------------------------- #
_MEMO: dict = {}


def _frames(ticker: str, provider=None, clock=None) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """(live 5-minute frame, daily bars), re-read at most every ``REFRESH_S`` seconds."""
    from .data.providers import get_provider
    from .data.schema import Timeframe
    now = (clock or time.monotonic)()
    hit = _MEMO.get(ticker)
    if hit is not None and now - hit[0] < REFRESH_S:
        return hit[1]
    try:
        prov = provider or get_provider()
        out = (prov.fetch_cached(ticker, Timeframe.D1, live_mode=True),
               prov.fetch_cached(ticker, Timeframe.Y1))
    except Exception:
        log.warning("no frames for %s; its sector reads 0 points", ticker)
        out = None
    _MEMO[ticker] = (now, out)
    return out


def underlying_of(ticker: str, user_id: str) -> tuple[str, int]:
    """(underlying, side): SNDQ -> (SNDK, -1) through the user's ETF links."""
    from . import etf_links
    link = next((x for x in etf_links.load(user_id=user_id) if x.etf == ticker.upper()), None)
    return (link.underlying, link.sign) if link else (ticker.upper(), 1)


def live_read(ticker: str, user_id: str, decided) -> SectorRead:
    """``read`` on live frames. Any failure is 0 points with a reason."""
    try:
        name, sign = underlying_of(ticker, user_id)
        if name not in BENCHMARKS:
            return SectorRead(reason="no_benchmark")
        return read(name, _frames(name), {n: _frames(n) for n in BENCHMARKS[name]}, decided, sign)
    except Exception:
        log.exception("sector read failed for %s", ticker)
        return SectorRead(reason="error")
