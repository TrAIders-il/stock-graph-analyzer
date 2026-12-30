"""Shadow experiments (``algolab/shadows.py``) and the reachability of the swing bots.

A shadow must differ from its parent by one rule, read nothing late, trade nothing live, and
keep every refused or skipped trade in sight. Synthetic bars and the frozen daily fixtures
only: no network, no history file."""
from __future__ import annotations

import ast
import datetime as dt
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algolab import shadows
from algolab.shadows import SHADOWS, Read, Shadow, Swing, play
from scripts import algo_probe
from stockanalyzer import costs, replay, scored_bots, setup_bots, traders, virtualbook
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.etf_links import EtfLink
from stockanalyzer.explain import swing
from stockanalyzer.explain.usecase import UseCase
from stockanalyzer.setups import SETUPS, orb, reversal
from stockanalyzer.strategy import SwingPace
from stockanalyzer.verdict.aggregate import build_verdict
from tests.test_replay import _DAY, _history
from tests.test_replay_book import _bar, _session

ROOT = Path(__file__).resolve().parents[1]
BY_NAME = {s.name: s for s in SHADOWS}
NEAR_MISS = BY_NAME["shadow-swing-near-miss"]
CLOCK_VOLUME = BY_NAME["shadow-gap-clock-volume"]


# ── the registry ───────────────────────────────────────────────────────────── #

def test_every_shadow_names_its_live_parent_its_change_and_its_date():
    assert len(BY_NAME) == len(SHADOWS)
    live = {t.name for t in traders.registry() if t.live}
    for s in SHADOWS:
        assert s.parent in live and s.change and s.family in ("gap", "reversal", "swing")
        assert dt.date.fromisoformat(s.since) >= dt.date(2026, 12, 29)


def test_no_shadow_can_trade_or_join_a_default_total():
    traded = (set(virtualbook.TRADER_RULES) | set(setup_bots.LIVE_VARIANTS)
              | {c.name for m in SETUPS.values() for c in m.VARIANTS}
              | {c.name for c in (*reversal.REVERSAL_VARIANTS, *reversal.REVERSAL_CANDIDATES)}
              | {b.name for b in scored_bots.BOTS} | {n for n, _ in replay.SWING_BOTS + replay.GAP_BOTS})
    assert not traded & set(BY_NAME)
    for path in (*(ROOT / "stockanalyzer").rglob("*.py"), *ROOT.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert "algolab" not in (node.module or ""), path
            if isinstance(node, ast.Import):
                assert not any("algolab" in a.name for a in node.names), path


# ── is a swing bot reachable? the real plan builder, to the order ──────────── #

@pytest.fixture(scope="module")
def plans():
    """{(ticker, bars before the end, pace): (reports, plan)} from the frozen daily fixtures."""
    out = {}
    for ticker, df in algo_probe._frames(ROOT).items():
        for back in algo_probe._OFFSETS:
            t = len(df) - 1 - back
            if t < 60:
                continue
            reports = algo_probe._as_of(df, t)
            context = {"investor_pct": round((build_verdict(reports).score + 1) / 2 * 100)}
            for pace in (SwingPace.FAST, SwingPace.STANDARD):
                out[ticker, back, pace] = reports, swing.build_swing_plan(
                    reports[Timeframe.M1], UseCase.BUY, pace, all_reports=reports, context=context)
    return out


def test_a_go_is_exactly_a_plan_without_a_veto(plans):
    assert len(plans) > 100 and any(p.go for _, p in plans.values())
    named = swing.HARD_VETOES | swing.SOFT_VETOES
    assert not swing.HARD_VETOES & swing.SOFT_VETOES
    for key, (_, plan) in plans.items():
        assert plan.go == (not plan.vetoes), key
        assert set(plan.vetoes) <= named, key


def test_no_built_plan_can_arm_bot_70(plans, monkeypatch):
    """bot-70 asks for an immediate, actionable plan that is not a GO. The builder calls an
    immediate plan actionable only when it IS a GO, so the bot cannot trade. It stays as it
    is, frozen: this states the fact, and a change that makes it reachable must be deliberate."""
    monkeypatch.setattr(algo_probe, "_LIVE_BOTS", algo_probe._live_bots(ROOT))    # app.py's rules
    immediate = [p for _, p in plans.values() if p.kind == "immediate" and not p.go]
    assert immediate and not any(p.actionable for p in immediate)
    assert any(p.score >= 70 for p in immediate)            # not for want of a high score
    armed = [name for _, p in plans.values() for name in algo_probe._armed(p)]
    assert "bot-GO" in armed and "bot-70" not in armed


def _as_bar(reports, plan):
    """The plan through the replay's own bar builder, at 10:00 on the fixture session."""
    d1 = reports[Timeframe.M1]
    price = float(d1.df["close"].iloc[-1])
    bar = replay.live_bar({**reports, Timeframe.D1: d1}, price,
                          pd.Timestamp("2026-06-18 10:00", tz="America/New_York"), None, None, plan)
    return replace(bar, d1=None)


def test_a_near_miss_goes_from_the_real_plan_builder_to_a_booked_trade(plans, tmp_path):
    fired = {}
    for key, (reports, plan) in plans.items():
        bar = _as_bar(reports, plan)
        dec = NEAR_MISS.read(Read(bar, reports, None, None, None))
        assert dec.fired == (plan.kind == "immediate" and not plan.go and plan.score >= 70
                             and set(plan.vetoes) <= swing.SOFT_VETOES), key
        if dec.fired:
            fired[key] = bar, dec
    assert fired
    booked = 0
    for n, (bar, dec) in enumerate(fired.values()):
        after = replace(bar, i=1, t=bar.t + pd.Timedelta(minutes=5), epoch=bar.epoch + 300,
                        open=bar.close, high=bar.close, low=bar.close)
        sess = _session([replace(bar, i=0), after])
        db = tmp_path / f"{n}.db"
        out = play(sess, NEAR_MISS, [dec, Swing(False, "")], db)
        rows = replay.load_book(db)
        assert bool(rows) != bool(out["refused"])           # booked, or refused with its reason
        for row in rows:
            assert (row["status"], row["entry"]) == ("open", round(after.open, 4))
            assert (row["init_stop"], row["target"]) == (bar.stop, bar.target)
        booked += len(rows)
    assert booked


@pytest.mark.parametrize("veto", sorted(swing.HARD_VETOES))
def test_one_hard_veto_always_blocks(veto):
    bar = replace(_bar(0, score=100), vetoes=("volume", veto))
    assert not NEAR_MISS.read(Read(bar, {}, None, None, None)).fired


@pytest.mark.parametrize("change,fires", [
    ({}, True), ({"score": 69}, False), ({"go": True, "vetoes": ()}, False),
    ({"extended": True}, False), ({"vetoes": ()}, False)])
def test_a_near_miss_needs_the_score_and_only_soft_gates(change, fires):
    bar = replace(_bar(0, score=70), **{"vetoes": ("volume", "R:R"), **change})
    assert NEAR_MISS.read(Read(bar, {}, None, None, None)).fired is fires


# ── the changed rules ──────────────────────────────────────────────────────── #

def _volume_days(today: float, other: float = 1000.0, sessions: int = 20) -> pd.DataFrame:
    """09:50 prints of ``other`` shares on earlier days and ``today`` on the last one."""
    days = pd.bdate_range(end="2026-06-18", periods=sessions + 1)
    idx = pd.DatetimeIndex([d + pd.Timedelta(hours=9, minutes=50) for d in days]).tz_localize(
        "America/New_York")
    return pd.DataFrame({"volume": [other] * sessions + [today]}, index=idx)


@pytest.mark.parametrize("history,fires,said", [
    (_volume_days(1600), True, ""), (_volume_days(1400), False, "1.4x the volume of this clock"),
    (_volume_days(1600, sessions=3), True, "too short to judge")])
def test_only_the_volume_gauge_of_the_gap_bot_changes(history, fires, said):
    orange = orb.OpeningRange(day="2026-06-18", open=103.0, high=103.6, low=102.8,
                              gap_pct=0.03, gap_up=True)
    bar = _bar(1, close=104.0)
    parent = orb.gap_and_go_signal(orange, None, 104.0, bar.decision_at)
    dec = CLOCK_VOLUME.read(Read(bar, {}, history, orange, 100.0))
    assert parent.fired and dec.fired is fires and said in dec.reason
    assert (dec.entry, dec.stop, dec.target) == (parent.entry, parent.stop, parent.target)
    below = CLOCK_VOLUME.read(Read(_bar(1, close=103.0), {}, history, orange, 100.0))
    assert not below.fired                                   # every other gate still stands


@pytest.fixture(scope="module")
def day():
    """The synthetic gap day with a pre-market that traded far below and above the session."""
    hist = _history()
    pre = pd.date_range(f"{_DAY:%Y-%m-%d} 08:00", periods=6, freq="5min", tz="America/New_York")
    early = pd.DataFrame({"open": 95.0, "high": 120.0, "low": 90.0, "close": 95.0,
                          "volume": 5000.0}, index=pre)
    i5 = pd.concat([hist["i5"], early]).sort_index()
    return {**hist, "i5": i5, "prev_close": {_DAY: hist["prev_close"]}}


def test_a_shadow_reads_nothing_later_than_its_bar(day):
    clocks = []

    def read(r: Read) -> Swing:
        clocks.append(r.bar.clock)
        assert r.i5.index[-1] == r.bar.t
        assert r.reports[Timeframe.D1].df.index[-1] == r.bar.t
        return Swing(False, "")
    shadows.run_day(day, "TEST", _DAY, [Shadow("probe", "bot-70", "swing", "none", "2026-12-29", read)])
    assert len(clocks) == 37 and clocks == sorted(clocks)


def test_the_regular_card_leaves_the_premarket_out(day, monkeypatch):
    cards = {"parent": [], "shadow": []}
    real = reversal.reversal_signal

    def signal(card, *args):
        cards["shadow"].append(card)
        return real(card, *args)
    twin = BY_NAME["shadow-rev-strong-regular"]

    def read(r: Read):
        cards["parent"].append(r.bar.card)
        monkeypatch.setattr(reversal, "reversal_signal", signal)
        try:
            return twin.read(r)
        finally:
            monkeypatch.setattr(reversal, "reversal_signal", real)
    shadows.run_day(day, "TEST", _DAY, [replace(twin, read=read)])
    assert cards["parent"] and all(c.session_low == 90 and c.session_high == 120 for c in cards["parent"])
    assert all(c.regular_only and c.session_low > 100 and c.session_high < 110 for c in cards["shadow"])
    assert all(c.premarket_low == 90 for c in cards["shadow"])


def test_the_volatility_stop_is_the_only_change_from_its_parent():
    parent = next(c for c in reversal.REVERSAL_VARIANTS if c.name == "rev-strong-touch")
    cfg = shadows._reversal("rev-strong-touch", stop_mode="vol").__closure__[0].cell_contents
    assert cfg == replace(parent, stop_mode="vol")


# ── both sides through one engine ──────────────────────────────────────────── #

GO, NO = Swing(True, "x"), Swing(False, "")


def _at(i: int, day="2026-06-18", start="09:45", **kw) -> replay.ReplayBar:
    t = pd.Timestamp(f"{day} {start}", tz="America/New_York") + pd.Timedelta(minutes=5 * i)
    return replace(_bar(0, **kw), i=i, t=t, epoch=t.timestamp())


def test_a_signal_fills_at_the_next_open_and_pays_the_books_costs(tmp_path):
    bars = [_at(0), replace(_at(1), open=103.5), replace(_at(2, high=108.5), open=104.0)]
    out = play(_session(bars), NEAR_MISS, [GO, NO, NO], tmp_path / "a.db")
    [row] = replay.load_book(tmp_path / "a.db")
    trade = shadows._trade(row, "x", "shadow")
    assert (trade["in"], trade["entry"], trade["exit"], trade["why"]) == ("09:50", 103.5, 108.0, "target_hit")
    assert trade["net_usd"] == pytest.approx(costs.simulated_net(103.5, 108.0, row["shares"]))
    assert out == {"signals": ["09:45"], "refused": [], "ambiguous": 0}


@pytest.mark.parametrize("bars,decisions,reason", [
    ([_at(0), replace(_at(1), open=107.9)], [GO, NO], "under the $10.00 minimum"),
    ([_at(0), replace(_at(1), open=101.0)], [GO, NO], "invalid long geometry"),
    ([_at(0), _at(3)], [GO, NO], "never printed"),
    ([_at(0), _at(1)], [NO, GO], "no later print")])
def test_a_signal_that_opens_nothing_keeps_its_reason(bars, decisions, reason, tmp_path):
    out = play(_session(bars), NEAR_MISS, decisions, tmp_path / "a.db")
    assert len(out["signals"]) == 1 and reason in out["refused"][0]["reason"]
    assert not (tmp_path / "a.db").exists() or replay.load_book(tmp_path / "a.db") == []


def _swing_days(*sessions) -> list[dict]:
    """``run_day``-shaped results: (day, bars, decisions) for both sides of the near miss."""
    return [{"rows": [], "trades": [], "swing": [
        ("shadow-swing-near-miss", side, replace(_session(bars), day=pd.Timestamp(day)),
         decisions if side == "shadow" else [NO] * len(bars)) for side in ("parent", "shadow")]}
        for day, bars, decisions in sessions]


def test_a_swing_position_outlives_the_day_and_a_gap_fills_at_the_open(tmp_path):
    first = ("2026-06-17", [_at(0, "2026-06-17", "15:45"), _at(1, "2026-06-17", "15:45"),
                            _at(2, "2026-06-17", "15:45")], [GO, NO, NO])
    gap = ("2026-06-18", [replace(_at(0, start="09:30"), open=99.0, low=98.0), _at(1, start="09:30")],
           [NO, NO])
    out = shadows.merge(_swing_days(gap, first))             # order of arrival does not matter
    [trade] = out["trades"]
    assert (trade["side"], trade["day"], trade["exit"], trade["why"]) == (
        "shadow", "2026-06-17", 99.0, "stop_hit")            # stop 102, opened at 99
    assert trade["net_r"] < -2
    [held] = shadows.merge(_swing_days(first))["trades"]
    assert held["why"] == "open" and held["net_usd"] is None  # unknown exit, not an invented one


# ── one account, and an honest report ──────────────────────────────────────── #

def _t(ticker, in_ts, out_ts, day="2026-12-10", side="shadow", net=10.0, stake=1000.0):
    return {"shadow": "shadow-swing-near-miss", "side": side, "ticker": ticker, "day": day,
            "in_ts": in_ts, "out_ts": out_ts, "stake": stake, "net_usd": net,
            "net_r": None if net is None else net / 20}


def test_one_account_holds_one_side_of_an_underlying_and_its_own_cash():
    links = [EtfLink("SNXX", "SNDK", 2), EtfLink("SNDQ", "SNDK", -2)]
    trades = [_t("SNDQ", 2, 9), _t("SNXX", 1, 5), _t("SNDQ", 5, 9), _t("NBIZ", 5, None)]
    shadows.portfolio(trades, links)
    assert [t["refused"] for t in trades] == ["opposite with SNXX", "", "", ""]
    many = [_t(f"T{n}", n, None) for n in range(12)]
    shadows.portfolio(many, [])
    assert [bool(t["refused"]) for t in many] == [False] * 10 + [True] * 2
    assert many[-1]["refused"] == "no cash left"


def _rows(days, signals=()):
    return [{"shadow": "shadow-swing-near-miss", "side": side, "ticker": "X", "day": d, "bars": 78,
             "complete": True, "signals": list(signals), "refused": [], "ambiguous": 0}
            for d in days for side in ("parent", "shadow")]


def test_quiet_days_skipped_and_added_trades_stay_in_the_comparison():
    days = ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]
    trades = [_t("X", 1, 2, days[0], "parent", -20.0), _t("X", 3, 4, days[1], "parent", 15.0),
              _t("X", 3, 4, days[1], "shadow", 15.0), _t("X", 5, 6, days[2], "shadow", -30.0),
              _t("X", 7, None, days[2], "shadow", None, 500.0)]
    [x] = shadows.summarize([{"rows": _rows(days), "trades": trades}], [], [NEAR_MISS])
    assert (x["dates"], x["changed_dates"], x["delta_usd"], x["delta_no_best"]) == (4, 2, -10.0, -30.0)
    assert [t["net_usd"] for t in x["skipped"]] == [-20.0]
    assert x["parent_side"]["by_day"] == dict(zip(days, (-20.0, 15.0, 0.0, 0.0)))
    b = x["shadow_side"]
    assert (b["trades"], b["wins"], b["net_usd"], b["unresolved"], b["drawdown"], b["worst_day"]) == (
        2, 1, -15.0, 1, 30.0, -30.0)
    text = shadows.render([x], {"tickers": ["X"], "from": days[0], "to": days[-1], "engine": "e"})
    assert "confirms nothing" in text and "Exit unknown: 0 → 1" in text


def test_a_known_sample_never_confirms_and_a_short_one_keeps_collecting():
    known = [f"{d:%Y-%m-%d}" for d in pd.bdate_range(end="2026-12-28", periods=60)]
    later = [f"{d:%Y-%m-%d}" for d in pd.bdate_range("2026-12-29", periods=60)]
    noise = np.random.default_rng(1).normal(20, 5, 120)       # an edge nobody could miss
    trades = [_t("X", n, n + .5, d, net=float(noise[n])) for n, d in enumerate(known + later)]

    def reading(days):
        out = shadows.summarize([{"rows": _rows(days), "trades": [t for t in trades if t["day"] in days]}],
                                [], [NEAR_MISS])
        return {x["sample"]: x["reading"] for x in out}
    both = reading(known + later)
    assert "confirms nothing" in both["known"] and "review, not a release" in both["prospective"]
    assert reading(later[:10]) == {"prospective": "collecting: 10 of 30 changed dates"}


def test_overnight_mark_and_exit_across_sample_boundary():
    days = ["2026-12-28", "2026-12-29", "2026-12-30"]
    rows = _rows(days)
    for row in rows:
        row["mark"] = 98 if row["day"] == days[0] else 101
    trade = _t("X", 1, pd.Timestamp("2026-12-30 15:00", tz="America/New_York").timestamp(),
               days[0], net=34)
    trade.update(entry=100, shares=10, fee_usd=5, drag_per_share=.1)
    known, future = shadows.summarize([dict(rows=rows, trades=[trade])], [], [NEAR_MISS])
    assert known["delta_usd"] == -23
    assert future["shadow_side"]["by_day"] == {days[1]: 30, days[2]: 27}
    assert future["delta_usd"] + known["delta_usd"] == 34
    trade.update(net_usd=None, out_ts=None)
    known, future = shadows.summarize([dict(rows=rows, trades=[trade])], [], [NEAR_MISS])
    assert known["delta_usd"] == -23 and future["delta_usd"] == 30
    rows[0]["mark"] = rows[1]["mark"] = None
    assert "withheld" in shadows.summarize([dict(rows=rows, trades=[trade])], [], [NEAR_MISS])[0]["reading"]


def test_constant_deltas_and_family_adjustment():
    assert shadows._paired_blocks([2] * 30) == ([2, 2], None)
    rows = [dict(p=p, delta_usd=20, delta_no_best=15) for p in (.001, .012, .02, .04, .08)]
    shadows._adjust_family(rows, 5)
    assert [r["holm_p"] for r in rows] == pytest.approx([.005, .048, .06, .08, .08])
