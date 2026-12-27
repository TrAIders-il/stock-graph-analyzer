"""``bot-gap-lock``: Gap-and-Go's entry with the stop moved under each broken
resistance. The worked case is ANTC 2026-12-24, the trade the rule came from."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pandas as pd
import pytest

from stockanalyzer import manage, replay, virtualbook
from stockanalyzer.data.schema import Timeframe
from stockanalyzer.setups import orb

ET = "America/New_York"
ENTRY, STOP, TARGET = 58.2633, 54.7352, 65.3195

# ANTC 2026-12-24, 09:30 to 11:25: (open, high, low, close)
_ANTC = [
    (54.79, 58.263, 54.79, 57.58), (57.589, 57.76, 55.75, 55.75), (55.71, 57.05, 55.71, 56.88),
    (56.79, 57.51, 56.79, 57.40), (57.73, 57.73, 56.65, 56.65), (56.88, 56.88, 56.46, 56.716),
    (56.76, 57.50, 56.76, 57.415), (57.31, 57.368, 57.31, 57.368), (57.61, 57.85, 57.61, 57.81),
    (57.52, 57.73, 57.43, 57.47), (57.487, 58.23, 57.42, 58.23), (58.10, 58.84, 57.77, 57.77),
    (58.06, 58.16, 58.06, 58.16), (58.37, 58.41, 58.16, 58.16), (57.805, 57.84, 57.603, 57.84),
    (57.66, 57.80, 57.61, 57.80), (58.085, 58.20, 58.085, 58.20), (58.48, 58.54, 58.00, 58.00),
    (58.28, 58.50, 58.245, 58.50), (58.425, 58.425, 58.425, 58.425), (59.12, 59.48, 59.12, 59.48),
    (59.51, 59.51, 58.95, 59.20), (59.18, 59.18, 58.73, 58.73), (59.10, 59.10, 58.57, 58.57)]


def _antc():
    idx = pd.date_range("2026-12-24 09:30", periods=len(_ANTC), freq="5min", tz=ET)
    return pd.DataFrame(_ANTC, columns=["open", "high", "low", "close"], index=idx).assign(volume=1e3)


def _at(clock):
    return pd.Timestamp(f"2026-12-24 {clock}", tz=ET).timestamp()


def _stop(bars, entry=ENTRY, cur=STOP):
    return orb.trail_stop(entry, STOP, cur, bars, bars)


def test_antc_locks_a_covered_win_when_the_swing_high_breaks():
    s = _antc()
    assert _stop(s.loc[:"2026-12-24 11:05"]) is None        # nothing above cost is broken yet
    new, why = _stop(s.loc[:"2026-12-24 11:10"])            # 59.48 closes over 58.84
    assert new == pytest.approx(58.84 * 0.997, abs=1e-4) and "58.84" in why
    assert new > orb.covered_price(ENTRY)
    assert _stop(s, cur=new) is None                        # never moves down


def test_a_moved_stop_is_never_under_the_trades_cost():
    s = _antc().loc[:"2026-12-24 11:10"]
    entry = 58.70                                           # 58.84 - 0.3% would be a loss
    new, _ = _stop(s, entry=entry)
    assert new == pytest.approx(orb.covered_price(entry), abs=1e-4)
    assert (new - entry) / entry * 1000 >= 5                # pays the $5 round trip


def test_a_break_that_does_not_cover_the_cost_moves_nothing():
    assert _stop(_antc().loc[:"2026-12-24 11:10"], entry=59.30) is None


def test_the_bar_before_the_fill_cannot_move_the_stop():
    s = _antc().loc[:"2026-12-24 11:10"]
    assert orb.trail_stop(ENTRY, STOP, STOP, s.iloc[-1:], s) is None


def test_the_book_locks_the_antc_trade_and_the_managed_bot_keeps_its_rules(owner):
    snap = {"setup": "gap_and_go_orb"}
    for trader in ("bot-gap-mgd", "bot-gap-lock"):
        assert virtualbook.open_position(
            ticker="ANTC", trader=trader, entry=ENTRY, stop=STOP, target=TARGET, managed=True,
            init_stop=STOP, horizon_days=1, now=_at("10:26"), snapshot=snap, user_id=owner)
    reports = {Timeframe.D1: NS(df=_antc())}

    def book():
        return {r["trader"]: r for r in virtualbook.load(user_id=owner)}

    # 11:14: the 11:10 bar is still forming, so its break does not count yet
    virtualbook.manage("ANTC", 59.4, reports, None, now=_at("11:14"), user_id=owner)
    assert book()["bot-gap-lock"]["stop"] == pytest.approx(STOP, abs=1e-3)
    virtualbook.manage("ANTC", 59.5, reports, None, now=_at("11:15"), user_id=owner)
    rows = book()
    assert rows["bot-gap-lock"]["stop"] == pytest.approx(58.6635, abs=1e-3)
    assert rows["bot-gap-mgd"]["stop"] == pytest.approx(STOP, abs=1e-3)
    virtualbook.mark("ANTC", 58.60, now=_at("11:26"), user_id=owner)
    row = book()["bot-gap-lock"]
    assert row["close_reason"] == "stop_hit" and row["pnl_usd"] > 0      # after the fee


def test_only_the_lock_bot_takes_the_new_exit():
    assert manage.setup_trail_config("bot-gap-lock") == (orb, orb.GAP_LOCK)
    assert manage.setup_trail_config("bot-gap-mgd") is None
    assert manage.setup_trail_config("bot-gap-score") is None
    assert dict(replay.GAP_BOTS)["bot-gap-lock"] is True


@pytest.mark.parametrize("off, twin", [("bot-gap-lock", True), ("bot-gap-mgd", False)])
def test_the_scored_twin_still_follows_the_managed_bot_alone(owner, monkeypatch, off, twin):
    from stockanalyzer import radar_worker as worker
    from tests.test_replay_book import _gap
    monkeypatch.setattr(worker.orb, "gap_and_go_signal", lambda *a, **k: _gap(True))
    monkeypatch.setattr(worker, "_price_of", lambda r: 100.0)
    monkeypatch.setattr(worker.market_session, "market_phase", lambda *a: "regular")
    monkeypatch.setattr(worker, "_open_position",
                        lambda user, **kw: None if kw["trader"] == off else kw)
    asked = []
    monkeypatch.setattr(worker.scored_bots, "live_verdict", lambda *a: asked.append(a[0]))
    opened = worker.run_automatic_bots(owner, "AMD", NS(actionable=False),
                                       NS(reports={Timeframe.D1: NS(df=_antc())}), {}, None)
    assert len(opened) == 1 and bool(asked) is twin
