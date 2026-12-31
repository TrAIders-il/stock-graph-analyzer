"""Scored twins (``scored_bots``) and the sector read (``sectors``): size by score, nothing
later than the entry, and the original bots left exactly as they were."""
from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import replay, scored_bots, sectors, setup_bots, virtualbook
from stockanalyzer.analysis.engine import analyze_timeframe
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups.base import SetupDecision
from tests.test_replay_book import (_ALL_BOTS, _NO_BOTS, _bar, _db, _session, _with_setup)

ET = "America/New_York"
DAY = pd.Timestamp("2026-12-22")
GAP, XFADE = scored_bots.BOTS


def _at(clock: str) -> pd.Timestamp:
    return pd.Timestamp(f"2026-12-22 {clock}", tz=ET)


def _daily(seed: int, factor=None, load: float = 1.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=DAY - pd.Timedelta(days=1), periods=120)
    ret = rng.normal(0, 0.004 if factor is not None else 0.012, 120)
    if factor is not None:
        ret = ret + load * factor
    close = 100 * np.cumprod(1 + ret)
    opens = close / (1 + ret)
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, close) * 1.002,
                         "low": np.minimum(opens, close) * 0.998, "close": close,
                         "volume": 1e6}, index=idx)


def _ret(daily):
    return (daily["close"] / daily["open"] - 1).to_numpy()


def _i5(move: float, days: int = 5, freq: str = "5min") -> pd.DataFrame:
    """Flat sessions, then today drifting by ``move`` until noon."""
    out = []
    for d in pd.bdate_range(end=DAY, periods=days):
        idx = pd.date_range(f"{d:%Y-%m-%d} 09:30", f"{d:%Y-%m-%d} 15:55", freq=freq, tz=ET)
        path = 100 * (1 + (move if d == DAY else 0.0) * np.minimum(1, np.arange(1, len(idx) + 1) / 30))
        prev = np.r_[100.0, path[:-1]]
        out.append(pd.DataFrame({"open": prev, "high": np.maximum(prev, path) + .05,
                                 "low": np.minimum(prev, path) - .05, "close": path,
                                 "volume": 1000.0}, index=idx))
    return pd.concat(out)


BENCH = _daily(1)
STOCK = _daily(2, _ret(BENCH), 1.3)


def _read(move, clock="12:00", ticker="AMD", sign=1, bench=BENCH, stock=STOCK):
    return sectors.read(ticker, (_i5(0.0), stock), {"SOXX": (_i5(move), bench)}, _at(clock), sign)


# --- the sector read ------------------------------------------------------- #
def test_points_grow_with_the_sector_move_and_stop_at_eight():
    small, big, huge = (_read(m).points for m in (0.003, 0.008, 0.2))
    assert 0 < small < big < huge <= sectors.MAX_POINTS
    assert _read(-0.2).points == -huge
    assert _read(0.0).points == 0


def test_an_inverse_etf_gets_the_opposite_push():
    assert _read(0.01, sign=-1).points == -_read(0.01).points


def test_a_stock_the_sector_does_not_explain_gets_no_points():
    read = _read(0.02, stock=_daily(7))
    assert (read.points, read.reason) == (0.0, "uncoupled")


def test_the_stocks_own_weight_is_taken_out_of_its_benchmark():
    alone = sectors.read("AMD", (_i5(0.10), STOCK), {"SOXX": (_i5(0.089 * 0.10), BENCH)}, _at("12:00"))
    assert alone.move_pct == pytest.approx(0, abs=0.01) and abs(alone.points) < 0.1


def test_two_legs_average_as_returns():
    read = sectors.read("NBIS", (_i5(0.0), STOCK),
                        {"CRWV": (_i5(0.04), BENCH), "IREN": (_i5(-0.02), BENCH)}, _at("12:30"))
    assert read.move_pct == pytest.approx(1.0) and read.benchmark == "CRWV+IREN"


def test_missing_stale_and_unknown_read_zero_with_a_reason():
    assert sectors.read("AAPL", (None, None), {}, _at("12:00")).reason == "no_benchmark"
    assert sectors.read("AMD", (_i5(0.0), STOCK), {}, _at("12:00")).reason == "missing"
    old = _i5(0.01)
    old = old[old.index < _at("11:00")]
    assert sectors.read("AMD", (_i5(0.0), STOCK), {"SOXX": (old, BENCH)}, _at("12:00")).reason == "stale"
    assert _read(0.01, clock="09:32").reason == "too_early"
    assert _read(0.01, bench=BENCH.tail(30)).reason == "short_history"


def test_the_sector_read_ignores_every_bar_after_the_decision():
    i5 = _i5(0.01)
    later = i5.copy()
    later.loc[later.index >= _at("11:00"), ["open", "high", "low", "close"]] *= 3
    a, b = (sectors.read("AMD", (_i5(0.0), STOCK), {"SOXX": (f, BENCH)}, _at("11:00")) for f in (i5, later))
    assert a == b and a.points > 0


def test_live_read_follows_the_etf_link_and_never_raises(monkeypatch):
    frames = {"AMD": (_i5(0.0), STOCK), "SOXX": (_i5(0.01), BENCH)}
    monkeypatch.setattr(sectors, "_frames", lambda name, *a, **k: frames.get(name))
    monkeypatch.setattr(sectors, "underlying_of", lambda t, u: ("AMD", -1) if t == "AMDD" else (t, 1))
    assert sectors.live_read("AMDD", "u", _at("12:00")).points == -sectors.live_read(
        "AMD", "u", _at("12:00")).points < 0
    monkeypatch.setattr(sectors, "_frames", lambda *a, **k: 1 / 0)
    assert sectors.live_read("AMD", "u", _at("12:00")).reason == "error"


# --- score and size -------------------------------------------------------- #
@pytest.mark.parametrize("bot", scored_bots.BOTS)
def test_weak_is_skipped_medium_is_1000_strong_is_2000(bot):
    none = sectors.SectorRead()
    stakes = [scored_bots.judge(bot, s, none).stake
              for s in (bot.medium - 0.1, bot.medium, bot.strong - 0.1, bot.strong)]
    assert stakes == [None, 1000.0, 1000.0, 2000.0]


def test_the_sector_can_move_a_trade_one_tier_either_way():
    up, down = (scored_bots.judge(XFADE, 55, sectors.SectorRead(points=p)) for p in (8.0, -13.0))
    assert (up.tier, up.score) == ("strong", 63) and down.tier == "weak"


def test_conditions_leave_out_the_swing_plans_own_checks():
    def c(name, weight, ok, na=False):
        return {"name": name, "weight": weight, "ok": ok, "na": na}
    checks = [c("Trend strength (ADX/DMI)", 5, True), c("Bias", 6, False), c("RSI", 4, False, True),
              c("Reward ≥ risk", 12, False), c("Valid setup present", 15, False), c("Info", 0, False)]
    assert scored_bots.conditions_score(checks) == pytest.approx(100 * 5 / 13)
    assert scored_bots.conditions_score([]) is None


def test_plan_only_names_match_real_swing_checks():
    """A renamed swing check must not slip back into the entry score unnoticed."""
    names = {c.name for c in _plan().checks if c.weight}
    buy_side = [p for p in scored_bots.PLAN_ONLY if p != "Not fading"]      # the bearish wording
    assert all(any(n.startswith(p) for n in names) for p in buy_side), names


def _plan():
    from stockanalyzer.explain import UseCase
    from stockanalyzer.explain.swing import build_swing_plan
    from stockanalyzer.strategy import SwingPace
    rep = analyze_timeframe(STOCK)
    return build_swing_plan(rep, UseCase.BUY, SwingPace.FAST, all_reports={Timeframe.M6: rep},
                            context={"investor_pct": 60, "sentiment": 0.3})


def _frames_at(i5):
    i30 = i5.resample("30min").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                    "volume": "sum"}).dropna()
    return i5, i30, {Timeframe.M1: STOCK.tail(22), Timeframe.M6: STOCK, Timeframe.Y1: STOCK}


def test_conditions_ignore_every_bar_after_the_decision():
    """Including the rest of the forming 30-minute bar and of today's daily bar."""
    i5 = _i5(0.01)
    later = i5.copy()
    later.loc[later.index >= _at("11:10"), ["open", "high", "low", "close"]] *= 0.7
    a, b = (scored_bots.conditions_at(*_frames_at(f), _at("11:10")) for f in (i5, later))
    assert a is not None and a == b
    assert scored_bots.conditions_at(*_frames_at(later), _at("11:40")) != a


# --- live entry point ------------------------------------------------------ #
def _reports(i5):
    _, i30, daily = _frames_at(i5)
    frames = {Timeframe.D1: i5, Timeframe.D5: i30, **daily}
    return {tf: NS(df=f) for tf, f in frames.items()}


def test_live_verdict_matches_the_replays_score(owner):
    i5 = _i5(0.01)
    v = scored_bots.judge(XFADE, scored_bots.conditions_at(*_frames_at(i5), _at("11:10")),
                          sectors.SectorRead(reason="missing"))
    live = scored_bots.live_verdict(XFADE.base, "ZZZ", _reports(i5), owner, _at("11:10"))
    assert (live.score if live else None) == (v.score if v.stake else None)


def test_live_verdict_is_none_for_other_bots_open_twins_and_failures(owner, monkeypatch):
    monkeypatch.setattr(scored_bots, "conditions_at", lambda *a, **k: 90.0)
    ask = lambda base=XFADE.base, reports=None: scored_bots.live_verdict(  # noqa: E731
        base, "AMD", reports or _reports(_i5(0.0)), owner, _at("11:10"))
    assert ask().stake == 2000
    assert ask("sb-mkt") is None
    assert ask(reports={Timeframe.D1: None}) is None
    from stockanalyzer import bot_switches
    bot_switches.set_enabled(XFADE.name, False, user_id=owner)
    assert ask() is None


# --- worker ---------------------------------------------------------------- #
def _twin(bot, tier_score):
    return lambda base, *a, **k: (scored_bots.judge(bot, tier_score, sectors.SectorRead())
                                  if base == bot.base else None)


def _run_worker(owner, monkeypatch, verdict, price=50.0):
    import stockanalyzer.radar_worker as worker
    from tests.test_setup_bots import _done, _hist, _result, _sb_session
    monkeypatch.setattr(worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    monkeypatch.setattr(worker.scored_bots, "live_verdict", verdict)
    hist, asof = _hist(_sb_session()), _done("10:10").to_pydatetime()
    dec = SetupDecision(True, "t", "double_bottom", XFADE.base, entry=50.0, stop=1.0, target=99.0,
                        rr=1.0, filled_intrabar=True)
    monkeypatch.setattr(worker.setup_bots, "decisions", lambda _c, **_: [dec])
    result = _result(hist, asof)
    result.quote.price = price
    worker.run_setup_bots(owner, "SNXX", result, asof)
    worker.run_setup_bots(owner, "SNXX", result, asof)          # same signal, next scan
    return {r["trader"]: r for r in virtualbook.load(user_id=owner)}


def test_worker_opens_the_twin_beside_an_unchanged_original(owner, monkeypatch):
    rows = _run_worker(owner, monkeypatch, _twin(XFADE, 90))
    assert set(rows) == {XFADE.base, XFADE.name}
    a, b = rows[XFADE.base], rows[XFADE.name]
    assert (a["stake"], b["stake"]) == (1000, 2000)
    assert all(a[k] == b[k] for k in ("entry", "stop", "target", "managed", "horizon_days"))
    assert b["snapshot"]["entry_tier"] == "strong" and "entry_tier" not in a["snapshot"]


def test_a_weak_score_leaves_the_original_alone(owner, monkeypatch):
    rows = _run_worker(owner, monkeypatch, lambda *a, **k: None)
    assert set(rows) == {XFADE.base} and rows[XFADE.base]["stake"] == 1000


def test_the_score_never_changes_the_originals_row(owner, monkeypatch):
    from stockanalyzer.auth import AuthService
    other = AuthService().create_user("other", "correct horse battery staple").id
    weak = _run_worker(owner, monkeypatch, lambda *a, **k: None)[XFADE.base]
    strong = _run_worker(other, monkeypatch, _twin(XFADE, 90))[XFADE.base]
    assert {k for k in weak if weak[k] != strong[k]} <= {"id", "user_id"}


def test_a_quote_past_the_target_opens_neither(owner, monkeypatch):
    """The signal's own price is history: only the quote in hand can fill it."""
    assert _run_worker(owner, monkeypatch, _twin(XFADE, 90), price=99.5) == {}


@pytest.mark.parametrize("wall_clock", ["10:10", "16:30"])
def test_worker_opens_the_gap_twin_with_the_managed_exit(owner, monkeypatch, wall_clock):
    import stockanalyzer.radar_worker as worker
    from tests.test_replay_book import _gap
    monkeypatch.setattr(virtualbook, "time", NS(time=lambda: _at(wall_clock).timestamp(),
                                                strftime=time.strftime, localtime=time.localtime))
    monkeypatch.setattr(worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    monkeypatch.setattr(worker.orb, "gap_and_go_signal", lambda *a, **k: _gap(True))
    monkeypatch.setattr(worker.scored_bots, "live_verdict", _twin(GAP, 40))
    result = NS(reports=_reports(_i5(0.01)), quote=NS(price=104.0, prev_close=100.0))
    plan = NS(actionable=False, emerging=None)
    for _ in range(2):
        worker.run_automatic_bots(owner, "AMD", plan, result, object(), _at("10:10").to_pydatetime())
    rows = {r["trader"]: r for r in virtualbook.load(user_id=owner)}
    assert set(rows) == {GAP.base, GAP.name}
    assert rows[GAP.name]["stake"] == 1000 and rows[GAP.name]["managed"] == rows[GAP.base]["managed"]
    assert {r["opened_ts"] for r in rows.values()} == {_at("10:10").timestamp()}


# --- replay ---------------------------------------------------------------- #
def _verdict(bot, score):
    return (scored_bots.judge(bot, score, sectors.SectorRead()),)


def test_replay_opens_both_twins_at_their_stake(tmp_path):
    gap = replace(_bar(0, gap_fired=True), scored=_verdict(GAP, 90))
    replay.apply_bar(_session([gap, _bar(1)]), 1, _ALL_BOTS, _db(tmp_path))
    assert {r["trader"]: r["stake"] for r in replay.load_book(_db(tmp_path))} == {
        GAP.base: 1000, GAP.name: 2000}
    dbl = replace(_with_setup(_bar(0, low=102.0), stop=102.5, intrabar=True), scored=_verdict(XFADE, 50))
    replay.apply_setups(_session([dbl, _bar(1, low=102)]), 1, {**_NO_BOTS, "setups": True}, _db(tmp_path, 2))
    rows = {r["trader"]: r for r in replay.load_book(_db(tmp_path, 2))}
    assert rows[XFADE.name]["stake"] == 1000
    assert {r["close_reason"] for r in rows.values()} == {"stop_hit"}


def test_replay_skips_a_weak_twin_and_the_scan_lists_only_real_entries(tmp_path):
    from stockanalyzer import replay_scan
    weak, strong = (replace(_bar(0, gap_fired=True), scored=_verdict(GAP, s)) for s in (0, 90))
    replay.apply_bar(_session([weak, _bar(1)]), 1, _ALL_BOTS, _db(tmp_path))
    assert [r["trader"] for r in replay.load_book(_db(tmp_path))] == [GAP.base]
    assert [b for _, b, _ in replay_scan.bar_signals(weak)] == [GAP.base]
    assert ("orb", GAP.name, 104.0) in replay_scan.bar_signals(strong)


def test_replay_scores_a_fill_inside_a_bar_from_before_that_bar(monkeypatch):
    seen = {}
    monkeypatch.setattr(scored_bots, "conditions_at", lambda i5, i30, d, decided: seen.setdefault("c", decided) and 50)
    monkeypatch.setattr(sectors, "read", lambda t, s, legs, decided: sectors.SectorRead())
    bar = _with_setup(_bar(3), intrabar=True)
    assert scored_bots.replay_verdicts(bar, "AMD", None, None, {}, None)[0].bot is XFADE
    assert seen["c"] == bar.t
    seen.clear()
    scored_bots.replay_verdicts(_bar(3, gap_fired=True), "AMD", None, None, {}, None)
    assert seen["c"] == bar.t + setup_bots.BAR


def test_twins_are_registered_and_copy_live_bots():
    assert XFADE.base in setup_bots.LIVE_VARIANTS and GAP.base in dict(replay.GAP_BOTS)
    assert {b.name for b in scored_bots.BOTS} <= set(virtualbook.TRADER_RULES)
