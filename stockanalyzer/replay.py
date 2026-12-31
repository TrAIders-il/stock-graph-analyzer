"""Intraday replay — step a past trading day forward bar by bar, with no hindsight.

This is the headless half of the replay simulator (the Streamlit page is
``replay_page.py``). It answers one question honestly: *what did the engine
actually know at 10:15, and what would it have done?* Every frame handed to every
bot is reconstructed as-of that bar via ``analysis.asof`` — the same functions
``daytrade_backtest.py`` uses, so a replay and a backtest cannot disagree.

The expensive work happens once: ``precompute_day`` walks 09:45 → 15:55 and
freezes each bar's decision into an immutable ``ReplayBar``. Stepping, scrubbing
and playback are then pure lookups, which is what makes the chart animate
smoothly instead of stalling on ~120 ms of indicator math per frame.

Trades go to a **separate** sandbox book (see ``replay_db_path`` and
``db/sandbox.py``) — the same repositories as the live book, bound to a throwaway
SQLite file — so practice runs can never contaminate the real trade record the
algorithm is judged on.

No Streamlit import lives here on purpose — everything below is unit-testable.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import pandas as pd

from stockanalyzer import scored_bots, sectors, virtualbook
from stockanalyzer.analysis import asof
from stockanalyzer.setups import SETUPS, orb, reversal
from stockanalyzer.setups.base import SetupContext, SetupDecision
from stockanalyzer.analysis.daycard import DayCard, build_day_card
from stockanalyzer.data.market_session import regular_bars, last_bar_clock
from stockanalyzer.data.schema import Timeframe, validate_ohlcv
from stockanalyzer.db.sandbox import sandbox_book
from stockanalyzer.explain import snapshot
from stockanalyzer.explain.swing import build_swing_plan, is_extended
from stockanalyzer.explain.usecase import UseCase
from stockanalyzer.strategy import SwingPace
from stockanalyzer.verdict.aggregate import build_verdict

# Replay window: the opening range is complete at 09:45, and 15:55 is the last
# bar that can still be traded before the close.
REPLAY_START, REPLAY_END = "09:30", "15:55"

# Setups that are momentum plays — a mean-reversion/value veto on one of these is a
# "contradiction" (the thing the setup-isolation bypass would target).
_MOMENTUM_SETUPS = {"gap_and_go_orb", "Momentum / gap", "Breakout (volume)"}
# Score checks that are mean-reversion / value in spirit.
_MEANREV_CHECKS = ("Bollinger", "overextended", "No chase", "Buying low",
                   "Trend strength")

# Bot identities. Deliberately the *same* trader names the live radar uses
# (app.py) — isolation comes from the sandbox book, so identical names make a
# replay scorecard directly comparable, row for row, with the live one.
# bot-gap-fixed (the fixed-exit twin of bot-gap-mgd) retired 2026-11-26.
GAP_BOTS = (("bot-gap-mgd", True),)

# The swing family, mirroring app.py's `_BOTS` exactly — contrasting strategies so
# the book shows which rules actually earn their place. bot-BRK (breakout_wait,
# score ≥ 55, an armed *pending* order) retired 2026-11-26; `open_position` still
# arms a pending order for any bot whose plan is breakout_wait with a trigger.
SWING_BOTS = (
    ("bot-GO", lambda b: b.go),
    # bot-70 respects the engine's own guardrails: a high score on a with-trend
    # momentum name, NOT an extended blowoff it should never chase.
    ("bot-70", lambda b: b.score >= 70 and b.kind == "immediate" and not b.go
               and b.actionable and not b.extended),
)
SWING_BOT = SWING_BOTS[0][0]        # kept for callers that only mean bot-GO

# The auto-place toggle keys the UI owns. "setups" are the setups/ registry's
# variants: replayable here, never traded by a live bot.
BOT_KEYS = ("orb", "rev", "swing", "setups")


# --------------------------------------------------------------------------- #
# Per-bar records.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BotVerdicts:
    """Every bot's read at one bar — including *why* it stood aside.

    The blocking reason matters more than the fire/no-fire flag: it's what turns
    the replay into a teaching tool instead of a slot machine.
    """
    orb: orb.GapGoDecision
    reversals: tuple[reversal.ReversalDecision, ...]   # one per REVERSAL_VARIANTS
    swing_go: bool
    swing_block: str                    # "" when the swing plan says GO
    contradiction: str | None           # momentum setup vetoed by a mean-reversion gate
    setups: tuple[SetupDecision, ...] = ()   # one per setups/ variant; replay only

    @property
    def fired_reversals(self) -> tuple[reversal.ReversalDecision, ...]:
        return tuple(d for d in self.reversals if d.fired)

    @property
    def fired_setups(self) -> tuple[SetupDecision, ...]:
        return tuple(d for d in self.setups if d.fired)

    @property
    def any_fired(self) -> bool:
        return (self.orb.fired or bool(self.fired_reversals) or self.swing_go
                or bool(self.fired_setups))


@dataclass(frozen=True)
class ReplayBar:
    """One 5-minute bar plus the complete decision as of its close.

    ``d1`` is the as-of trailing-2-day intraday report. It is kept (rather than
    recomputed) because it is built during precompute anyway, and it is what the
    chart draws — so rendering a frame costs a dict lookup, not 120 ms of
    indicator math.
    """
    i: int
    t: pd.Timestamp
    epoch: float                        # the `now=` every book call uses
    open: float
    high: float
    low: float
    close: float
    volume: float
    d1: object                          # TimeframeReport — the chart source
    card: DayCard | None
    # Collapsed swing-plan scalars (the SwingPlan itself holds report refs).
    setup: str
    kind: str
    go: bool
    score: int
    rr: float
    entry: float
    stop: float
    target: float
    trigger: float | None
    actionable: bool
    extended: bool                      # the plan's own "too stretched" veto
    light: str
    horizon: str
    earned: int
    denom: int
    lost: tuple[tuple[str, int], ...]   # (failed check, weight lost), worst first
    snapshot: dict                      # ready to hand to open_position
    bots: BotVerdicts
    scored: tuple = ()                  # scored_bots.Verdict per twin whose original fired
    vetoes: tuple[str, ...] = ()        # the GO gates the swing plan failed (SwingPlan.vetoes)

    @property
    def clock(self) -> str:
        return self.t.strftime("%H:%M")

    @property
    def decision_at(self) -> pd.Timestamp:
        """When this bar's decision may first trade: its end, not its printed start."""
        return asof.decision_at(self.t)


@dataclass(frozen=True)
class ReplaySession:
    """A fully precomputed ticker-day, ready to step through."""
    ticker: str
    day: pd.Timestamp
    prev_close: float | None
    orange: orb.OpeningRange | None
    bars: tuple[ReplayBar, ...]
    session_full: pd.DataFrame          # REVEAL ONLY — never read while playing
    fired_bars: tuple[int, ...] = field(default=())   # bars where any bot fired

    @property
    def last(self) -> int:
        return len(self.bars) - 1

    def bar_at(self, i: int) -> ReplayBar:
        return self.bars[max(0, min(i, self.last))]

    @property
    def complete(self) -> bool:
        """Does the data reach the last regular bar? Otherwise an open exit is unknown."""
        return bool(self.bars) and self.bars[-1].clock >= min(REPLAY_END, last_bar_clock(self.day))

    @property
    def missing_bars(self) -> tuple[str, ...]:
        """Clocks of the five-minute slots between the open and the last bar that never
        printed: a halt, a thin tape or a data gap. No order fills in one of them."""
        have = self.session_full.index
        if not len(have):
            return ()
        first = have[0].normalize() + pd.Timedelta(hours=9, minutes=30)
        gone = pd.date_range(first, have[-1], freq=asof.BAR).difference(have)
        return tuple(gone.strftime("%H:%M"))


# --------------------------------------------------------------------------- #
# History loading (bypasses the provider cache — it only holds 2 days of 5m).
# --------------------------------------------------------------------------- #
def yf_intraday(ticker: str, interval: str, period: str = "1mo") -> pd.DataFrame:
    """Raw intraday OHLCV from yfinance (with pre/post), ET index."""
    import yfinance as yf

    df = yf.download(ticker, period=period, interval=interval, auto_adjust=False,
                     progress=False, threads=False, prepost=True)
    if df is None or len(df) == 0:
        raise RuntimeError(f"no {interval} data for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)
    idx = pd.DatetimeIndex(df.index)
    df.index = (idx.tz_convert(asof.ET) if idx.tz is not None
                else idx.tz_localize("UTC").tz_convert(asof.ET))
    return validate_ohlcv(df[["open", "high", "low", "close", "volume"]])


def yf_daily(ticker: str, period: str = "2y") -> pd.DataFrame:
    """Raw daily OHLCV from yfinance on tz-naive dates. Two years, so that a session of
    three months ago still gets the full year of bars the radar had that morning."""
    import yfinance as yf

    df = yf.download(ticker, period=period, interval="1d", auto_adjust=False,
                     progress=False, threads=False)
    if df is None or len(df) == 0:
        raise RuntimeError(f"no daily data for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    out = validate_ohlcv(df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]])
    out.index = asof.naive_dates(pd.DatetimeIndex(out.index))
    return out


# yfinance serves 5- and 30-minute bars for the trailing 60 days, no further back.
INTRADAY_PERIOD = "60d"
# Key of the two-year daily frame in ``history["daily"]``. The live radar never reads that
# frame; ``daily_for_day`` cuts the ones it does read out of it.
LONG = "2Y"


def load_history(ticker: str, provider=None, period: str = INTRADAY_PERIOD) -> dict:
    """~60 days of 5m + 30m intraday, plus the daily frames, for one ticker.

    The provider cache only carries 2 days of 5-min bars, so the intraday pulls go
    straight to yfinance. Callers should memoize this — it is the only network
    cost in the whole replay.
    """
    if provider is None:
        from stockanalyzer.data.providers import get_provider
        provider = get_provider("yfinance")
    i5 = yf_intraday(ticker, "5m", period)
    i30 = yf_intraday(ticker, "30m", period)
    daily = {tf: provider.fetch_cached(ticker, tf) for tf in
             (Timeframe.M1, Timeframe.M6, Timeframe.Y1, Timeframe.Y5)}
    daily[LONG] = yf_daily(ticker)
    for tf, df in daily.items():                     # normalize to tz-naive dates
        if isinstance(df.index, pd.DatetimeIndex) and df.index.tz is not None:
            df.index = df.index.tz_localize(None)
    days = asof.trading_days(i5)
    # The 6-month frame reaches back past the whole intraday window; the 1-month
    # one does not, so the oldest sessions would otherwise have no prior close.
    longest = daily[Timeframe.M6] if len(daily[Timeframe.M6]) else daily[Timeframe.M1]
    prev_close = {}
    for day in days:
        prior = longest[asof.naive_dates(longest.index) < day]
        prev_close[day] = float(prior["close"].iloc[-1]) if len(prior) else None
    return {"i5": i5, "i30": i30, "daily": daily, "days": days,
            "prev_close": prev_close, "sector": _sector_legs(ticker, provider, period)}


def with_references(hist, ticker, link=None):
    """Attach synchronized inputs to a replay without mutating cached raw histories."""
    from .etf_links import lookup
    from .setups import harness
    from .data.providers import get_provider
    h = dict(hist)
    h["market_i5"] = hist["i5"] if ticker == "QQQ" else yf_intraday("QQQ", "5m", INTRADAY_PERIOD)
    link = link or lookup(ticker)
    h["market_sign"] = link.sign if link else harness.fund_sign(ticker)
    if link is None or (not link.follows and link.source != "plain"):
        h["ref"] = {"ticker": None, "missing": True, "sector": {}}      # as live: stand aside
    elif link.follows:
        h["ref"] = harness.load_ref(ticker, {ticker: (link.underlying, link.leverage)})
        if h["ref"].get("missing"):
            raise ValueError(f"missing reference for {ticker}")
        h["ref"]["sector"] = _sector_legs(link.underlying, get_provider(), INTRADAY_PERIOD)
    return h


def _sector_legs(ticker: str, provider, period: str) -> dict:
    """{benchmark: (5-minute bars, daily bars)} for the scored bots. A leg that can't be
    fetched is left out: the sector then reads 0 points and says "missing"."""
    legs = {}
    for name in sectors.BENCHMARKS.get(ticker.upper(), ()):
        try:
            legs[name] = (yf_intraday(name, "5m", period),
                          provider.fetch_cached(name, Timeframe.Y1))
        except Exception:
            continue
    return legs


def daily_for_day(daily: dict, day) -> dict:
    """The daily frames as the live radar would have fetched them ON ``day``.

    Each frame is fetched once, today. For a session two months back the 1-month frame then
    holds nothing before that day and the 6-month frame only four months, while the radar
    that morning held a full month and a full six. So every daily frame is cut again out of
    the longest one, up to the day before; ``asof_reports`` appends the day's partial bar.
    The weekly frame passes through. A no-op when nothing longer than a month is there.
    """
    source = next((k for k in (LONG, Timeframe.Y1, Timeframe.M6)
                   if daily.get(k) is not None and len(daily[k])), None)
    if source is None:
        return daily
    longest = daily[source]
    day = pd.Timestamp(day).normalize()
    dates = asof.naive_dates(longest.index)
    since = {Timeframe.M1: day - pd.DateOffset(months=1), Timeframe.M6: day - pd.DateOffset(months=6),
             Timeframe.YTD: pd.Timestamp(day.year, 1, 1), Timeframe.Y1: day - pd.DateOffset(years=1)}
    out = {k: f for k, f in daily.items() if k != LONG}
    for tf, start in since.items():
        if source != Timeframe.M6 or tf in (Timeframe.M1, Timeframe.M6):
            out[tf] = longest[(dates >= start) & (dates < day)]
    return out


def replayable_days(history: dict) -> list[pd.Timestamp]:
    """Days worth offering: everything except the earliest, which has no prior
    session inside the intraday window (degraded context and prev_close)."""
    return list(history["days"][1:])


# --------------------------------------------------------------------------- #
# Plan introspection — why a plan did or didn't fire.
# --------------------------------------------------------------------------- #
def swing_block(plan) -> str:
    """The binding reason a non-GO swing plan didn't fire, from its own fields."""
    if plan.go:
        return "GO"
    g = plan.guidance.lower()
    if plan.kind == "breakout_wait":
        return "armed breakout (not immediate) — waits for a close past the trigger"
    if plan.kind == "no_trade":
        if "2σ" in plan.guidance or "spent" in g:
            return "no_trade: leg spent / 2σ-extended (Bollinger blowoff)"
        if "reach" in g or "away" in g:
            return "no_trade: workable wall beyond the horizon's reach"
        return f"no_trade: {plan.guidance[:60]}"
    if "volume" in g:
        return "vol_ok: breakout needs volume confirmation (rvol ≤ 1.5×)"
    if "indicator says don't" in g or "bollinger" in g:
        return "veto: overextended / adverse indicator (Bollinger / ADX / MACD)"
    if "r:r" in g or "risk" in g:
        return f"rr < {plan.rr:.1f} below the 1.5 floor"
    if "minimum" in g:
        return "aim below the pace minimum move"
    if "earnings" in g:
        return "earnings inside the horizon"
    if "crash" in g:
        return "crash-rebound regime"
    if plan.setup == "No setup":
        return "no valid setup detected"
    return "blocked (see guidance)"


def contradiction(plan) -> str | None:
    """Flag a momentum setup vetoed by a mean-reversion / value gate."""
    if plan.setup not in _MOMENTUM_SETUPS:
        return None
    # Geometry-level veto (leg_spent) shows as no_trade + a 2σ guidance.
    if plan.kind == "no_trade" and ("2σ" in plan.guidance or "spent" in plan.guidance.lower()):
        return f"{plan.setup} vetoed by the 2σ Bollinger 'leg spent' rule"
    failed = [c.name for c in plan.checks
              if not c.ok and not c.na and any(k in c.name for k in _MEANREV_CHECKS)]
    if failed:
        return f"{plan.setup} loses points to mean-reversion gates: {', '.join(failed[:3])}"
    return None


def score_breakdown(plan) -> tuple[int, int, list[tuple[str, int]]]:
    """(earned, denom, [(failed_check, weight_lost), ...]) behind the headline score."""
    denom = sum(int(c.weight / 2) if c.na else c.weight for c in plan.checks if c.weight)
    earned = sum(c.weight for c in plan.checks if c.weight and c.ok and not c.na)
    lost = sorted(((c.name, c.weight) for c in plan.checks
                   if c.weight and not c.ok and not c.na), key=lambda x: -x[1])
    return earned, denom, lost


def armed_swing_bots(bar: "ReplayBar") -> tuple[str, ...]:
    """Which swing bots would take this bar, after the shared actionable/extended
    chokepoint. Empty when the plan is watch-only."""
    if not bar.actionable or bar.extended:
        return ()
    return tuple(name for name, fires in SWING_BOTS if fires(bar))


def judge_intraday(rest, entry, stop, target, rr_floor, target_first=False) -> tuple[str, float]:
    """Stop-first conservative judging over the remaining bars; EOD close otherwise.

    A five-minute bar that holds both the stop and the target does not say which traded
    first. The booked answer is the stop. ``target_first`` gives the optimistic bound, so a
    report can show how much of a result rests on that assumption."""
    for stamp, row in rest.iterrows():
        if "volume" in row and not 0 < row["volume"] < float("inf"):
            raise ValueError("no executable liquidity")
        opening = float(row.get("open", entry))
        if opening >= target:
            return "target", (target - entry) / (entry - stop)
        if isinstance(stamp, pd.Timestamp) and stamp.strftime("%H:%M") == last_bar_clock(stamp):
            px = min(opening, stop) if opening <= stop else opening
            return ("stop" if opening <= stop else "eod"), (px - entry) / (entry - stop)
        if float(row["low"]) <= stop and not (
                target_first and opening > stop and float(row["high"]) >= target):
            return "stop", (min(stop, opening) - entry) / (entry - stop)
        if float(row["high"]) >= target:
            return "target", (target - entry) / (entry - stop)
    if len(rest):
        r = (float(rest["close"].iloc[-1]) - entry) / (entry - stop)
        return "eod", r
    return "open", 0.0


# --------------------------------------------------------------------------- #
# Precompute — the whole day's decisions, once.
# --------------------------------------------------------------------------- #
def _eval_bar(i, t, row, reports, orange, prev_close, plan=None, when=None) -> ReplayBar | None:
    """Freeze one bar's complete decision. Everything it reads is as-of ``t``.

    Entry windows and cutoffs are read at ``when``, the moment of the decision: the bar's
    end, or the clock itself in live mode. A window that ends at 11:30 therefore refuses
    the bar printed 11:30, whose close is only known at 11:35, as the live worker does.
    ``plan`` lets live mode pass the exact plan its bots acted on (user pace +
    sentiment) instead of replay's FAST, sentiment-free one."""
    price = float(row["close"])
    when = when or asof.decision_at(t)
    if plan is None:
        dec = asof.decision_rep(reports)
        if dec is None:
            return None
        inv = round((build_verdict(reports).score + 1) / 2 * 100)
        plan = build_swing_plan(dec, UseCase.BUY, SwingPace.FAST, price_override=price,
                                all_reports=reports, context={"investor_pct": inv})
    if plan is None:
        return None

    d1 = reports.get(Timeframe.D1)
    idf = d1.df if d1 is not None else None
    card = build_day_card(reports, price)
    # The range itself is unknown until its third bar has ended.
    gap = orb.gap_and_go_signal(orange if when.strftime("%H:%M") >= "09:45" else None,
                                idf, price, when)
    trend = asof.higher_trend(reports)
    revs = tuple(reversal.reversal_signal(card, idf, price, trend, prev_close, when, cfg)
                 for cfg in reversal.REVERSAL_VARIANTS)
    earned, denom, lost = score_breakdown(plan)

    return ReplayBar(
        i=i, t=t, epoch=t.timestamp(),
        open=float(row["open"]), high=float(row["high"]),
        low=float(row["low"]), close=price, volume=float(row["volume"]),
        d1=d1, card=card,
        setup=plan.setup, kind=plan.kind, go=bool(plan.go), score=int(plan.score),
        rr=float(plan.rr), entry=float(plan.entry), stop=float(plan.stop),
        target=float(plan.target1), trigger=plan.trigger,
        actionable=bool(getattr(plan, "actionable", True)),
        extended=is_extended(plan),
        light=plan.light, horizon=plan.horizon,
        earned=earned, denom=denom, lost=tuple(lost),
        snapshot=snapshot.plan_snapshot(plan, reports),
        vetoes=tuple(getattr(plan, "vetoes", ())),
        bots=BotVerdicts(orb=gap, reversals=revs, swing_go=bool(plan.go),
                         swing_block=("" if plan.go else swing_block(plan)),
                         contradiction=contradiction(plan)),
    )


def live_bar(reports, price, now, orange: dict | None, prev_close, plan) -> ReplayBar | None:
    """One live 'bar' for the replay bot panel: the same gates the live bots run,
    evaluated on the current reports at ``price``."""
    d1 = reports.get(Timeframe.D1) if reports else None
    if d1 is None or d1.df is None or not len(d1.df) or not price:
        return None
    last = d1.df.iloc[-1]
    row = {"open": last["open"], "high": max(float(last["high"]), price),
           "low": min(float(last["low"]), price), "close": price,
           "volume": last["volume"]}
    rng = orb.OpeningRange(**orange) if orange else None
    now = pd.Timestamp(now)
    return _eval_bar(0, now, row, reports, rng, prev_close, plan=plan, when=now)


def _setup_reads(i5, daily_y1, day, prev_close, sess_full, bars: list,
                 market_i5=None, market_sign: int = 1, ref=None) -> list:
    """Every setups/ variant's read at each replay bar, built from the same as-of
    context the setups harness uses (session so far, the previous session, today's
    pre-market, daily bars before today, the market proxy), so a replayed setup trade
    matches the harness's. Live bots build the same context from the radar's frames
    in ``stockanalyzer.setup_bots``."""
    from .setups.base import in_opening_freeze, no
    from .setups.harness import history_before, market_day, ref_day, valid_prefix
    if not SETUPS or not bars:
        return bars
    variants = [(m, cfg) for m in SETUPS.values() for cfg in m.VARIANTS]
    allday = asof.day_bars(i5, day)
    pre = allday.between_time("04:00", asof.REG_START, inclusive="left")
    tdays = asof.trading_days(i5)
    prior = [d for d in tdays if d < day]
    prev = regular_bars(asof.day_bars(i5, prior[-1])) if prior else None
    dly = (daily_y1[asof.naive_dates(daily_y1.index) < day]
           if daily_y1 is not None else None)
    history = history_before(i5, tdays, tdays.index(day)) if day in tdays else None
    mkt = market_day(market_i5, day)
    linked = ref_day(ref, day)
    out = []
    for b in bars:
        prefix = sess_full[sess_full.index <= b.t]
        if not valid_prefix(prefix):
            out.append(b)
            continue
        ctx = SetupContext(prefix, prev, pre, prev_close, dly,
                           reference_required=bool(ref),
                           ref_session=linked[0].loc[:b.t] if linked else None,
                           ref_daily=linked[1] if linked else None,
                           ref_leverage=linked[2] if linked else None,
                           history=history,
                           market=None if mkt is None else mkt[mkt.index <= b.t],
                           market_sign=market_sign)
        reads = tuple(no(cfg, m.NAME, "opening range: this setup waits for 09:45")
                      if in_opening_freeze(m, ctx.decision_at) else m.signal(ctx, cfg)
                      for m, cfg in variants)
        out.append(replace(b, bots=replace(b.bots, setups=reads)))
    return out


def precompute_day(i5, i30, daily, day, prev_close, ticker: str = "",
                   progress=None, market_i5=None, market_sign: int = 1,
                   sector: dict | None = None, ref=None, observe=None) -> ReplaySession:
    """Walk 09:30 → 15:55 and freeze every bar's decision.

    ``progress`` is an optional ``callable(done, total)`` so a UI can show a bar;
    this is ~120 ms per bar (five ``analyze_timeframe`` calls), so a session takes
    roughly ten seconds. ``observe`` is an optional ``callable(bar, reports, orange)``
    given each bar with the as-of inputs it was decided on (``algolab/shadows.py``). It
    can read them; what it returns is ignored.
    """
    day = pd.Timestamp(day).normalize()
    daily = daily_for_day(daily, day)
    sess_full = regular_bars(asof.day_bars(i5, day))
    if sess_full.empty:
        return ReplaySession(ticker, day, prev_close, None, (), sess_full)

    window = sess_full.between_time(REPLAY_START, REPLAY_END)
    orange = None

    bars: list[ReplayBar] = []
    total = len(window)
    for n, (t, row) in enumerate(window.iterrows()):
        reports = asof.asof_reports(i5, i30, daily, day, t)
        if orange is None:
            orange = orb.opening_range(asof.asof_intraday(i5, t, days=2), prev_close,
                                       asof.decision_at(t))
        bar = _eval_bar(len(bars), t, row, reports, orange, prev_close)
        if bar is not None:
            bars.append(bar)
            if observe is not None:
                observe(bar, reports, orange)
        if progress is not None:
            progress(n + 1, total)

    bars = _setup_reads(i5, daily.get(Timeframe.Y1), day, prev_close, sess_full, bars,
                        market_i5=market_i5, market_sign=market_sign, ref=ref)
    bars = [replace(b, scored=scored_bots.replay_verdicts(b, ticker, i5, i30, daily, sector, ref))
            for b in bars]
    fired = tuple(b.i for b in bars if b.bots.any_fired)
    return ReplaySession(ticker=ticker, day=day, prev_close=prev_close,
                         orange=orange, bars=tuple(bars), session_full=sess_full,
                         fired_bars=fired)


# --------------------------------------------------------------------------- #
# The replay book (an isolated sandbox — never the real database).
# --------------------------------------------------------------------------- #
def replay_db_path(root: Path, ticker: str, day, attempt: int = 1) -> Path:
    """Where one practice attempt is recorded: one sandbox SQLite file per
    ticker-day-attempt under ``<root>/.replay`` (git-ignored), kept as a practice
    log. Open it with ``book(path)``; nothing here ever reaches ``DATABASE_URL``.
    """
    d = pd.Timestamp(day).strftime("%Y%m%d")
    folder = Path(root) / ".replay"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{ticker.upper()}-{d}-{attempt}.db"


def next_attempt(root: Path, ticker: str, day) -> int:
    """The first attempt number with no book on disk yet.

    Attempt counters live in session state, which resets when the server does —
    so numbering from 1 each time would silently hand a "fresh" run the trades of
    a previous one. Ask the filesystem instead; old attempts stay put as a
    practice log.
    """
    d = pd.Timestamp(day).strftime("%Y%m%d")
    folder = Path(root) / ".replay"
    used = set()
    for p in folder.glob(f"{ticker.upper()}-{d}-*.db"):
        try:
            used.add(int(p.stem.rsplit("-", 1)[1]))
        except (IndexError, ValueError):
            continue
    n = 1
    while n in used:
        n += 1
    return n


def book(db: Path):
    """``with replay.book(db) as user_id:`` — bind ``virtualbook`` to the practice
    book at ``db`` (see ``db/sandbox.py``) and get its owner id."""
    return sandbox_book(db)


def load_book(db: Path) -> list[dict]:
    """Every row in the practice book at ``db`` (newest first)."""
    with book(db) as owner:
        return virtualbook.load(user_id=owner)


def _open(trader: str, ticker: str, bar: ReplayBar, db: Path, *, entry: float,
          stop: float, target: float, snap: dict, kind: str = "immediate",
          trigger=None, horizon_days: int = 1, managed: bool = False,
          entry_rvol=None, stake: float | None = None) -> dict | None:
    """Open one position in the replay book, at the *bar's* clock. Returns the row
    (or None when this trader already holds the ticker)."""
    with book(db) as owner:
        if virtualbook.has_open(ticker, trader, user_id=owner, now=bar.epoch):
            return None
        kw = dict(ticker=ticker, trader=trader, entry=entry, stop=stop, target=target,
                  kind=kind, trigger=trigger, horizon_days=horizon_days,
                  managed=managed, entry_rvol=entry_rvol, init_stop=stop,
                  snapshot=snap, now=bar.epoch, user_id=owner)
        if stake is not None:
            kw["stake"] = stake
        return virtualbook.open_position(**kw)


def _twin(bar: ReplayBar, base: str):
    """The scored twin of ``base`` that takes a size on this bar, or None."""
    return next((v for v in bar.scored if v.bot.base == base and v.stake), None)


def apply_bar(sess: ReplaySession, i: int, bots: dict, db: Path) -> list[dict]:
    """Use only prior signals at the open. Process gaps, then the candle, then manage."""
    fill = sess.bars[i]
    if not 0 < fill.volume < float("inf"):
        raise ValueError("no executable liquidity")
    tk, ts = sess.ticker, fill.epoch
    events = []
    with book(db) as owner:
        # Gaps through a working stop trade at the opening print.
        for changed in virtualbook.mark(tk, fill.open, now=ts, user_id=owner):
            events.append({"bar": i, "t": fill.clock, "kind": "mark", "row": changed})
    if fill.clock == last_bar_clock(fill.t):
        return events
    if i and fill.epoch - sess.bars[i-1].epoch == 300:
        events.extend(_place_previous(sess, i, bots, db))
    with book(db) as owner:
        for px in (fill.low, fill.high, fill.close):
            for changed in virtualbook.mark(tk, px, now=ts, user_id=owner, crossed=True):
                events.append({"bar": i, "t": fill.clock, "kind": "mark", "row": changed})
        reports = {Timeframe.D1: fill.d1} if fill.d1 is not None else None
        changed = virtualbook.manage(tk, fill.close, reports,
                                     fill.d1.trend_change if fill.d1 is not None else None,
                                     now=ts + 300, user_id=owner)
        for row in changed:
            events.append({"bar": i, "t": fill.clock, "kind": "manage", "row": row})
    return events


def _place_previous(sess, i, bots, db):
    fill, tk = sess.bars[i], sess.ticker
    bar = replace(sess.bars[i-1], epoch=fill.epoch, t=fill.t)
    events = []
    if bots.get("orb") and bar.bots.orb.fired:
        g = bar.bots.orb
        snap = snapshot.gap_snapshot(sess.orange.as_dict(), g.rvol,
                                     g.entry, g.stop, g.target)
        for trader, managed in GAP_BOTS:
            row = _open(trader, tk, bar, db, entry=fill.open, stop=g.stop,
                        target=g.target, snap=snap, managed=managed,
                        entry_rvol=g.rvol)
            if row:
                events.append({"bar": i, "t": bar.clock, "kind": "open", "row": row})
                twin = _twin(bar, trader)
                row = twin and _open(twin.bot.name, tk, bar, db, entry=fill.open, stop=g.stop,
                                     target=g.target, snap=twin.snapshot(snap), managed=managed,
                                     entry_rvol=g.rvol, stake=twin.stake)
                if row:
                    events.append({"bar": i, "t": bar.clock, "kind": "open", "row": row})

    if bots.get("rev"):
        for dec in bar.bots.fired_reversals:
            row = _open(dec.variant, tk, bar, db, entry=fill.open, stop=dec.stop,
                        target=dec.target, snap=snapshot.reversal_snapshot(dec))
            if row:
                events.append({"bar": i, "t": bar.clock, "kind": "open", "row": row})

    # The swing family shares one chokepoint with the live radar: a non-actionable
    # or extended plan is watch-only and never becomes a position, whatever the
    # individual bot rules say.
    if bots.get("swing") and bar.actionable and not bar.extended:
        for trader, fires in SWING_BOTS:
            if not fires(bar):
                continue
            row = _open(trader, tk, bar, db, entry=fill.open, stop=bar.stop,
                        target=bar.target, snap=bar.snapshot, kind=bar.kind,
                        trigger=bar.trigger, horizon_days=3)
            if row:
                events.append({"bar": i, "t": bar.clock, "kind": "open", "row": row})

    return events


def apply_setups(sess: ReplaySession, i: int, bots: dict, db: Path) -> list[dict]:
    """Process signals after the completed bar. No retroactive midpoint fills: the entry is
    the price a bot that looks all through this bar would have accepted (``fill_in_bar``)."""
    from . import setup_bots
    from .setups.base import after_fill, fill_in_bar
    bar, events = sess.bars[i], []
    if not bots.get("setups") or not i or bar.epoch - sess.bars[i-1].epoch != 300:
        return events
    prior = sess.bars[i-1]
    for signal in prior.bots.fired_setups:
        frame = pd.DataFrame({k: [getattr(bar, k)] for k in ("open", "high", "low", "close")},
                             index=[bar.t])
        dec = fill_in_bar(signal, frame.iloc[0], bar.t)
        if dec is None:
            continue
        lived = after_fill(dec, frame, 0).iloc[0]
        snap = {"setup": dec.setup, "reason": dec.reason, "fill_bar": bar.t.isoformat(),
                "signal_bar": prior.t.isoformat(), "planned_entry": signal.entry}
        kw = dict(entry=dec.entry, stop=dec.stop, target=dec.target,
                  managed=setup_bots.is_managed(dec))
        row = _open(dec.variant, sess.ticker, bar, db, snap=snap, **kw)
        if not row:
            continue
        twin = _twin(prior, dec.variant)
        rows = [row, twin and _open(twin.bot.name, sess.ticker, bar, db, stake=twin.stake,
                                    snap=twin.snapshot(snap), **kw)]
        for row in filter(None, rows):
            events.append({"bar": i, "t": bar.clock, "kind": "open", "row": row})
            if lived.low <= dec.stop or lived.high >= dec.target:
                stopped = lived.low <= dec.stop
                with book(db) as owner:
                    closed = virtualbook.close_position(row["id"], dec.stop if stopped else dec.target,
                                                        "stop_hit" if stopped else "target_hit",
                                                        now=bar.epoch, user_id=owner)
                if closed:
                    events.append({"bar": i, "t": bar.clock, "kind": "mark", "row": closed})
            elif kw["managed"] and bar.d1 is not None:
                with book(db) as owner:
                    virtualbook.manage(sess.ticker, bar.close, {Timeframe.D1: bar.d1},
                                       now=bar.epoch + 300, user_id=owner, only_id=row["id"])
    return events


def force_flat(sess: ReplaySession, db: Path, reason: str = "eod") -> list[dict]:
    """Close everything still open at the last replay bar — a day trade doesn't
    hold overnight, and an open row has no R to score."""
    if not sess.bars:
        return []
    last = sess.bars[-1]
    if not 0 < last.volume < float("inf"):
        raise ValueError("no executable closing print")
    closed = []
    with book(db) as owner:
        for row in virtualbook.load(user_id=owner):
            if row.get("status") in ("open", "pending"):
                out = virtualbook.close_position(row["id"], last.close, reason=reason,
                                                 now=last.epoch + 300, user_id=owner)
                if out:
                    closed.append(out)
    return closed


# --------------------------------------------------------------------------- #
# Scoring the session.
# --------------------------------------------------------------------------- #
def trade_r(row: dict) -> float | None:
    """Realized R after all booked costs, measured against the ORIGINAL stop.

    Using ``init_stop`` rather than ``stop`` is what keeps a trailed exit honest:
    a stop moved to breakeven would otherwise report an infinite R. A row without a
    size (no dollars to charge) gives the R of its price move.
    """
    entry, init = row.get("entry"), row.get("init_stop") or row.get("stop")
    exit_px = row.get("exit_price")
    if not entry or not init or exit_px is None or entry <= init:
        return None
    if row.get("shares"):
        from . import costs
        return costs.booked_pnl(row).net_r
    return round((float(exit_px) - float(entry)) / (float(entry) - float(init)), 2)


def best_case_r(sess: ReplaySession, row: dict) -> float | None:
    """Net R if the target had traded before the stop inside the bar that stopped ``row``;
    None when that bar leaves no doubt. An optimistic bound, never a booked result."""
    if row.get("close_reason") != "stop_hit" or not row.get("exit_price"):
        return None
    bar = next((b for b in sess.bars if b.epoch == row.get("closed_ts")), None)
    if bar is None or bar.high < row["target"] or bar.open <= row["stop"]:
        return None
    return trade_r({**row, "exit_price": row["target"]})


def excursions(sess: ReplaySession, row: dict, upto: int) -> tuple[float, float]:
    """(MFE%, MAE%) for one position, from the session bars it has been held.

    The book only maintains ``mfe_pct``/``mae_pct`` for managed rows, so a manual
    trade would otherwise read 0/0. Computed here instead — read-only, no schema
    change.
    """
    entry = float(row.get("entry") or 0)
    start = row.get("activated_ts") or row.get("opened_ts")
    if not entry or start is None:
        return 0.0, 0.0
    held = [b for b in sess.bars[:upto + 1] if b.epoch >= float(start)
            and (row.get("closed_ts") is None or b.epoch < row["closed_ts"])]
    if not held:
        return 0.0, 0.0
    return (round(max(b.high for b in held) / entry - 1, 4) * 100,
            round(min(b.low for b in held) / entry - 1, 4) * 100)


def scorecard(sess: ReplaySession, db: Path) -> dict:
    """End-of-session summary: per-trader P&L plus the deduped idea-level view.

    Both views are reported on purpose. Per-trader answers "which bot made money";
    the idea-level view answers "was the *algorithm* right" — four reversal
    variants taking one plan is one idea, not four (see CLAUDE.md).
    """
    with book(db) as owner:
        rows = [r for r in virtualbook.load(user_id=owner)
                if (r.get("ticker") or "").upper() == sess.ticker.upper()]
        return {
            "book": rows,
            "stats": virtualbook.stats(rows),
            "ideas": virtualbook.algorithm_correctness(user_id=owner),
        }


def missed_signals(sess: ReplaySession, db: Path) -> list[dict]:
    """Bot signals that fired and you didn't take — judged over the revealed day.

    This is the honest-evaluation half of the exercise: not "did I make money"
    but "what did standing aside cost me".
    """
    taken = {float(r["entry"]) for r in load_book(db)
             if r.get("trader") == "me" and r.get("entry")}
    out: list[dict] = []
    for i in sess.fired_bars:
        bar = sess.bars[i]
        cands = []
        if bar.bots.orb.fired:
            g = bar.bots.orb
            cands.append(("🚀 Gap-and-Go", g.entry, g.stop, g.target, g.rr))
        for dec in bar.bots.fired_reversals:
            cands.append((f"🔄 {dec.variant}", dec.entry, dec.stop, dec.target, dec.rr))
        for trader, fires in SWING_BOTS:
            if bar.actionable and not bar.extended and fires(bar):
                cands.append((f"📈 {trader}", bar.entry, bar.stop, bar.target, bar.rr))
        for name, entry, stop, target, rr in cands:
            if entry is None or any(abs(entry - e) < 0.01 for e in taken):
                continue
            rest = sess.session_full[sess.session_full.index > bar.t]
            from . import costs
            if rest.empty or rest.index[0] != bar.t + pd.Timedelta(minutes=5):
                continue
            entry = float(rest.open.iloc[0])
            if not costs.entry_check(entry, stop, target).ok:
                continue
            status, gross = judge_intraday(rest, entry, stop, target, rr or 2.0)
            r = costs.net_r(entry, stop, gross)
            out.append({"bar": i, "t": bar.clock, "name": name, "entry": entry,
                        "stop": stop, "target": target, "status": status, "r": r})
    return out


def blocked_digest(sess: ReplaySession) -> tuple[str, int, int]:
    """The day's modal blocking gate: (reason, bars, total). What kept you out."""
    from collections import Counter

    blocks = [b.bots.swing_block for b in sess.bars if b.bots.swing_block]
    if not blocks:
        return "", 0, len(sess.bars)
    reason, n = Counter(blocks).most_common(1)[0]
    return reason, n, len(sess.bars)
