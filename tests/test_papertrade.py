"""Paper-trade journal: recording, conservative outcome judging, report card."""
from __future__ import annotations

import time

import pandas as pd

from stockanalyzer.papertrade import (
    evaluate_all,
    judge_outcome,
    load,
    recent_duplicate,
    record,
    summarize,
)


# --- judge_outcome (pure) ----------------------------------------------------
def test_target_hit():
    bars = [(100.0, 101.0, 99.5, 100.5), (100.5, 104.2, 100.0, 104.0)]   # 2nd bar tags the target
    status, res = judge_outcome(bars, entry=100.0, stop=98.0, target=104.0)
    assert status == "target_hit" and res == 4.0


def test_stop_hit():
    bars = [(100.0, 100.5, 97.5, 98.0)]
    status, res = judge_outcome(bars, entry=100.0, stop=98.0, target=104.0)
    assert status == "stop_hit" and res == -2.0


def test_same_bar_touch_counts_stop_first():
    bars = [(100.0, 105.0, 97.0, 101.0)]                   # touched both — conservative
    status, res = judge_outcome(bars, entry=100.0, stop=98.0, target=104.0)
    assert status == "stop_hit"


def test_expired_marks_to_market():
    bars = [(100.0, 101.0, 99.0, 100.5)] * 3               # 3 quiet days = horizon
    status, res = judge_outcome(bars, entry=100.0, stop=98.0, target=104.0,
                                horizon_days=3)
    assert status == "expired" and res == 0.5


def test_open_when_not_enough_bars():
    bars = [(100.0, 101.0, 99.0, 100.8)]
    status, res = judge_outcome(bars, entry=100.0, stop=98.0, target=104.0)
    assert status == "open" and res == 0.8


def test_breakout_not_triggered():
    bars = [(100.0, 101.0, 99.0, 100.0)] * 3               # never crosses 102
    status, res = judge_outcome(bars, entry=102.1, stop=100.0, target=106.0,
                                trigger=102.0, horizon_days=3)
    assert status == "not_triggered" and res == 0.0


def test_breakout_triggered_then_target():
    bars = [(100.0, 101.0, 99.0, 100.0),       # waiting
            (100.6, 102.5, 100.5, 102.2),      # CLOSE clears the 102 trigger → fill at 102.2
            (102.4, 106.5, 102.0, 106.0)]      # target 106 tagged
    status, res = judge_outcome(bars, entry=102.1, stop=100.0, target=106.0,
                                trigger=102.0, horizon_days=3)
    assert status == "target_hit"
    assert res == round((106.0 / 102.2 - 1) * 100, 2)   # measured from the fill close


def test_breakout_wick_through_trigger_does_not_fill():
    # Highs pierce the trigger but no CLOSE confirms → never filled.
    bars = [(100.0, 102.6, 99.0, 100.0),
            (100.0, 102.8, 100.0, 101.0),
            (101.0, 102.5, 99.5, 100.2)]
    status, res = judge_outcome(bars, entry=102.1, stop=100.0, target=106.0,
                                trigger=102.0, horizon_days=3)
    assert status == "not_triggered" and res == 0.0


def test_the_open_comes_first():
    # The next day never traded above 88: a $95 stop sold at the open, not at 95.
    assert judge_outcome([(87.0, 88.0, 85.0, 86.0)], 100.0, 95.0, 110.0) == ("stop_hit", -13.0)
    # Opened past the target, then fell through the stop: the target order was already filled.
    assert judge_outcome([(112.0, 113.0, 90.0, 91.0)], 100.0, 95.0, 110.0) == ("target_hit", 10.0)


def test_a_fill_past_its_own_level_is_not_a_trade():
    wait = [(104.0, 109.0, 103.0, 108.0), (108.0, 109.0, 104.0, 105.0)]
    assert judge_outcome(wait, 102.0, 98.0, 105.0, trigger=102.0) == ("invalid_fill", 0.0)
    assert judge_outcome(wait, 102.0, 98.0, 112.0, trigger=102.0)[0] == "open"
    assert judge_outcome([], 100.0, 101.0, 105.0) == ("invalid_fill", 0.0)      # stop above entry


def test_a_wait_can_be_longer_than_the_trade():
    bars = [(100.0, 101.0, 99.0, 100.0)] * 3 + [(101.0, 103.0, 100.5, 102.5)]
    assert judge_outcome(bars, 102.1, 100.0, 106.0, 102.0, 3)[0] == "not_triggered"
    assert judge_outcome(bars, 102.1, 100.0, 106.0, 102.0, 3, wait_days=5)[0] == "open"


# --- evaluate_all: which days count ---------------------------------------------
def _daily(rows):
    days = pd.to_datetime([d for d, *_ in rows])
    return pd.DataFrame([r[1:] for r in rows], index=days, columns=["open", "high", "low", "close"])


def _ts(text):
    return pd.Timestamp(text, tz="America/New_York").timestamp()


def _alert(owner, ticker="AAA", when="2026-12-21 23:30", **changes):
    record(dict(dict(ts=_ts(when), ticker=ticker, level=60, entry=100.0, stop=95.0, target=110.0,
                     status="open", result_pct=0.0, horizon_days=3), **changes), user_id=owner)


def test_a_session_still_trading_is_not_a_daily_bar(owner):
    _alert(owner)
    frame = _daily([("2026-12-21", 100, 101, 99, 100), ("2026-12-22", 100, 111, 99, 104)])
    [r] = evaluate_all({"AAA": frame}, user_id=owner, now=_ts("2026-12-22 12:00"))
    assert (r["status"], r["missing_day"]) == ("open", None)
    [r] = evaluate_all({"AAA": frame}, user_id=owner, now=_ts("2026-12-22 16:05"))
    assert r["status"] == "target_hit"


def test_nothing_after_a_missing_session_is_judged(owner):
    _alert(owner)
    # 12-24 closes early, 12-25 is a holiday: neither is a gap. 12-23 is one.
    rows = [("2026-12-21", 100, 101, 99, 100), ("2026-12-22", 100, 102, 99, 101),
            ("2026-12-24", 101, 112, 100, 111), ("2026-12-28", 111, 112, 109, 110)]
    now = _ts("2026-12-29 09:00")
    [r] = evaluate_all({"AAA": _daily(rows)}, user_id=owner, now=now)
    assert (r["status"], r["result_pct"], r["missing_day"]) == ("open", 1.0, "2026-12-23")
    rows.insert(2, ("2026-12-23", 101, 102, 94, 96))
    [r] = evaluate_all({"AAA": _daily(rows)}, user_id=owner, now=now)
    assert (r["status"], r["result_pct"], r["missing_day"]) == ("stop_hit", -5.0, None)
    assert load(user_id=owner)[0]["status"] == "stop_hit"


def test_an_alert_day_that_reached_a_level_is_flagged(owner):
    _alert(owner, when="2026-12-21 11:00")
    frame = _daily([("2026-12-21", 100, 101, 94, 100), ("2026-12-22", 100, 102, 99, 101)])
    [r] = evaluate_all({"AAA": frame}, user_id=owner, now=_ts("2026-12-22 17:00"))
    assert r["alert_day_touched"] and r["status"] == "open"
    assert "alert_day_touched" not in load(user_id=owner)[0]


# --- record / dedup ----------------------------------------------------------
def test_record_and_dedup(owner):
    now = time.time()
    rec = dict(ts=now, ticker="NOK", level=60, entry=13.8, stop=13.2, target=14.5,
               status="open", result_pct=0.0)
    assert record(rec, user_id=owner) is True
    assert record(dict(rec), user_id=owner) is False                   # same level within 24h
    rec70 = dict(rec, level=70)
    assert record(rec70, user_id=owner) is True                        # higher rung records
    assert len(load(user_id=owner)) == 2
    assert recent_duplicate(load(user_id=owner), "NOK", 60, now) is True
    assert recent_duplicate(load(user_id=owner), "NOK", 60, now + 25 * 3600) is False


# --- report card ---------------------------------------------------------------
def test_summarize_per_level():
    recs = [
        dict(ticker="A", level=60, status="target_hit", result_pct=4.0),
        dict(ticker="B", level=60, status="stop_hit", result_pct=-2.0),
        dict(ticker="C", level=70, status="target_hit", result_pct=5.0),
        dict(ticker="D", level=80, status="expired", result_pct=1.5),
        dict(ticker="E", level=80, status="open", result_pct=0.3),
        dict(ticker="F", level=70, status="not_triggered", result_pct=0.0),
    ]
    s = summarize(recs)
    assert s[60]["n"] == 2 and s[60]["win_rate"] == 50
    assert s[70]["wins"] == 1 and s[70]["not_triggered"] == 1
    assert s[70]["win_rate"] == 100                       # not_triggered excluded
    assert s[80]["expired"] == 1 and s[80]["wins"] == 1    # +1.5% expiry = win by sign
    assert s["all"]["n"] == 6
    assert s["all"]["open"] == 1


def test_a_win_is_a_result_above_zero():
    s = summarize([dict(level=60, status="target_hit", result_pct=-2.8),
                   dict(level=60, status="invalid_fill", result_pct=0.0)])
    assert (s[60]["wins"], s[60]["losses"], s[60]["invalid_fill"], s[60]["open"]) == (0, 1, 1, 0)
    assert s[60]["win_rate"] == 0
