"""Live bots for the ``stockanalyzer/setups`` modules (Silver Bullet, Double Bottom).

Each setup variant is its own bot (trader = variant name, e.g. ``sb-am-bias``), the
same way each ``REVERSAL_VARIANTS`` row is its own ``rev-*`` bot. They trade the
virtual book to collect data on new sessions (H8, H9, H15, H16 in
``algolab/LEARNINGS.md``); none has passed its keep rule yet.

The context is built the way the setups harness and the replay build it
(``setups.harness.run_day``, ``replay._setup_reads``), from the radar's live 5-minute
frame (``Timeframe.D1``: two days with pre/post-market bars):

- only **completed** bars count: a bar labelled ``t`` is done at ``t + 5 min``. The
  harness and the replay decide on a finished bar, so the forming bar is dropped;
- ``session`` = today's regular bars so far, ``prev_session`` = the previous
  regular session in the frame, ``premarket`` = today's 04:00–09:25 bars;
- ``daily`` = daily bars strictly before today; ``prev_close`` from the quote;
- ``market`` = QQQ's completed regular bars today (``sb-mkt`` only), ``market_sign``
  = −1 for an inverse ETF (``harness.fund_sign``, the harness's own rule).

A setup fires only when its trigger is the latest completed bar, so a radar that
polls at least once per 5-minute bar sees every trigger once. Execution mirrors
``replay.apply_setups``: open at the decision's entry, stop and target, one-day
horizon; a resting order that filled inside a bar whose low also reached the stop is
closed at the stop at once (stop-first, as the harness judges the fill bar).
"""
from __future__ import annotations

import functools
import logging
from datetime import timedelta

import pandas as pd

from . import costs
from .analysis import asof as _asof
from .data.market_session import regular_bars
from .setups import SETUPS
from .setups.base import SetupContext, SetupDecision

log = logging.getLogger(__name__)

BAR = timedelta(minutes=5)
MARKET = "QQQ"
# The harness and the replay skip a session with fewer than 60 of its 78 bars (a
# half day or an illiquid tape). Live, only the bars so far are known, so the same
# coverage is asked of the completed bars: ≥ 60/78 of the slots since 09:30.
MIN_COVERAGE = 60 / 78


# The setup variants that trade live, by name. A setup or variant added to
# ``SETUPS`` later stays backtest/replay-only until it is listed here (its own
# [ALGO] PR), so adding a research module never starts a bot by itself.
LIVE_VARIANTS = ("sb-am-bias", "sb-mkt", "xfade-dbl-bottom", "xfade-chop",
                 "xfade-early-1r",
                 "lvl-52w-s2", "brk-60m", "vwap-cont-3r", "prop-day-3r")


def variants() -> list[tuple]:
    """The (module, config) pairs of the live setup bots, in ``SETUPS`` order."""
    return [(m, cfg) for m in SETUPS.values() for cfg in m.VARIANTS
            if cfg.name in LIVE_VARIANTS]


def bot_names() -> list[str]:
    return [cfg.name for _, cfg in variants()]


def _et(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """The frame on a tz-aware Eastern index (a naive index is taken as Eastern)."""
    if df is None or not len(df) or not isinstance(df.index, pd.DatetimeIndex):
        return None
    idx = df.index
    idx = idx.tz_convert(_asof.ET) if idx.tz is not None else idx.tz_localize(_asof.ET)
    out = df.copy()
    out.index = idx
    return out[["open", "high", "low", "close", "volume"]].astype(float)


def _now_et(now) -> pd.Timestamp:
    ts = pd.Timestamp(now)
    return ts.tz_convert(_asof.ET) if ts.tzinfo is not None else ts.tz_localize(_asof.ET)


def _completed(df: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    return df[df.index + BAR <= now]


def _regular(df: pd.DataFrame) -> pd.DataFrame:
    return regular_bars(df)


def live_context(frame: pd.DataFrame | None, daily: pd.DataFrame | None,
                 prev_close: float | None, now, market: pd.DataFrame | None = None,
                 market_sign: int = 1, ref_frame: pd.DataFrame | None = None,
                 ref_daily: pd.DataFrame | None = None,
                 ref_leverage: float | None = None,
                 history: pd.DataFrame | None = None) -> SetupContext | None:
    """The as-of ``SetupContext`` for ``now`` from live frames, or None when there is
    no completed regular bar today or the tape is too thin (``MIN_COVERAGE``).
    ``ref_*``: the linked underlying's live frame and daily bars, and this ticker's
    signed leverage to it (``reference``); left out, there is no reference.
    ``history``: regular bars of the sessions before today (``prior_sessions``)."""
    now = _now_et(now)
    bars = _et(frame)
    if bars is None:
        return None
    bars = _completed(bars, now)
    today = now.tz_localize(None).normalize()
    dates = _asof.naive_dates(bars.index)
    session = _regular(bars[dates == today])
    if not len(session):
        return None
    slots = int((session.index[-1] - session.index[-1].normalize()
                 - pd.Timedelta(hours=9, minutes=30)) / BAR) + 1
    if len(session) < MIN_COVERAGE * slots:
        return None
    prior = sorted({d for d in dates if d < today})
    prev = _regular(bars[dates == prior[-1]]) if prior else None
    pre = bars[dates == today].between_time("04:00", _asof.REG_START, inclusive="left")
    dly = None
    if daily is not None and len(daily):
        dly = daily[_asof.naive_dates(pd.DatetimeIndex(daily.index)) < today]
    mkt = _et(market)
    if mkt is not None:
        mkt = _regular(_completed(mkt, now))
        mkt = mkt[_asof.naive_dates(mkt.index) == today]
        mkt = mkt if len(mkt) else None
    ref = {}
    rbars = _et(ref_frame)
    if rbars is not None and ref_leverage is not None and ref_daily is not None:
        rbars = _completed(rbars, now)
        rsess = _regular(rbars[_asof.naive_dates(rbars.index) == today])
        rdly = ref_daily[_asof.naive_dates(pd.DatetimeIndex(ref_daily.index)) < today]
        if len(rsess) and len(rdly):
            ref = {"ref_session": rsess, "ref_daily": rdly,
                   "ref_leverage": float(ref_leverage)}
    return SetupContext(session, prev if prev is not None and len(prev) else None,
                        pre if len(pre) else None, prev_close, dly,
                        history=history, market=mkt, market_sign=market_sign, **ref)


def decisions(ctx: SetupContext | None, opening_range: bool = False) -> list[SetupDecision]:
    """Every live setup bot's read on ``ctx``; a variant that raises stands aside.
    In the opening range (the ORB's first 15 minutes) only setups that say
    ``OPENING_RANGE_OK`` read; the others wait for 09:45 as before."""
    if ctx is None:
        return []
    out = []
    for mod, cfg in variants():
        if opening_range and not getattr(mod, "OPENING_RANGE_OK", False):
            continue
        try:
            out.append(mod.signal(ctx, cfg))
        except Exception:                      # one bad read must not stop the others
            log.exception("setup %s failed on %s", cfg.name, ctx.asof)
    return out


def stopped_on_fill(dec: SetupDecision, ctx: SetupContext) -> bool:
    """A resting order that filled inside the trigger bar, whose low also reached the
    stop: the harness and the replay count it as stopped on that bar."""
    return bool(dec.filled_intrabar and float(ctx.session["low"].iloc[-1]) <= dec.stop)


def snapshot(dec: SetupDecision, asof=None) -> dict:
    """The book snapshot of a setup trade (replay.apply_setups stores setup + reason).
    ``asof``: the fill bar's start, which a managed exit counts its bars from."""
    snap = {"setup": dec.setup, "reason": dec.reason, "kind": "immediate",
            "score": None, "label": f"{dec.setup} ({dec.variant})", "rr": dec.rr,
            "guidance": dec.reason}
    if asof is not None:
        snap["fill_bar"] = pd.Timestamp(asof).isoformat()
    return snap


def stake_of(dec: SetupDecision) -> float:
    """Dollars this variant puts into a trade: its config's ``stake``, else the book's."""
    cfgs = getattr(SETUPS.get(dec.setup), "VARIANTS", ())
    return next((c.stake for c in cfgs if c.name == dec.variant and hasattr(c, "stake")),
                costs.STAKE_USD)


def is_managed(dec: SetupDecision) -> bool:
    """Is this setup's position managed (its own exit, ``manage.assess_setup_trail``)?"""
    mod = SETUPS.get(dec.setup)
    return bool(getattr(mod, "MANAGED", False))


def needs_reference() -> bool:
    """Does any live variant read the linked underlying (``ctx.ref_*``)?"""
    return any(getattr(m, "NAME", "") == "level_fade" for m, _ in variants())


_REF_MEMO: dict = {}
REF_REFRESH_S = 30.0        # one underlying read per radar cycle, not one per call


def reference(ticker: str, user_id: str, provider=None, clock=None) -> dict:
    """``live_context`` keywords for ``ticker``'s underlying: ``{ref_frame,
    ref_daily, ref_leverage}`` when the user's ETF links name one (an auto-detected
    or typed-in link, ``etf_links``), else ``{}`` (the ticker is its own reference).
    The underlying's frames are re-read at most every ``REF_REFRESH_S`` seconds."""
    import time
    if not needs_reference():
        return {}
    try:
        from . import etf_links
        link = next((x for x in etf_links.load(user_id=user_id)
                     if x.etf == ticker.upper()), None)
    except Exception:
        log.warning("no ETF links for %s; it is its own reference", ticker)
        return {}
    if link is None or link.underlying == ticker.upper():
        return {}
    now = (clock or time.monotonic)()
    memo = _REF_MEMO.get(link.underlying)
    if memo is None or now - memo[0] >= REF_REFRESH_S:
        from .data.providers import get_provider
        from .data.schema import Timeframe
        try:
            prov = provider or get_provider()
            frame = prov.fetch_cached(link.underlying, Timeframe.D1, live_mode=True)
            daily = prov.fetch_cached(link.underlying, Timeframe.Y1)
        except Exception:
            log.warning("no frames for %s (the underlying of %s); level setups stand aside",
                        link.underlying, ticker)
            return {}
        memo = (now, frame, daily)
        _REF_MEMO[link.underlying] = memo
    return {"ref_frame": memo[1], "ref_daily": memo[2], "ref_leverage": link.leverage}


_HISTORY_MEMO: dict = {}
HISTORY_RETRY_S = 300.0     # after a failed read, wait this long before the next one


def prior_sessions(ticker: str, now, fetch=None, clock=None) -> pd.DataFrame | None:
    """Regular 5-minute bars of the sessions before today (``ctx.history``), as the
    harness builds it. They no longer change, so each ticker is read once a day; None
    when they can't be had, and the setups that need them stand aside."""
    import time
    from .setups.harness import HISTORY_SESSIONS
    tick = (clock or time.monotonic)()
    today = _now_et(now).tz_localize(None).normalize()
    day, at, bars = _HISTORY_MEMO.get(ticker.upper(), (None, 0.0, None))
    if day == today and (bars is not None or tick - at < HISTORY_RETRY_S):
        return bars
    try:
        if fetch is None:
            from .replay import yf_intraday as fetch
        frame = _regular(_et(fetch(ticker.upper(), "5m", "1mo")))
        dates = _asof.naive_dates(frame.index)
        days = sorted({d for d in dates if d < today})[-HISTORY_SESSIONS:]
        bars = frame[dates.isin(days)] if days else None
    except Exception:
        log.warning("no earlier sessions for %s; setups that need them stand aside", ticker)
        bars = None
    _HISTORY_MEMO[ticker.upper()] = (today, tick, bars)
    return bars


@functools.lru_cache(maxsize=256)
def market_sign(ticker: str) -> int:
    """−1 for an inverse ETF (from its fund name, the harness's rule), else 1."""
    from .setups.harness import fund_sign
    return fund_sign(ticker)


def prewarm_signs(tickers) -> None:
    """Look up ``market_sign`` for several tickers at once. Each lookup is a
    network read of the fund name (~0.7 s) that is then kept for the process, so
    the first scan after a start pays them side by side instead of in a row."""
    from concurrent.futures import ThreadPoolExecutor
    todo = list(dict.fromkeys(tickers))
    if len(todo) < 2:
        return
    with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
        list(pool.map(market_sign, todo))


_MARKET_MEMO: dict = {"at": 0.0, "df": None}
MARKET_REFRESH_S = 30.0     # one QQQ read per radar cycle, not one per ticker


def market_frame(provider=None, clock=None) -> pd.DataFrame | None:
    """QQQ's live 5-minute frame, re-read at most every ``MARKET_REFRESH_S`` seconds
    (the provider's own cache sits behind it), or None when it can't be had."""
    import time
    from .data.providers import get_provider
    from .data.schema import Timeframe
    now = (clock or time.monotonic)()
    if _MARKET_MEMO["df"] is not None and now - _MARKET_MEMO["at"] < MARKET_REFRESH_S:
        return _MARKET_MEMO["df"]
    try:
        df = (provider or get_provider()).fetch_cached(MARKET, Timeframe.D1, live_mode=True)
    except Exception:
        log.warning("no %s frame; setups that need the market stand aside", MARKET)
        return _MARKET_MEMO["df"]
    _MARKET_MEMO.update(at=now, df=df)
    return df
