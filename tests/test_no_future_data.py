"""Conditions that used to read a bar still in progress, or a whole day at once."""
import numpy as np
import pandas as pd
import pytest

from stockanalyzer import bar_archive, replay
from stockanalyzer.analysis import asof
from stockanalyzer.analysis.daycard import build_day_card
from stockanalyzer.analysis.engine import analyze_timeframe
from stockanalyzer.analysis.indicators import relative_volume, relative_volume_at_clock
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups import SETUPS, harness, level_fade, silver_bullet
from stockanalyzer.setups.base import SetupDecision, in_opening_freeze
from tests.test_level_fade import _bars, _daily as _levels
from tests.test_replay_book import _bar
from tests.test_setups import DAY, PREV, _db_session, _flat, _hist, _sb_session

ET = "America/New_York"
SB_MKT = next(c for c in silver_bullet.VARIANTS if c.name == "sb-mkt")
KEYS = ("t", "signal_t", "variant", "entry", "stop", "target")


def _orders(hist, variants):
    return [{k: t[k] for k in KEYS} for t in harness.run_day(hist, 1, variants, cost_gate=False)]


# --------------------------------------------------------------------------- #
# The market filter.
# --------------------------------------------------------------------------- #
def _with_market(market):
    return {**_hist(_sb_session()), "market_i5": market}


def test_the_fill_bars_market_close_cannot_change_who_is_eligible():
    """Signal on the 10:10 bar, order working from 10:15. QQQ's 10:15 close is not known yet."""
    up = _flat(DAY, 400.0)
    up.iloc[1:, 3] = 401.0
    [base] = _orders(_with_market(up), [(silver_bullet, SB_MKT)])
    assert (base["signal_t"], base["t"]) == ("10:10", "10:15")
    for k in (8, 9):                                 # the signal bar's own close, and the fill bar's
        crash = up.copy()
        crash.iloc[k:, 3] = 380.0
        assert _orders(_with_market(crash), [(silver_bullet, SB_MKT)]) == [base], k
    known = up.copy()
    known.iloc[7:, 3] = 380.0                        # the last bar finished before the touch
    assert _orders(_with_market(known), [(silver_bullet, SB_MKT)]) == []


@pytest.mark.parametrize("broken", ["stale", "yesterday", "no open"])
def test_a_missing_or_old_market_bar_stands_aside(broken):
    up = _flat(DAY, 400.0)
    up.iloc[1:, 3] = 401.0
    market = {"stale": up.iloc[:5], "no open": up.iloc[1:],
              "yesterday": up.set_axis(up.index - pd.Timedelta(days=1))}[broken]
    assert _orders(_with_market(market), [(silver_bullet, SB_MKT)]) == []


# --------------------------------------------------------------------------- #
# The rest of the day.
# --------------------------------------------------------------------------- #
def test_the_afternoon_cannot_change_or_erase_a_morning_order():
    variants = [(m, cfg) for m in SETUPS.values() for cfg in m.VARIANTS]
    for session in (_sb_session(), _db_session()):
        base = [o for o in _orders(_hist(session), variants) if o["t"] < "12:00"]
        assert base
        wild, late = session.copy(), session.index >= f"{DAY} 12:00"
        wild.loc[late, ["open", "high", "low", "close"]] *= 0.8
        sparse = session[~late | (np.arange(len(session)) % 5 == 0)]    # a thin afternoon
        outage = session[~late]
        for changed in (wild, sparse, outage):
            assert [o for o in _orders(_hist(changed), variants) if o["t"] < "12:00"] == base


def test_a_late_outage_flags_the_exit_and_keeps_the_order():
    s = _sb_session()
    s.iloc[10:, :4] = [98.4, 98.5, 98.3, 98.4]                       # no exit before the outage
    [t] = harness.run_day(_hist(s.iloc[:30]), 1, [(silver_bullet, silver_bullet.VARIANTS[0])])
    assert t["t"] == "10:15" and t["status"] == "open"
    assert t["net_r"] is None and t["best_r"] is None
    with pytest.raises(ValueError, match="Unresolved"):              # and it cannot be averaged away
        harness.summarize(pd.DataFrame([t]))


# --------------------------------------------------------------------------- #
# Volume.
# --------------------------------------------------------------------------- #
def test_every_print_is_judged_on_earlier_prints_and_says_so():
    bars = _flat(DAY, 100)
    bars["volume"] = 100.0
    bars.iloc[1, 4] = 10_000                                         # too early to judge
    bars.iloc[20, 4] = 90_000
    flags = bar_archive.volume_flags(bars)
    assert list(flags.iloc[:3]) == ["warm-up"] * 3 and flags.iloc[20] == "suspicious"
    assert (flags == "suspicious").sum() == 1
    fixed = bar_archive.repaired_volume(bars)
    assert fixed.iloc[1] == 10_000 and fixed.iloc[20] == 100
    for n in range(1, len(bars) + 1):                                # appending never rewrites
        assert bar_archive.repaired_volume(bars.iloc[:n]).equals(fixed.iloc[:n])
        assert bar_archive.volume_flags(bars.iloc[:n]).equals(flags.iloc[:n])
    assert bars.iloc[20, 4] == 90_000                                # the raw print is untouched


def _days(n, volume, pre=0.0):
    frames = []
    for k, d in enumerate(pd.bdate_range(end=DAY, periods=n)):
        day = _flat(d.strftime("%Y-%m-%d"), 100)
        day["volume"] = volume * np.linspace(3, 1, len(day))         # busy open, quiet noon
        if pre:
            early = _flat(d.strftime("%Y-%m-%d"), 100, n=30, start="07:00")
            early["volume"] = pre
            frames.append(early)
        frames.append(day)
    return pd.concat(frames)


def test_volume_at_the_same_clock_ignores_premarket_and_the_daily_curve():
    bars = _days(10, 1000.0, pre=1.0)
    at = bars.index[bars.index.strftime("%H:%M") == "09:45"]
    upto = bars[bars.index <= at[-1]]
    assert relative_volume_at_clock(upto) == pytest.approx(1.0)      # an ordinary 09:45
    assert relative_volume(upto.tail(40)) > 1.5                      # the live gauge calls it a surge
    assert relative_volume_at_clock(bars[bars.index <= at[3]]) is None      # too few sessions


# --------------------------------------------------------------------------- #
# The day card: extended hours apart from the session.
# --------------------------------------------------------------------------- #
def test_the_card_names_premarket_levels_and_can_leave_them_out():
    pre = _flat(DAY, 90.0, n=60, start="04:30")
    day = _flat(DAY, 100.0, n=30)
    reports = {Timeframe.D1: analyze_timeframe(pd.concat([pre, day]))}
    whole, regular = build_day_card(reports, 100.0), build_day_card(reports, 100.0, regular_only=True)
    assert whole.session_low == 89.9 and not whole.regular_only      # what the live bots read
    assert (regular.session_low, regular.session_high) == (99.9, 100.1) and regular.regular_only
    assert regular.n_session_bars == 30
    for card in (whole, regular):
        assert (card.premarket_low, card.premarket_high) == (89.9, 90.1)
        assert card.session_open == 100.0


# --------------------------------------------------------------------------- #
# Entry windows.
# --------------------------------------------------------------------------- #
def _level_day():
    """A 52-week low at 120.30 faded in the opening range: the 09:30 bar tags it."""
    s = _bars(DAY, 123.0)
    s.iloc[0, :4] = [121.0, 121.1, 120.5, 120.8]
    s.iloc[1, :4] = [120.8, 121.4, 120.7, 121.3]
    return s, _levels(high=160.0, low=120.3, end=PREV)


def test_a_level_fade_trades_at_09_35_in_every_engine():
    """NVDA on 2026-12-11 was bought at 09:35. A replay that began at 09:45 never saw it."""
    s, daily = _level_day()
    cfg = level_fade.VARIANTS[0]
    hist = {"i5": pd.concat([_bars(PREV, 123.0), s]), "daily": daily,
            "days": [pd.Timestamp(PREV), pd.Timestamp(DAY)]}
    [t] = harness.run_day(hist, 1, [(level_fade, cfg)])
    assert (t["signal_t"], t["t"], t["entry"]) == ("09:30", "09:35", 120.8)
    from dataclasses import replace
    bars = [replace(_bar(i), t=ts, epoch=ts.timestamp()) for i, ts in enumerate(s.index)]
    read = replay._setup_reads(hist["i5"], daily, pd.Timestamp(DAY), None, s, bars)
    fired = [b for b in read if any(d.fired and d.variant == cfg.name for d in b.bots.setups)]
    assert fired[0].clock == "09:30" and replay.REPLAY_START == "09:30"
    from stockanalyzer import setup_bots
    ctx = setup_bots.live_context(hist["i5"], daily, None, pd.Timestamp(f"{DAY} 09:35:02", tz=ET))
    [live] = [d for d in setup_bots.decisions(ctx, opening_range=True) if d.fired]
    assert (live.variant, live.stop, live.target) == (cfg.name, t["stop"], t["target"])


def test_other_setups_wait_for_the_opening_range_in_every_engine(monkeypatch):
    """The live worker freezes them until 09:45. The harness and the replay must too."""
    always = lambda ctx, cfg: SetupDecision(True, "x", "gap_fill_reclaim", cfg.name, 100, 98, 106, 3.0)
    mod = SETUPS["gap_fill_reclaim"]
    monkeypatch.setattr(mod, "signal", always)
    hist = _hist(_flat(DAY, 100.0))
    [t] = harness.run_day(hist, 1, [(mod, mod.VARIANTS[0])])
    assert (t["signal_t"], t["t"]) == ("09:40", "09:45")             # decided AT 09:45, not before
    for clock, frozen in (("09:44", True), ("09:45", False)):
        when = pd.Timestamp(f"{DAY} {clock}", tz=ET)
        assert in_opening_freeze(mod, when) is frozen
        assert not in_opening_freeze(level_fade, when)


def test_an_entry_window_is_read_when_the_bar_ends(monkeypatch):
    """The 11:30 bar's close is known at 11:35, after the Gap-and-Go window. The live worker
    refuses it, so the replay must refuse it too."""
    seen = []
    monkeypatch.setattr(replay.orb, "gap_and_go_signal",
                        lambda o, df, px, when: seen.append(when) or None)
    monkeypatch.setattr(replay.reversal, "reversal_signal",
                        lambda card, df, px, trend, pc, when, cfg: seen.append(when) or None)
    s = pd.concat([_flat(PREV, 100.0), _flat(DAY, 100.0)])
    t = pd.Timestamp(f"{DAY} 11:30", tz=ET)
    plan = _any_plan()
    reports = {Timeframe.D1: analyze_timeframe(s[s.index <= t])}
    replay._eval_bar(0, t, s.loc[t], reports, None, 99.0, plan=plan)
    assert set(seen) == {asof.decision_at(t)}
    seen.clear()
    replay.live_bar(reports, 100.0, t, None, 99.0, plan)             # live: the clock itself
    assert set(seen) == {t}


def _any_plan():
    from stockanalyzer.explain import UseCase
    from stockanalyzer.explain.swing import build_swing_plan
    from stockanalyzer.strategy import SwingPace
    rep = analyze_timeframe(_levels(high=130, low=80, n=60, end=PREV))
    return build_swing_plan(rep, UseCase.BUY, SwingPace.FAST, all_reports={Timeframe.M6: rep})
