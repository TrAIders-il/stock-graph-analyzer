"""``bot-gap-lock``: Gap-and-Go's entry with its own exit: the opening-range
stop until a break of resistance has held, then a trail on VWAP. The worked case is ANTC 2026-12-24, the trade the rule came from."""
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


def _stop(bars, cur=STOP, fill=11):
    """The stop after ``bars`` for the trade filled on bar ``fill`` (10:25)."""
    return orb.trail_stop(ENTRY, STOP, cur, bars.iloc[fill - 1:], bars)


def _upto(clock):
    return _antc().loc[:f"2026-12-24 {clock}"]


def test_the_stop_waits_until_the_break_has_held_for_two_closes():
    assert _stop(_upto("11:00")) is None           # first close over the 58.41 swing high
    assert _stop(_upto("11:20")) is None           # secured at 11:05, no half hour since


def test_a_secured_break_moves_the_stop_to_vwap_on_the_half_hour():
    s = _upto("11:20")
    s.loc[pd.Timestamp("2026-12-24 11:25", tz=ET)] = [59.0, 59.1, 58.9, 59.0, 1e3]
    new, why = _stop(s)
    assert new == pytest.approx(orb.session_vwap(s).iloc[-1], abs=1e-4) and "VWAP" in why
    assert STOP < new < 58.84 * 0.997              # room: well under the broken resistance
    assert _stop(s, cur=new) is None               # never moves down


def test_one_close_over_the_level_is_not_a_secured_break():
    s = _upto("11:25")
    for clock in ("11:05", "11:15", "11:20"):      # every other close falls back under 58.41
        s.loc[pd.Timestamp(f"2026-12-24 {clock}", tz=ET), "close"] = 58.30
    assert _stop(s) is None


def test_closes_before_the_fill_do_not_count():
    s = _upto("11:25")
    assert _stop(s, fill=22) is None               # filled on 11:20: one close since


def test_a_stop_is_never_set_above_the_last_price():
    s = _upto("11:25")
    s.loc[pd.Timestamp("2026-12-24 11:30", tz=ET)] = [57.0, 57.1, 56.0, 56.1, 1e3]
    assert _stop(s) is None


def test_the_book_trails_the_lock_bot_and_the_managed_bot_keeps_its_rules(owner):
    for trader in ("bot-gap-mgd", "bot-gap-lock"):
        assert virtualbook.open_position(
            ticker="ANTC", trader=trader, entry=ENTRY, stop=STOP, target=TARGET, managed=True,
            init_stop=STOP, horizon_days=1, now=_at("10:26"),
            snapshot={"setup": "gap_and_go_orb"}, user_id=owner)
    reports = {Timeframe.D1: NS(df=_antc())}

    def book():
        return {r["trader"]: r for r in virtualbook.load(user_id=owner)}

    # 11:29: the 11:25 bar is still forming
    virtualbook.manage("ANTC", 58.6, reports, None, now=_at("11:29"), user_id=owner)
    assert book()["bot-gap-lock"]["stop"] == pytest.approx(STOP, abs=1e-3)
    virtualbook.manage("ANTC", 58.57, reports, None, now=_at("11:30"), user_id=owner)
    rows, vwap = book(), orb.session_vwap(_antc()).iloc[-1]
    assert rows["bot-gap-lock"]["stop"] == pytest.approx(vwap, abs=1e-3)
    assert rows["bot-gap-mgd"]["stop"] == pytest.approx(STOP, abs=1e-3)
    virtualbook.mark("ANTC", vwap - 0.05, now=_at("11:45"), user_id=owner)
    assert book()["bot-gap-lock"]["close_reason"] == "stop_hit"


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
