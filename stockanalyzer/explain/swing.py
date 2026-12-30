"""Swing trade plan (rule-based, no AI) — honest-target edition.

Calibrated against three real failure cases (INTC / MSFT / NOK):

- **Honest targets.** A target is the next mapped resistance (sold just under the
  wall), capped by the volatility budget `dailyATR × √horizon_days` — never a
  fixed % floor inflated through ceilings.
- **Plan kinds.** `immediate` (room to the wall), `breakout_wait` (no room — wait
  for a close above the wall, target the next one), `no_trade` (chop / nothing
  worth doing). Each carries a one-line `guidance` sentence.
- **Vol-aware stops.** A swing stop must survive overnight noise: at least
  `stop_atr_mult × dailyATR` (daily bars), not the intraday chart's ATR.
- **Setup tiers.** With-trend setups carry full weight; counter-trend setups
  (trend-change-early, oversold bounce) are first-wall scalps at half weight and
  can't reach GO on the standard pace against a sub-neutral investor read.
- **Calibrated 0–100 score** with a visible checklist: multi-frame MA/MACD (5D /
  6M / 1Y — the 6M frame has real daily-bar history; rows that can't be computed
  show "n/a" at half denominator weight instead of silently vanishing), engine
  bias agreement, RSI sanity, post-gap chase, overextension, strategy conflict,
  plus info rows (earnings proximity, Street target, fast-mover).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..analysis.engine import TimeframeReport
from ..analysis.indicators import relative_volume
from ..analysis.signals import Direction
from ..data.schema import Timeframe
from ..strategy import SWING_PACE, PaceTuning, SwingPace
from .emerging import EMERGING_MAX_BARS, EmergingScore, score_emerging
from .usecase import UseCase

# GO threshold. Classic books say 2:1 assuming ~45% win rate; this engine's
# judged plans win ~60-68% (120-point backtest), where 1.5:1 already carries
# +0.5R expectancy. The sweep (rr 1.4-1.8 all positive) brackets this choice.
_MIN_RR = 1.5
_MIN_BREAKOUT_RVOL = 1.5    # a breakout is invalid unless volume > 1.5× average
_PULLBACK_MAX_RVOL = 1.0    # a pullback is healthy only when selling is drying up
_BREAKOUT_ROOM_FACTOR = 0.75   # breakout leg may be slightly under min_move (trigger-confirmed)
_TRIGGER_NEAR_PCT = 0.015      # armed breakout orders only when price is coiled at the wall
_CHASE_PCT = 5.0               # a ≥5% daily move in the last 3 daily bars = chase risk
_EXTENSION_PCT = 10.0          # price >10% from the 6M sma20 = rubber band stretched

# Famous-indicator guards (Murphy canon). They only fire when the column exists,
# so controlled fixtures without these columns are unaffected — the muscle lands
# on real data where add_indicators() supplies them.
_ADX_TREND = 25.0              # ADX ≥ 25 = a real trend; an adverse strong trend vetoes a GO
_BB_BLOWOFF_PCT = 0.5          # daily close this % beyond the upper band = 2σ blowoff

# Signal names that confirm a bullish swing entry.
_BULL_CONFIRM = {"hammer", "bullish_engulfing", "double_bottom",
                 "rsi_bullish_divergence", "inverse_head_and_shoulders",
                 "macd_bull_cross", "premarket_gap_up", "stoch_bull"}
_BEAR_CONFIRM = {"shooting_star", "bearish_engulfing", "double_top",
                 "rsi_bearish_divergence", "head_and_shoulders",
                 "macd_bear_cross", "premarket_gap_down", "stoch_bear"}
_FAST = {"premarket_gap_up", "premarket_gap_down", "volume_spike",
         "afterhours_move_up", "afterhours_move_down"}

# Setup tiers: with-trend setups are full weight; counter-trend ones are
# bottom-fishing — legitimate only as first-wall scalps with extra caution.
_COUNTERTREND_SETUPS = {"Trend-change reversal (early)", "Oversold reversal at support",
                        "Trend-change reversal (down)", "Overbought reversal at resistance"}


@dataclass(frozen=True)
class SwingCheck:
    """One row in the swing-score breakdown (plain-English guide).

    `na=True` means the input couldn't be computed (not enough history): the row
    contributes half its weight to the denominator and zero earned — visible
    honesty instead of silent score inflation. `weight=0` rows are informational.
    """
    name: str
    ok: bool
    detail: str
    weight: int
    na: bool = False


@dataclass
class SwingPlan:
    setup: str
    bias: Direction
    entry: float
    entry_note: str
    stop: float
    stop_pct: float                 # signed distance to stop (%)
    target1: float
    target1_pct: float              # signed distance to target (%)
    target2: float | None
    rr: float                       # reward:risk for target1
    risk_pct: float                 # |stop distance| %
    go: bool
    light: str                      # "go" / "forming" / "no"
    confidence: str
    reasons: list[str] = field(default_factory=list)
    horizon: str = "days to ~2 weeks"
    fast_mover: bool = False
    score: int = 0                  # 0..100 — calibrated quality score
    score_label: str = ""           # Strong / Good / Weak — wait / Avoid
    checks: list[SwingCheck] = field(default_factory=list)
    kind: str = "immediate"         # immediate / breakout_wait / no_trade
    guidance: str = ""              # the one-line expert sentence
    trigger: float | None = None    # breakout_wait: the wall a close must clear
    daily_atr_pct: float = 0.0      # daily volatility used for risk sizing
    atr_source: str = ""
    actionable: bool = True         # False → show watch framing, not broker orders
    emerging: EmergingScore | None = None  # low-history demand read (IPOs etc.); when
    #                                        set, score/score_label come from it
    vetoes: tuple[str, ...] = ()    # every GO gate this plan failed, by name; () = GO.
    #                                 For reports and shadow research. No bot reads it.


# A GO needs every gate. The hard ones say the trade is unsafe, whatever its score. The soft
# ones say it is not good enough yet. ``algolab/shadows.py`` measures the plans that only a
# soft one stopped; nothing trades them.
HARD_VETOES = frozenset({
    "not immediate", "no setup", "strong downtrend", "earnings", "crash rebound",
    "outside the 2-sigma band", "ADX against", "MACD against", "extended"})
SOFT_VETOES = frozenset({"countertrend tier", "R:R", "aim", "volume"})


def is_extended(plan) -> bool:
    """The plan's own 'too stretched / not real demand' verdict (emerging path).

    Lives beside the plan rather than in the UI because it is the chokepoint every
    auto-trader gates on — the live radar and the replay simulator must agree on
    what "extended" means or their books stop being comparable.
    """
    es = getattr(plan, "emerging", None)
    return bool(es and (es.extended or "distribution_risk" in es.flags))


def _last(df, col: str, default: float | None = None) -> float | None:
    if col not in df:
        return default
    s = df[col].dropna()
    return float(s.iloc[-1]) if not s.empty else default


def _rising(df, col: str, lookback: int = 10) -> bool:
    s = df[col].dropna()
    return len(s) > lookback and s.iloc[-1] > s.iloc[-lookback]


# --------------------------------------------------------------------------- #
# Daily volatility — the risk yardstick for every horizon.
# --------------------------------------------------------------------------- #
_DAILY_FRAMES = (Timeframe.M6, Timeframe.M1, Timeframe.YTD, Timeframe.Y1)


def _daily_frame(all_reports, df):
    """The frame whose daily bars drive the trend/overextension guards."""
    if all_reports:
        for tf in _DAILY_FRAMES:
            rep = all_reports.get(tf)
            if rep is not None:
                return rep.df
    return df


def _indicator_guards(all_reports, df, short: bool) -> tuple[bool, bool, list[str]]:
    """(overextended, adverse_trend, notes) from Bollinger + ADX/DMI.

    The two famous indicators that would have vetoed the worst radar trades:
    a close outside the 2σ Bollinger band = a blowoff you shouldn't chase
    (SPCX/INTC), and a strong ADX trend running *against* the entry = a falling
    knife you shouldn't catch (NOK). Both no-op when the column is absent."""
    fdf = _daily_frame(all_reports, df)
    close = _last(fdf, "close")
    notes: list[str] = []

    overext = False
    band = _last(fdf, "bb_upper" if not short else "bb_lower")
    if close is not None and band is not None:
        if not short and close > band * (1 + _BB_BLOWOFF_PCT / 100):
            overext = True
            notes.append(f"close ${close:.2f} is outside the upper Bollinger band "
                         f"${band:.2f} — 2σ blowoff, don't chase")
        elif short and close < band * (1 - _BB_BLOWOFF_PCT / 100):
            overext = True
            notes.append(f"close ${close:.2f} is below the lower Bollinger band "
                         f"${band:.2f} — overextended down")

    adverse = False
    adx_v = _last(fdf, "adx")
    plus_di = _last(fdf, "plus_di")
    minus_di = _last(fdf, "minus_di")
    if adx_v is not None and plus_di is not None and minus_di is not None and adx_v >= _ADX_TREND:
        if not short and minus_di > plus_di:
            adverse = True
            notes.append(f"ADX {adx_v:.0f} with −DI>{'+'}DI — a strong downtrend; "
                         "going long is catching a falling knife")
        elif short and plus_di > minus_di:
            adverse = True
            notes.append(f"ADX {adx_v:.0f} with +DI>−DI — a strong uptrend against the short")
    return overext, adverse, notes


def _macd_against(all_reports, df, short: bool) -> tuple[bool, str | None]:
    """(daily momentum is actively against the entry, note).

    The cleanest winner/loser separator in the trade book was daily MACD: losers
    were entered with the daily MACD below its signal (negative histogram). But a
    *raw* below-signal veto also kills the textbook with-trend pullback — any
    healthy multi-day dip rolls the MACD line under its signal even while price
    holds the trend. So the veto fires only when the histogram is BOTH on the
    wrong side AND still deteriorating (last bar worse than the one before): a
    falling knife is blocked, a dip that's already stabilizing is let through —
    which is exactly when you buy the dip.

    Daily-only: it reads a true daily frame (6M/1M/YTD/1Y). With no daily frame
    (controlled fixtures, intraday-only) it no-ops — so it never mislabels an
    intraday MACD as 'daily', and never suppresses a thin-history name.
    """
    rep_df = None
    if all_reports:
        for tf in _DAILY_FRAMES:
            rep = all_reports.get(tf)
            if rep is not None:
                rep_df = rep.df
                break
    if rep_df is None or "macd_hist" not in rep_df:
        return False, None
    hist = rep_df["macd_hist"].dropna()
    if len(hist) < 2:
        return False, None
    last, prev = float(hist.iloc[-1]), float(hist.iloc[-2])
    against = (last < 0 and last < prev) if not short else (last > 0 and last > prev)
    if not against:
        return False, None
    state = ("negative and still falling" if not short
             else "positive and still rising")
    return True, (f"daily MACD histogram {last:+.3f} is {state} — momentum is "
                  "still moving against the entry")


def _daily_atr(all_reports, df, price: float) -> tuple[float, float, str]:
    """(live ATR fraction, damped ATR fraction, source label).

    Live = latest ATR(14) — sizes the STOP, where too-wide is the safe error.
    Damped = min(live, median ATR/close over the last ~60 daily bars) — sizes
    the TARGET budget: after a panic spike the live ATR runs 2-3× its norm
    (NOK: 8.5%/day vs 3.3% median), inflating aims to moves the tape has never
    actually delivered. Median-damping keeps the aim honest while the stop
    stays wide enough to survive the elevated noise.

    Prefers the 6M frame (126 daily bars — stable ATR(14)); falls back through
    other daily frames, then the decision chart itself (intraday — flagged).
    """
    def _damped(rep_df, live: float) -> float:
        try:
            series = (rep_df["atr"] / rep_df["close"]).dropna().tail(60)
            if len(series) >= 20:
                return min(live, float(series.median()))
        except Exception:
            pass
        return live

    if all_reports:
        for tf in _DAILY_FRAMES:
            rep = all_reports.get(tf)
            if rep is None:
                continue
            atr = _last(rep.df, "atr")
            ref = rep.meta.get("last_close") or price
            if atr and ref:
                live = atr / ref
                return live, _damped(rep.df, live), f"{tf.value} daily bars"
    atr = _last(df, "atr")
    if atr and price:
        live = atr / price
        return live, _damped(df, live), "decision chart (intraday — may understate)"
    return 0.02, 0.02, "default 2%"


# --------------------------------------------------------------------------- #
# Level map — geometry must see ALL the structure, not just the decision frame.
# --------------------------------------------------------------------------- #
_LEVEL_FRAMES = (Timeframe.M1, Timeframe.M6, Timeframe.Y1, Timeframe.Y5)
_LEVEL_CLUSTER_PCT = 0.006     # walls within 0.6% of each other merge into one


def _merged_levels(report, all_reports, price: float,
                   noise_abs: float = 0.0) -> tuple[list[float], list[float]]:
    """(walls ascending, supports descending) merged across timeframes.

    The decision chart (e.g. 5D) only maps a few days of structure — after a
    run-up every wall it knows is below price, the geometry declares "blue sky"
    and targets sail straight through ceilings the 6M/1Y charts know about
    (the INTC $133-above-the-all-time-high failure). Frame highs/lows count as
    levels too: the all-time high IS resistance. Clusters keep the value
    nearest to price, so targets stay conservative.

    `noise_abs` (≈ one daily ATR): a frame extreme INSIDE that band is just
    where the trend currently trades, not resistance — counting it demoted
    every healthy uptrend pullback to breakout_wait (the recent bar high is
    always ~1% overhead). Mapped pivot levels stay regardless of distance.
    """
    walls = {lv.price for lv in report.levels if lv.price > price}
    supports = {lv.price for lv in report.levels if lv.price < price}
    if all_reports:
        for tf in _LEVEL_FRAMES:
            rep = all_reports.get(tf)
            if rep is None or rep is report:
                continue
            for lv in rep.levels:
                (walls if lv.price > price else supports).add(lv.price)
            try:
                hi = float(rep.df["high"].max())
                lo = float(rep.df["low"].min())
                if hi > price + noise_abs:
                    walls.add(hi)
                if lo < price - noise_abs:
                    supports.add(lo)
            except Exception:
                pass

    def _cluster(vals: set, nearest_first_sorted: list) -> list[float]:
        out: list[float] = []
        for v in nearest_first_sorted:
            if out and abs(v / out[-1] - 1) < _LEVEL_CLUSTER_PCT:
                continue
            out.append(v)
        return out

    return (_cluster(walls, sorted(walls)),
            _cluster(supports, sorted(supports, reverse=True)))


# --------------------------------------------------------------------------- #
# Honest target geometry (long side; mirrored for shorts).
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Geometry:
    kind: str                  # immediate / breakout_wait / no_trade
    entry: float
    stop: float
    target: float
    trigger: float | None      # breakout_wait: wall to close beyond
    note: str                  # extra guidance fragment


def _long_geometry(price, walls, supports, atr_abs, budget_atr_abs,
                   tuning: PaceTuning, countertrend: bool,
                   leg_spent: bool = False) -> _Geometry:
    # Target budget runs on the DAMPED ATR (panic spikes can't inflate the aim);
    # stops run on the live ATR (must survive today's actual noise).
    budget = budget_atr_abs / price * math.sqrt(tuning.budget_days)  # fraction
    cap = min(tuning.target_cap, budget)
    s1 = supports[0] if supports else None

    def _stop_for(entry: float, wall_below: float | None) -> float:
        # Pure volatility stop: sized to survive a day of noise. Nearby structure
        # is informational; a tighter "structural" stop inside the noise band is
        # exactly the NOK failure mode.
        del wall_below
        return max(0.01, entry - tuning.stop_atr_mult * atr_abs)

    if not walls:                                        # blue sky — volatility budget
        entry = price
        return _Geometry("immediate", entry, _stop_for(entry, s1),
                         entry * (1 + cap), None,
                         "no mapped ceiling above — target set from the volatility budget")

    r1 = walls[0]
    room1 = r1 / price - 1
    if room1 >= tuning.min_move:                         # honest room to the first wall
        entry = price
        target = min(r1 * 0.995, entry * (1 + cap))
        return _Geometry("immediate", entry, _stop_for(entry, s1), target, None,
                         f"sell just under the ${r1:.2f} wall")

    if countertrend:                                     # bounce scalps don't get promoted
        return _Geometry("no_trade", price, _stop_for(price, s1),
                         max(r1 * 0.995, price), None,
                         f"bounce room to ${r1:.2f} is only {room1*100:+.1f}% — too small")

    # Leg-spent gate: price is already 2σ-extended (outside the upper Bollinger
    # band) and coiled under a wall — the move that got here is mostly done.
    # Chasing the break now buys the top, where (today's data) the breakout
    # either pays scraps or fails outright. Don't arm it.
    if leg_spent:
        return _Geometry("no_trade", price, _stop_for(price, s1),
                         max(r1 * 0.995, price), None,
                         "the leg is already spent (price is 2σ-extended) — don't chase "
                         "a breakout into a tired move; wait for a pullback")

    # No room — scan the ladder for the first viable breakout leg. We buy the
    # *throwback*: let price reclaim the wall, then fill on the retest of that
    # level (entry at the wall) rather than chasing the spike above it.
    for i in range(min(len(walls), 3)):
        trigger_wall = walls[i]
        entry = trigger_wall                             # retest of the breakout level
        if entry / price - 1 > cap:
            # Rung reachability: walls ascend, so once a trigger sits beyond
            # what the volatility budget covers within the horizon, every later
            # rung is worse. "Wait for a close above" framed +20% overhead is
            # not a swing plan (the NOK $17.45 read at $14.58) — the honest
            # answer is no_trade with the near walls as watch levels.
            return _Geometry(
                "no_trade", price, _stop_for(price, s1),
                max(walls[0] * 0.995, price), None,
                f"the workable ceiling ${trigger_wall:.2f} is "
                f"{(trigger_wall / price - 1) * 100:+.0f}% away — beyond this "
                f"horizon's ~{cap * 100:.0f}% reach")
        nxt = walls[i + 1] if i + 1 < len(walls) else None
        if nxt is not None:
            # Ladder sanity: if the next wall sits beyond the vol budget, a
            # budget-capped target would float mid-air in the gap — a zone the
            # level mapper has no structure for but recent buyers fill with
            # supply (the NOK 15.19→17.04 trap). Skip the rung.
            if nxt * 0.995 / entry - 1 > cap:
                continue
            target = nxt * 0.995
        else:
            target = entry * (1 + cap)
        room = target / entry - 1
        if room >= _BREAKOUT_ROOM_FACTOR * tuning.min_move:
            stop = min(trigger_wall * 0.998, entry - tuning.stop_atr_mult * atr_abs)
            return _Geometry("breakout_wait", entry, max(0.01, stop), target,
                             trigger_wall,
                             f"let it close above ${trigger_wall:.2f}, then buy the "
                             "retest of that level — don't chase the spike")
    return _Geometry("no_trade", price, _stop_for(price, s1),
                     max(r1 * 0.995, price), None,
                     "no breakout leg fits the volatility budget — chop zone")


def _short_geometry(price, walls, supports, atr_abs, budget_atr_abs,
                    tuning: PaceTuning, countertrend: bool,
                    leg_spent: bool = False) -> _Geometry:
    budget = budget_atr_abs / price * math.sqrt(tuning.budget_days)
    cap = min(tuning.target_cap, budget)
    r1 = walls[0] if walls else None                     # resistance above (stop side)

    def _stop_for(entry: float, wall_above: float | None) -> float:
        del wall_above
        return entry + tuning.stop_atr_mult * atr_abs    # pure volatility stop

    if not supports:
        entry = price
        return _Geometry("immediate", entry, _stop_for(entry, r1),
                         entry * (1 - cap), None,
                         "no mapped floor below — target set from the volatility budget")

    s1 = supports[0]
    room1 = 1 - s1 / price
    if room1 >= tuning.min_move:
        entry = price
        target = max(s1 * 1.005, entry * (1 - cap))
        return _Geometry("immediate", entry, _stop_for(entry, r1), target, None,
                         f"cover just above the ${s1:.2f} floor")

    if countertrend:
        return _Geometry("no_trade", price, _stop_for(price, r1),
                         min(s1 * 1.005, price), None,
                         f"drop room to ${s1:.2f} is only {room1*100:.1f}% — too small")

    # Leg-spent gate (mirror): price already 2σ-extended below the lower band —
    # the down-move is tired; don't chase a fresh breakdown into it.
    if leg_spent:
        return _Geometry("no_trade", price, _stop_for(price, r1),
                         min(s1 * 1.005, price), None,
                         "the down-leg is already spent (price is 2σ-extended) — don't "
                         "chase a breakdown into a tired move; wait for a bounce")

    for i in range(min(len(supports), 3)):
        trigger_wall = supports[i]
        entry = trigger_wall                             # retest of the breakdown level
        if 1 - entry / price > cap:
            # Mirror of the long-side rung-reachability guard.
            return _Geometry(
                "no_trade", price, _stop_for(price, r1),
                min(supports[0] * 1.005, price), None,
                f"the workable floor ${trigger_wall:.2f} is "
                f"{(1 - trigger_wall / price) * 100:.0f}% away — beyond this "
                f"horizon's ~{cap * 100:.0f}% reach")
        nxt = supports[i + 1] if i + 1 < len(supports) else None
        if nxt is not None:
            if 1 - nxt * 1.005 / entry > cap:    # next floor beyond the vol budget
                continue
            target = nxt * 1.005
        else:
            target = entry * (1 - cap)
        room = 1 - target / entry
        if room >= _BREAKOUT_ROOM_FACTOR * tuning.min_move:
            stop = max(trigger_wall * 1.002, entry + tuning.stop_atr_mult * atr_abs)
            return _Geometry("breakout_wait", entry, stop, target, trigger_wall,
                             f"let it close below ${trigger_wall:.2f}, then sell the "
                             "retest of that level — don't chase the flush")
    return _Geometry("no_trade", price, _stop_for(price, r1),
                     min(s1 * 1.005, price), None,
                     "no breakdown leg fits the volatility budget — chop zone")


# --------------------------------------------------------------------------- #
# Crash-rebound regime — the NOK trap.
# --------------------------------------------------------------------------- #
_CRASH_DD = 0.15        # ≥15% off the 1-month extreme = crash/spike regime
_CRASH_RETRACE = 0.5    # an aim recovering ≥50% of that move counts as "large"


def _crash_regime(all_reports, price, entry, target, bull) -> tuple[bool, bool, float, float | None]:
    """(in_regime, large_aim, drawdown_frac, 1-month extreme).

    Backtest on NOK 1Y daily: when price sat ≥15% below its 1-month high, a
    +11.5% recovery within 10 days hit 0 of 34 times — V-shaped snapbacks to
    the crash-origin high basically don't happen on this horizon. Small
    first-wall bounces stay legitimate (that's the cluster the backtest
    actually liked); only LARGE aims — retracing most of the crash — get
    flagged. Mirrored for shorts fading a fresh spike.
    """
    rep = None
    if all_reports:
        rep = all_reports.get(Timeframe.M1) or all_reports.get(Timeframe.M6)
    if rep is None or not len(rep.df):
        return False, False, 0.0, None
    month = rep.df.tail(22)                       # ~1 month of daily bars
    try:
        if bull:
            ref = float(month["high"].max())
            dd = 1 - price / ref if ref else 0.0
            large = ref > entry and (target - entry) >= _CRASH_RETRACE * (ref - entry)
        else:
            ref = float(month["low"].min())
            dd = price / ref - 1 if ref else 0.0
            large = ref < entry and (entry - target) >= _CRASH_RETRACE * (entry - ref)
    except Exception:
        return False, False, 0.0, None
    return dd >= _CRASH_DD, large, dd, ref


# --------------------------------------------------------------------------- #
# Calibrated score.
# --------------------------------------------------------------------------- #
# Backtest-calibrated (120 points / 12 tickers): pure trend-alignment weighting
# was ANTI-predictive (low-score oversold points won 64% vs 43% for high scores),
# so alignment carries less weight and "rebound value" (buying low in the range
# with a soft RSI) earns points of its own.
_TF_CHECKS = (   # (timeframe, label, MA column, MA weight, MACD weight)
    (Timeframe.D5, "5D", "sma20", 4, 3),
    (Timeframe.M6, "6M", "sma50", 5, 4),
    (Timeframe.Y1, "1Y", "sma200", 4, 2),
)
_BIAS_FRAMES = (Timeframe.D1, Timeframe.D5, Timeframe.M1)


def _swing_score(bias: Direction, setup: str | None, setup_present: bool,
                 countertrend: bool, rr: float, geom: _Geometry, walls, supports,
                 fast: bool, df, all_reports, daily_atr_pct: float,
                 context: dict, crash_info=(False, False, 0.0, None),
                 ) -> tuple[int, str, list[SwingCheck]]:
    bull = bias == Direction.BULL
    side = "above" if bull else "below"
    checks: list[SwingCheck] = []

    setup_w = 8 if countertrend else 15
    setup_detail = (f"{setup} — countertrend, scalp tier" if (setup_present and countertrend)
                    else (setup or "no clean entry pattern right now"))
    checks.append(SwingCheck("Valid setup found", setup_present, setup_detail, setup_w))
    checks.append(SwingCheck(f"Reward ≥ {_MIN_RR:g}× risk (honest target, vol-aware stop)",
                             rr >= _MIN_RR, f"R:R {rr:.1f}:1", 12))

    # Clear path: no mapped level strictly between entry and target.
    lo, hi = sorted((geom.entry, geom.target))
    between = [w for w in (list(walls) + list(supports)) if lo * 1.001 < w < hi * 0.999]
    checks.append(SwingCheck("Clear path — no walls between entry and target",
                             not between,
                             ("clear air" if not between else
                              ", ".join(f"${w:.2f}" for w in between[:3]) + " in the way"),
                             8))

    # Crash-rebound regime: ≥15% below the 1-month high + a target that retraces
    # most of the crash = the V-shaped-snapback bet that historically never fills
    # on this horizon. Small first-wall bounces pass; large aims fail hard.
    in_crash, large_aim, dd, ref = crash_info
    if ref is not None:
        ok = not (in_crash and large_aim)
        name = ("Not betting on a crash snapback" if bull
                else "Not fading a fresh vertical spike")
        if in_crash and large_aim:
            detail = (f"price {dd*100:.0f}% off the 1-month {'high' if bull else 'low'} "
                      f"${ref:.2f} and the target retraces most of it — these recoveries "
                      "historically don't land inside a swing horizon")
        elif in_crash:
            detail = (f"{dd*100:.0f}% off the 1-month {'high' if bull else 'low'}, but the "
                      "aim is a modest first-wall move — scalp tier, allowed")
        else:
            detail = "no fresh crash/spike in the last month"
        checks.append(SwingCheck(name, ok, detail, 10))

    # Rebound value — the backtest's winning cluster: entries taken low, not chased.
    rsi_now = _last(df, "rsi")
    if rsi_now is not None:
        ok = rsi_now <= 45 if bull else rsi_now >= 55
        checks.append(SwingCheck(
            "Buying low — soft RSI" if bull else "Selling high — firm RSI", ok,
            f"RSI {rsi_now:.0f} ({'≤45 earns it' if bull else '≥55 earns it'})", 9))
    win = df.tail(60)
    if len(win) >= 20:
        lo60 = float(win["low"].min())
        hi60 = float(win["high"].max())
        if hi60 > lo60:
            pos = (geom.entry - lo60) / (hi60 - lo60)
            ok = pos <= 0.5 if bull else pos >= 0.5
            checks.append(SwingCheck(
                "Room to recover — lower half of the 60-bar range" if bull else
                "Room to fall — upper half of the 60-bar range", ok,
                f"price sits at {pos*100:.0f}% of the range", 9))

    # Multi-frame MA + MACD (6M carries the daily-bar history; n/a rows stay visible).
    def _frame_rows(rep_df, label: str, ma_col: str, w_ma: int, w_macd: int):
        price_f = _last(rep_df, "close")
        ma = _last(rep_df, ma_col)
        if price_f is None or ma is None:
            checks.append(SwingCheck(f"{label}: price {side} {ma_col.upper()}", False,
                                     "n/a — not enough history", w_ma, na=True))
        else:
            ok = price_f >= ma if bull else price_f <= ma
            checks.append(SwingCheck(f"{label}: price {side} {ma_col.upper()}", ok,
                                     f"{price_f:.2f} vs {ma:.2f}", w_ma))
        macd_v, sig = _last(rep_df, "macd"), _last(rep_df, "macd_signal")
        if macd_v is None or sig is None:
            checks.append(SwingCheck(f"{label}: MACD {side} signal", False,
                                     "n/a — not enough history", w_macd, na=True))
        else:
            ok = macd_v >= sig if bull else macd_v <= sig
            checks.append(SwingCheck(f"{label}: MACD {side} signal", ok,
                                     f"{macd_v:.3f} vs {sig:.3f}", w_macd))

    if all_reports:
        for tf, label, ma_col, w_ma, w_macd in _TF_CHECKS:
            rep = all_reports.get(tf)
            if rep is None and tf == Timeframe.M6:       # fall back to 1M if 6M absent
                rep = all_reports.get(Timeframe.M1)
                label = "1M"
            if rep is not None:
                _frame_rows(rep.df, label, ma_col, w_ma, w_macd)
    else:
        _frame_rows(df, "chart", "sma20", 12, 10)

    # Engine bias agreement — brings RSI/candles/volume in via the engine's own read.
    if all_reports:
        vals = []
        for tf in _BIAS_FRAMES:
            rep = all_reports.get(tf)
            if rep is not None:
                vals.append((tf.value, rep.bias_score))
        if vals:
            aligned = sum(1 for _, b in vals if (b > 0.1 if bull else b < -0.1))
            need = 2 if len(vals) >= 2 else 1
            checks.append(SwingCheck(
                "Engine bias agrees (1D/5D/1M)", aligned >= need,
                " · ".join(f"{t} {b:+.2f}" for t, b in vals), 6))

    # RSI sanity — don't buy overbought / short oversold.
    rsi_dec = _last(df, "rsi")
    rsi_m1 = None
    if all_reports and all_reports.get(Timeframe.M1) is not None:
        rsi_m1 = _last(all_reports[Timeframe.M1].df, "rsi")
    if rsi_dec is not None:
        ok = (rsi_dec <= 70 and (rsi_m1 is None or rsi_m1 <= 75)) if bull else \
             (rsi_dec >= 30 and (rsi_m1 is None or rsi_m1 >= 25))
        detail = f"decision RSI {rsi_dec:.0f}" + (f" · 1M RSI {rsi_m1:.0f}" if rsi_m1 is not None else "")
        checks.append(SwingCheck("RSI not at an extreme", ok, detail, 4))

    # No chase: a ≥5% daily move in the last 3 daily bars = post-news spike risk.
    daily_rep = None
    if all_reports:
        for tf in (Timeframe.M6, Timeframe.M1, Timeframe.Y1):
            if all_reports.get(tf) is not None:
                daily_rep = all_reports[tf]
                break
    if daily_rep is not None:
        closes = daily_rep.df["close"].dropna()
        chase = False
        if len(closes) >= 4:
            rets = closes.pct_change().iloc[-3:] * 100
            chase = bool((rets.abs() >= _CHASE_PCT).any())
        checks.append(SwingCheck(
            "No chase — no ≥5% daily move in the last 3 days", not chase,
            ("calm tape" if not chase else
             f"a {rets.abs().max():.1f}% day just happened — retest risk"), 6))

        # Overextension vs the 6M 20-day average.
        sma20_d = _last(daily_rep.df, "sma20")
        price_d = _last(daily_rep.df, "close")
        if sma20_d and price_d:
            ext = (price_d / sma20_d - 1) * 100
            ok = ext <= _EXTENSION_PCT if bull else ext >= -_EXTENSION_PCT
            checks.append(SwingCheck(
                "Not overextended vs 20-day average", ok,
                f"{ext:+.1f}% from the daily 20-MA", 5))

        # Bollinger Bands — closing outside the 2σ band is a textbook blowoff.
        bb = _last(daily_rep.df, "bb_upper" if bull else "bb_lower")
        if bb and price_d:
            inside = price_d <= bb if bull else price_d >= bb
            checks.append(SwingCheck(
                "Inside the Bollinger band (not a 2σ blowoff)", inside,
                f"close ${price_d:.2f} vs {'upper' if bull else 'lower'} band ${bb:.2f}", 5))

        # ADX/DMI — is the trend strong, and in our direction?
        adx_v = _last(daily_rep.df, "adx")
        pdi, mdi = _last(daily_rep.df, "plus_di"), _last(daily_rep.df, "minus_di")
        if adx_v is not None and pdi is not None and mdi is not None:
            with_dir = pdi >= mdi if bull else mdi >= pdi
            ok = with_dir or adx_v < _ADX_TREND   # a weak trend can't fight us; a strong adverse one can
            checks.append(SwingCheck(
                "Trend strength agrees (ADX/DMI)", ok,
                f"ADX {adx_v:.0f}, {'+DI' if pdi >= mdi else '−DI'} leads"
                + (" — strong trend" if adx_v >= _ADX_TREND else " — weak/chop"), 5))

    # Strategy conflict — swinging against the app's own long-term read.
    inv_pct = context.get("investor_pct")
    if inv_pct is not None:
        ok = inv_pct >= 45 if bull else inv_pct <= 55
        checks.append(SwingCheck(
            "No conflict with the long-term read", ok,
            f"investor conviction {inv_pct}% bullish", 4))

    # News/analyst tailwind — live sentiment must not fight the direction.
    sent = context.get("sentiment")
    if sent is not None:
        ok = sent >= 0.05 if bull else sent <= -0.05
        checks.append(SwingCheck(
            "News/analyst tailwind", ok,
            f"sentiment {sent:+.2f} (analyst + price target + news)", 6))

    # --- informational rows (weight 0 — shown, never scored) -----------------
    # 52-week-high headroom: targets beyond known history deserve a flag.
    hi52 = None
    if all_reports:
        for tf in (Timeframe.Y1, Timeframe.M6):
            rep = all_reports.get(tf)
            if rep is not None and len(rep.df):
                hi52 = float(rep.df["high"].max())
                break
    if hi52:
        headroom = (hi52 / geom.entry - 1) * 100
        checks.append(SwingCheck(
            "52-week-high headroom", geom.target <= hi52 * 1.001,
            f"52w high ${hi52:.2f} ({headroom:+.1f}% from entry) — "
            + ("target stays under it" if geom.target <= hi52 * 1.001
               else "target is BEYOND it (blue-sky run needed)"), 0))
    edays = context.get("earnings_days")
    if edays is not None:
        checks.append(SwingCheck("Earnings proximity", edays > context.get(
            "earnings_guard_days", 14),
            f"earnings in {edays} day{'s' if edays != 1 else ''}", 0))
    tgt = context.get("analyst_target")
    if tgt:
        ok = tgt >= geom.entry if bull else tgt <= geom.entry
        checks.append(SwingCheck("Street sanity", ok,
                                 f"analyst mean target ${tgt:.2f} vs entry ${geom.entry:.2f}", 0))
    checks.append(SwingCheck("Fast-mover energy (info)", fast,
                             "gap/volume spike present — moves fast both ways" if fast
                             else "no unusual energy", 0))

    denom = sum((c.weight / 2 if c.na else c.weight) for c in checks if c.weight)
    earned = sum(c.weight for c in checks if c.weight and c.ok and not c.na)
    pct = round(earned / denom * 100) if denom else 0

    # ⭐ Confluence bonus — the backtest's elite cluster: a with-trend setup,
    # honest R:R, clear path AND rebound value all at once. These conditions are
    # near-contradictory in normal tape, so when they coincide the case is
    # genuinely top-shelf and the score should reach the 85–95 zone.
    def _ok(name_part: str) -> bool:
        return any(c.ok and not c.na and name_part in c.name for c in checks)

    core = (setup_present and not countertrend and rr >= _MIN_RR
            and _ok("Clear path"))
    rebound_hits = sum(1 for p in ("Buying low", "Selling high",
                                   "Room to recover", "Room to fall") if _ok(p))
    bonus = 0
    if core and rebound_hits >= 1:
        bonus = 8 if rebound_hits == 1 else 12
        checks.append(SwingCheck(
            "⭐ A-grade confluence", True,
            f"with-trend setup + R:R + clear path + rebound value (+{bonus})", 0))
    pct = min(100, pct + bonus)

    aim_pct = abs(geom.target / geom.entry - 1) * 100
    if aim_pct < 3.0:
        pct = min(pct, 40)
    label = ("Strong" if pct >= 75 else "Good" if pct >= 55
             else "Weak — wait" if pct >= 35 else "Avoid")
    return pct, label, checks


# --------------------------------------------------------------------------- #
def build_swing_plan(report: TimeframeReport, usecase: UseCase,
                     pace: SwingPace = SwingPace.STANDARD,
                     price_override: float | None = None,
                     all_reports: dict | None = None,
                     context: dict | None = None) -> SwingPlan | None:
    """Build the honest swing plan.

    price_override: live tick recompute. all_reports: Timeframe→report for the
    multi-frame score + daily ATR. context: {investor_pct, earnings_days,
    analyst_target} — optional external sanity inputs.
    """
    if price_override and price_override > 0:
        price = float(price_override)
    else:
        price = float(report.meta.get("last_close", 0.0))
    if price <= 0:
        return None
    df = report.df
    names = {s.name for s in report.signals}
    fast = bool(names & _FAST)
    tuning = SWING_PACE[pace]
    context = dict(context or {})
    context.setdefault("earnings_guard_days", tuning.earnings_guard_days)

    atr_frac, budget_frac, atr_src = _daily_atr(all_reports, df, price)
    atr_abs = atr_frac * price
    budget_abs = budget_frac * price

    plan = _build_side(report, price, df, names, fast, tuning, all_reports,
                       context, atr_abs, budget_abs, atr_frac, atr_src,
                       short=(usecase == UseCase.SELL),
                       own=(usecase == UseCase.OWN))

    # Low-history names (fresh IPOs / new listings) have no sma50, no level map,
    # and no MACD history — the mature setup score is mostly `n/a`. Route the
    # *score* to the emerging demand read instead: it rewards genuine eager
    # buying but caps how certain a thin-history call can look and refuses to
    # greenlight a stretched, extended move. Geometry/levels stay as built.
    if usecase != UseCase.SELL:
        _apply_emerging(plan, all_reports, df, context)
    return plan


def _longest_daily(all_reports, df) -> tuple[object, int]:
    """(frame with the most daily-bar history, its bar count).

    Intraday frames (1D/5D) are excluded — only true daily frames count toward
    'how much history exists'. Falls back to the decision frame when no daily
    frame is present."""
    best_df, best_bars = df, len(df)
    if all_reports:
        for tf in _DAILY_FRAMES:
            rep = all_reports.get(tf)
            if rep is not None and len(rep.df) > best_bars:
                best_df, best_bars = rep.df, len(rep.df)
    return best_df, best_bars


def _apply_emerging(plan: SwingPlan, all_reports, df, context: dict) -> None:
    """When history is too thin to trust the mature score, overwrite the score
    with the emerging demand read and let an `extended` flag veto a GO."""
    daily_df, bars = _longest_daily(all_reports, df)
    if bars >= EMERGING_MAX_BARS:
        return
    es = score_emerging(daily_df,
                        offering_price=context.get("offering_price"),
                        vwap=context.get("vwap"))
    plan.emerging = es
    plan.score = es.score
    plan.score_label = es.label
    plan.confidence = "low"            # thin history is never high-conviction
    plan.reasons.insert(0, es.summary)

    # The score can be high (real demand) while the move is too stretched to
    # chase — keep the two jobs separate: demand raises the score, 'extended'
    # vetoes the entry. An extended name is never an order ticket (no GO, no
    # armed breakout), only a watch.
    if es.extended:
        plan.vetoes = (*plan.vetoes, "extended")
        plan.actionable = False
        if plan.go or plan.light == "go":
            plan.go = False
            plan.light = "forming"
        plan.guidance = (
            f"Demand looks genuine, but price is {es.extension_pct:+.0f}% above "
            f"the ${es.anchor:.2f} anchor — too stretched to chase. Wait for it "
            "to hold a higher low before entering.")


def _ind_frame(all_reports, df):
    """The frame whose INDICATORS drive setup detection.

    Short decision frames (1M = 22 daily bars) cannot compute sma50/sma200/MACD
    — which silently made the with-trend setups undetectable (backtest: only
    2 of 120 points had a setup). Trend context comes from a frame with real
    history (6M daily preferred); levels/geometry stay on the decision frame.
    """
    if all_reports:
        for tf in (Timeframe.M6, Timeframe.YTD, Timeframe.Y1):
            rep = all_reports.get(tf)
            if rep is not None and _last(rep.df, "sma50") is not None:
                return rep.df
    return df


def _detect_long_setup(report, price, df, names, atr_abs, ind_df=None) -> str | None:
    ind = ind_df if ind_df is not None else df
    sma50 = _last(ind, "sma50")
    sma200 = _last(ind, "sma200")
    ema20 = _last(ind, "ema20")
    rsi = _last(df, "rsi", _last(ind, "rsi", 50.0))          # 0 is a reading, not a gap
    supports = sorted((lv.price for lv in report.levels if lv.price < price), reverse=True)
    resistances = sorted(lv.price for lv in report.levels if lv.price > price)
    s1 = supports[0] if supports else None
    r1 = resistances[0] if resistances else None
    uptrend = sma50 is not None and price >= sma50
    above_200 = sma200 is None or price >= sma200
    bull_conf = [s for s in report.signals if s.name in _BULL_CONFIRM]
    tc = report.trend_change

    if tc.likely and tc.direction == Direction.BULL and above_200:
        return "Trend-change reversal (early)"
    if ("premarket_gap_up" in names) or ("macd_bull_cross" in names and "volume_spike" in names):
        return "Momentum / gap"
    if r1 is not None and "volume_spike" in names and (price - r1) <= 0 and (r1 - price) <= 0.5 * atr_abs:
        return "Breakout (volume)"
    if rsi <= 40 and bull_conf and above_200:
        return "Oversold reversal at support"
    if uptrend and ema20 is not None and abs(price - ema20) <= max(atr_abs, 0.02 * price) \
            and _rising(ind, "ema20"):
        return "Pullback to 20-EMA"
    if uptrend and s1 is not None and (price - s1) <= atr_abs:
        return "Support test (uptrend)"
    return None


def _detect_short_setup(report, price, df, names, atr_abs, ind_df=None) -> str | None:
    ind = ind_df if ind_df is not None else df
    sma50 = _last(ind, "sma50")
    rsi = _last(df, "rsi", _last(ind, "rsi", 50.0))
    resistances = sorted(lv.price for lv in report.levels if lv.price > price)
    r1 = resistances[0] if resistances else None
    downtrend = sma50 is not None and price <= sma50
    bear_conf = [s for s in report.signals if s.name in _BEAR_CONFIRM]
    tc = report.trend_change
    if tc.likely and tc.direction == Direction.BEAR:
        return "Trend-change reversal (down)"
    if ("premarket_gap_down" in names) or ("macd_bear_cross" in names and "volume_spike" in names):
        return "Momentum / gap (down)"
    if rsi >= 60 and bear_conf:
        return "Overbought reversal at resistance"
    if downtrend and r1 is not None and (r1 - price) <= atr_abs:
        return "Rally into resistance (downtrend)"
    return None


def _build_side(report, price, df, names, fast, tuning: PaceTuning, all_reports,
                context, atr_abs, budget_atr_abs, atr_frac, atr_src,
                short: bool, own: bool) -> SwingPlan:
    bias = Direction.BEAR if short else Direction.BULL
    walls, supports = _merged_levels(report, all_reports, price, noise_abs=atr_abs)

    ind_df = _ind_frame(all_reports, df)
    setup = (_detect_short_setup(report, price, df, names, atr_abs, ind_df) if short
             else _detect_long_setup(report, price, df, names, atr_abs, ind_df))
    countertrend = setup in _COUNTERTREND_SETUPS
    sma50 = _last(ind_df, "sma50")
    sma200 = _last(ind_df, "sma200")
    strong_downtrend = (not short and sma50 is not None and price < sma50
                        and sma200 is not None and price < sma200)
    setup_present = setup is not None and not strong_downtrend

    # Famous-indicator guards, computed once: an extended close (outside the 2σ
    # Bollinger band) means the leg is already spent — don't chase a breakout into
    # it; a strong adverse ADX trend vetoes a GO further down.
    overext, adverse_trend, veto_notes = _indicator_guards(all_reports, df, short)

    # Daily-MACD momentum veto. In the trade book this was the single cleanest
    # winner/loser separator: losers were systematically entered with the daily
    # MACD *below* its signal (negative histogram), winners above it. So an entry
    # whose own daily momentum line disagrees with its direction never reaches GO.
    macd_against, macd_note = _macd_against(all_reports, df, short)
    if macd_note:
        veto_notes.append(macd_note)

    geom = (_short_geometry(price, walls, supports, atr_abs, budget_atr_abs,
                            tuning, countertrend, leg_spent=overext) if short
            else _long_geometry(price, walls, supports, atr_abs, budget_atr_abs,
                                tuning, countertrend, leg_spent=overext))

    entry, stop, target1 = geom.entry, geom.stop, geom.target
    risk = abs(entry - stop)
    reward = abs(target1 - entry)
    rr = reward / risk if risk > 0 else 0.0
    aim = reward / entry  # fraction

    crash_info = _crash_regime(all_reports, price, entry, target1, bull=not short)
    crash_block = crash_info[0] and crash_info[1]

    # Breakout-trigger proximity: an armed stop order is only honest when price
    # is already coiled at the wall. A trigger a day's range away (the AAL
    # $15.35 arm with price at $14.74) fills only after a +4% momentum rip
    # through untested walls — front-running the close-confirmation this very
    # plan asks for. Far trigger = watch framing, never an order ticket.
    trigger_dist: float | None = None
    if geom.kind == "breakout_wait" and geom.trigger and price:
        trigger_dist = ((1 - geom.trigger / price) if short
                        else (geom.trigger / price - 1))
    trigger_near_band = max(_TRIGGER_NEAR_PCT, 0.6 * atr_frac)
    trigger_near = trigger_dist is not None and trigger_dist <= trigger_near_band

    score, score_label, checks = _swing_score(
        bias, setup, setup_present, countertrend, rr, geom, walls, supports,
        fast, df, all_reports, atr_frac, context, crash_info)

    # GO gating: only an immediate plan, with-trend tier (or sanctioned scalp),
    # honest R:R, a worthwhile aim, no earnings landmine inside the horizon,
    # and not a large-aim bet on a V-shaped crash recovery.
    inv_pct = context.get("investor_pct")
    tier_ok = (not countertrend) or (inv_pct is None or inv_pct >= 45) or \
              (tuning.budget_days <= 3)     # fast pace may scalp first-wall bounces
    edays = context.get("earnings_days")
    earnings_block = edays is not None and edays <= tuning.earnings_guard_days
    # Volume confirmation, scoped by setup TYPE. A blanket high-volume rule would
    # wrongly veto pullbacks — which are healthy precisely when selling DRIES UP:
    #   • breakout / gap-and-go / momentum-gap → need a surge      (rvol > 1.5)
    #   • pullback                             → need drying volume (rvol < 1.0)
    #   • everything else                      → neutral, no volume veto
    # rvol is None (thin/no volume history) never blocks — visible honesty, not a veto.
    rvol = relative_volume(df)
    _setup = setup or ""
    if _setup == "gap_and_go_orb" or "Breakout" in _setup or "Momentum" in _setup:
        vol_ok = (rvol is None) or (rvol > _MIN_BREAKOUT_RVOL)
    elif "Pullback" in _setup:
        vol_ok = (rvol is None) or (rvol < _PULLBACK_MAX_RVOL)
    else:
        vol_ok = True
    # Famous-indicator vetoes (overext / adverse_trend computed above): a 2σ
    # Bollinger blowoff (don't chase) or a strong ADX trend running against the
    # entry (don't catch the knife) is never a GO.
    go = (geom.kind == "immediate" and setup_present and tier_ok
          and rr >= _MIN_RR and aim >= tuning.min_move and vol_ok
          and not strong_downtrend and not earnings_block and not crash_block
          and not overext and not adverse_trend and not macd_against)
    light = "go" if go else ("forming" if (setup_present or geom.kind == "breakout_wait")
                             else "no")
    vetoes = tuple(name for name, passed in (
        ("not immediate", geom.kind == "immediate"), ("no setup", setup_present),
        ("strong downtrend", not strong_downtrend), ("earnings", not earnings_block),
        ("crash rebound", not crash_block), ("outside the 2-sigma band", not overext),
        ("ADX against", not adverse_trend), ("MACD against", not macd_against),
        ("countertrend tier", tier_ok), ("R:R", rr >= _MIN_RR),
        ("aim", aim >= tuning.min_move), ("volume", vol_ok)) if not passed)

    # --- guidance: the one-line expert sentence ---
    d = "short" if short else "long"
    if go:
        guidance = (f"Enter {d} near ${entry:.2f} now · stop ${stop:.2f} "
                    f"({(stop/entry-1)*100:+.1f}%) · {geom.note} → target ${target1:.2f} "
                    f"({(target1/entry-1)*100:+.1f}%).")
    elif (setup_present and (overext or adverse_trend or macd_against)
          and geom.kind == "immediate"):
        guidance = ("Setup is there, but a key indicator says don't enter here: "
                    + "; ".join(veto_notes) + ". Wait for it to reset.")
    elif setup_present and not vol_ok and geom.kind == "immediate":
        if "Pullback" in _setup:
            guidance = (f"Pullback setup, but volume isn't drying up ({rvol:.1f}× average) "
                        "— wait for sellers to exhaust (sub-average volume) before entering.")
        else:
            guidance = (f"Breakout needs volume confirmation — only {rvol:.1f}× average "
                        f"(need > {_MIN_BREAKOUT_RVOL:g}×). Wait for the volume surge.")
    elif geom.kind == "breakout_wait":
        guidance = (f"No room to the next {'floor' if short else 'ceiling'} — "
                    f"{geom.note}, then target ${target1:.2f} "
                    f"({abs(target1/entry-1)*100:.1f}% from the trigger).")
        if trigger_dist is not None and not trigger_near:
            guidance += (f" The trigger sits {trigger_dist*100:.1f}% "
                         f"{'below' if short else 'above'} the current price — "
                         "set an alert, don't park an order this far out.")
        if tuning.stop_atr_mult * atr_frac > abs(target1 / entry - 1):
            guidance += (f" Note: daily volatility ~{atr_frac*100:.1f}% exceeds that room — "
                         "size small or skip.")
    elif geom.kind == "no_trade":
        up_w = f"${walls[0]:.2f}" if walls else "the next high"
        dn_w = f"${supports[0]:.2f}" if supports else "the next low"
        guidance = (f"No swing here ({geom.note}). Watch a break above {up_w} "
                    f"or a slide under {dn_w}.")
    elif earnings_block:
        guidance = f"Earnings in {edays} days — inside the {tuning.horizon} horizon; stand aside."
    elif not setup_present:
        guidance = "No valid setup — wait for a pullback, an oversold bounce, or a breakout to line up."
    elif crash_block:
        guidance = (f"Crash-rebound regime — price is {crash_info[2]*100:.0f}% off its 1-month "
                    f"{'high' if not short else 'low'} and the aim retraces most of that move; "
                    "snapbacks this fast historically don't fill. Wait for the tape to settle.")
    elif rr < _MIN_RR:
        guidance = (f"Setup present but honest R:R is only {rr:.1f}:1 (need ≥{_MIN_RR:g}) — "
                    f"wait for a better entry or more room.")
    else:
        guidance = f"Aim {aim*100:.1f}% is below the {tuning.min_move*100:.0f}% minimum — not worth the risk."

    # --- reasons ---
    reasons: list[str] = []
    conf_set = _BEAR_CONFIRM if short else _BULL_CONFIRM
    confirms = [s for s in report.signals if s.name in conf_set]
    if setup and setup.startswith("Trend-change"):
        for r in report.trend_change.reasons[:2]:
            reasons.append(f"✓ {r}")
    for s in confirms[:3]:
        reasons.append(f"✓ {s.evidence}")
    if countertrend and setup_present:
        reasons.append("⚠️ Countertrend setup — a bounce scalp against the prevailing move; "
                       "first-wall target only, size small.")
    if rr > 4 and countertrend:
        reasons.append("⚠️ R:R above 4:1 on a countertrend setup is usually a math artifact — "
                       "treat with suspicion.")
    reasons.append(f"Daily volatility ~{atr_frac*100:.1f}%/day (from {atr_src}) sizes the stop.")
    budget_frac = budget_atr_abs / price if price else atr_frac
    if budget_frac < atr_frac * 0.9:
        reasons.append(f"⚖️ Target budget uses the calmer 60-day median ATR "
                       f"(~{budget_frac*100:.1f}%/day) — the recent volatility spike "
                       "doesn't inflate the aim.")
    reasons.append(f"Entry ${entry:.2f} · Stop ${stop:.2f} ({(stop/entry-1)*100:+.1f}%) · "
                   f"Target ${target1:.2f} ({(target1/entry-1)*100:+.1f}%) · R:R {rr:.1f}:1.")
    if own:
        reasons.insert(0, "Managing an existing position: use the stop to protect and the target to trim.")

    # Second target: next wall beyond target1 (honest as well).
    if short:
        beyond = [s for s in supports if s < target1 * 0.995]
        target2 = beyond[0] if beyond else None
    else:
        beyond = [w for w in walls if w > target1 * 1.005]
        target2 = beyond[0] if beyond else None

    # Broker-instruction worthiness: a GO plan, or a breakout leg whose trigger
    # is within reach (price coiled at the wall, ≤ max(1.5%, 0.6×dailyATR)) and
    # already clears the R:R gate. Everything else renders as a watch plan
    # (alerts, not orders).
    actionable = go or (geom.kind == "breakout_wait" and rr >= _MIN_RR
                        and trigger_near and not crash_block and not earnings_block)

    return SwingPlan(
        setup=setup or "No setup", bias=bias, entry=round(entry, 2),
        entry_note=geom.note,
        stop=round(stop, 2), stop_pct=round((stop / entry - 1) * 100, 1),
        target1=round(target1, 2), target1_pct=round((target1 / entry - 1) * 100, 1),
        target2=round(target2, 2) if target2 else None, rr=round(rr, 1),
        risk_pct=round(abs(stop / entry - 1) * 100, 1), go=go, light=light,
        confidence=_confidence(go, rr, len(confirms)), reasons=reasons,
        horizon=tuning.horizon, fast_mover=fast,
        score=score, score_label=score_label, checks=checks,
        kind=geom.kind, guidance=guidance, trigger=geom.trigger,
        daily_atr_pct=round(atr_frac * 100, 1), atr_source=atr_src,
        actionable=actionable, vetoes=vetoes,
    )


def _confidence(go: bool, rr: float, confirms: int) -> str:
    if go and rr >= 3 and confirms >= 2:
        return "high"
    if go:
        return "moderate"
    return "low"
