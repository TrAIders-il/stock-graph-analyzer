"""Trade quality: what the bars prove, what they only allow, and what stays unknown."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import dailyreport as dr
from stockanalyzer import rangereport as rr
from stockanalyzer import tradequality as tq
from stockanalyzer.db.models import BotDecision, WorkerSession
from stockanalyzer.db.session import session_scope
from stockanalyzer.ui import activity, trade_story
from tests.test_rangereport import FRI, MON, TUE, at, et, trade


def bars(days, price=100.0, volume=1000.0) -> pd.DataFrame:
    """Flat 5-minute regular sessions: every bar opens and closes at ``price``."""
    index = pd.DatetimeIndex(np.concatenate([
        pd.date_range(f"{d} 09:30", f"{d} 15:55", freq="5min", tz=dr.ET) for d in days]))
    return pd.DataFrame({"open": price, "high": price + .1, "low": price - .1, "close": price,
                         "volume": volume}, index=index)


def put(frame, day, clock, **values):
    for key, value in values.items():
        frame.loc[pd.Timestamp(f"{day} {clock}", tz=dr.ET), key] = float(value)


def row(bought="10:02", sold="10:33", exit_price=102.0, reason="target_hit", day=MON, sold_day=None,
        entry=100.0):
    return {"entry": entry, "init_stop": entry - 2, "exit_price": exit_price, "close_reason": reason,
            "shares": 10.0, "filled_ts": et(day, bought), "closed_ts": et(sold_day or day, sold)}


def test_best_and_worst_use_only_what_surely_happened():
    b = bars([MON])
    put(b, MON, "10:00", high=109, low=91)              # the entry bar: could be before the entry
    put(b, MON, "10:10", high=103, low=99)
    put(b, MON, "10:30", high=108, low=90)              # the exit bar: could be after the exit
    out = tq.assess(row(), b)
    assert (out["best_r"], out["worst_r"]) == (1.5, -0.5)
    assert (out["best_r_max"], out["worst_r_max"]) == (4.5, -5.0)
    assert out["best_after_min"] == 13 and out["held_min"] == 31
    assert out["kept_pct"] == 67


def test_after_the_exit():
    b = bars([MON])
    put(b, MON, "11:00", close=104)                     # done by 11:05, over 30 min after 10:33
    put(b, MON, "11:30", close=99)                      # the last bar done by 11:35
    put(b, MON, "15:55", close=106)
    out = tq.assess(row(sold="10:35"), b)
    assert out["after_30_r"] == 2 / 2 and out["after_60_r"] == pytest.approx(-1.5)
    assert out["after_close_r"] == 2.0
    late = tq.assess(row(sold="15:50"), b)              # an hour later the market is closed
    assert late["after_60_r"] is None and late["after_close_r"] == 2.0


def test_a_stop_fills_where_the_bar_opened_when_that_is_lower():
    b = bars([MON])
    put(b, MON, "10:30", open=97, low=96)
    out = tq.assess(row(exit_price=98.0, reason="stop_hit"), b)
    assert out["real_exit"] == 97 and out["stop_slip_usd"] == -10
    assert tq.assess(row(exit_price=98.0, reason="eod"), b)["stop_slip_usd"] == 0
    put(b, MON, "10:30", open=99)                       # it fell through the stop inside the bar
    assert tq.assess(row(exit_price=98.0, reason="stop_hit"), b)["stop_slip_usd"] == 0


def test_the_stock_and_the_market_that_day():
    days = [MON - timedelta(days=i) for i in (7, 6, 5, 4, 3)] + [MON]
    b = bars(days)
    b.loc[b.index.date == MON, "volume"] = 3000.0
    b.loc[b.index.date < MON, ["open", "high", "low", "close"]] = 96.0
    market = bars(days, 500.0)
    put(market, MON, "09:55", close=505)
    put(market, MON, "15:55", close=490)
    out = tq.assess(row(), b, market, [market, bars(days, 50.0)])
    assert out["gap_pct"] == pytest.approx(4.17) and out["rvol"] == 3.0
    assert (out["market_to_entry_pct"], out["market_day_pct"]) == (1.0, -2.0)
    assert (out["sector_to_entry_pct"], out["sector_day_pct"]) == (0.5, -1.0)


def test_a_swing_trade_spans_days():
    b = bars([MON, TUE])
    put(b, TUE, "09:30", high=107)
    out = tq.assess(row(sold_day=TUE), b)
    assert out["best_r"] == 3.5


@pytest.mark.parametrize("change, why", [
    (dict(entry=400.0), "not in that minute's bar"),
    (dict(day=TUE), "no 5-minute bar at the entry"),
    (dict(sold_day=TUE), "no 5-minute bars on the exit day"),
])
def test_what_cannot_be_measured_says_why(change, why):
    with pytest.raises(tq.Unmeasurable, match=why):
        tq.assess(row(**change), bars([MON]))


def test_update_measures_once_and_retries_recent_failures(owner):
    trade(owner, "AAA", "bot-GO", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    trade(owner, "BBB", "bot-GO", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    trade(owner, "HLD", "bot-GO", et(MON, "10:02"))

    def load(ticker):
        if ticker == "BBB":
            raise RuntimeError("no data")
        return bars([MON])

    assert tq.update(at(MON, "12:00"), load) == 0       # the session is not over
    assert tq.update(at(MON, "16:30"), load) == 2
    assert tq.update(at(MON, "16:40"), load) == 0
    rng = rr.load(MON, FRI, user_id=owner)
    rows = rng.rows.set_index("ticker")
    assert rows.loc["AAA", "best_r"] == pytest.approx(0.4) and rows.loc["AAA", "market"] == "unknown"
    assert "could not be loaded" in rows.loc["BBB", "unmeasured"]
    m = rr.measure(rng.rows, rng.ledger)
    assert m["measured"] == 1 and m["best_r"] == pytest.approx(0.4)     # the missing one is not a 0
    assert tq.update(at(TUE, "00:00"), lambda t: bars([MON])) == 1      # only BBB, hours later
    assert tq.update(at(TUE, "18:00"), lambda t: bars([MON])) == 0


def test_old_trades_come_from_the_archive(owner):
    trade(owner, "AAA", "bot-GO", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    later = at(MON + timedelta(days=90), "17:00")
    assert tq.update(later, lambda t: pytest.fail("Yahoo has no such bars"), lambda t: bars([MON])) == 1
    assert rr.load(MON, MON, user_id=owner).rows["best_r"].notna().all()


def test_slow_downloads_wait_for_the_close(owner, monkeypatch):
    calls = []
    monkeypatch.setattr(dr, "write_due", lambda now: 0)
    monkeypatch.setattr(dr, "backfill", lambda now: calls.append("fill") or 0)
    monkeypatch.setattr(tq, "update", lambda now: calls.append("quality") or 0)
    dr.look(at(MON, "11:00"))
    assert calls == []
    dr.look(at(MON, "17:00"))
    assert calls == ["fill", "quality"]


# ----------------------------------------------------------------------------- the pages
def test_story_chart_shows_entry_stop_moves_and_exit(owner):
    trade(owner, "AAA", "bot-gap-mgd", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    line = rr.load(MON, MON, user_id=owner).rows.iloc[0].to_dict()
    events = [{"ts": et(MON, "10:15"), "new_stop": 100.0}]
    fig = trade_story.story_figure(line, bars([MON]), events)
    named = {t.name: t for t in fig.data}
    assert list(named["Entry"].x) == ["07 Dec 10:00"] and list(named["Exit"].x) == ["07 Dec 10:30"]
    assert list(named["Stop"].y) == [95.0, 95.0, 100.0, 100.0]
    assert trade_story.story_figure(line, bars([TUE]), events) is None


def test_quality_sentences():
    base = {"closed": "x", "pnl_usd": -20.0, "best_r": 1.4, "best_r_max": 1.4, "after_60_r": 0.9,
            "stop_slip_usd": -8.0, "market_day_pct": -1.2, "gap_pct": 3.0}
    text = " ".join(trade_story.quality_notes(base))
    assert "still lost" in text and "closed early" in text and "$8.00 more" in text
    assert "look at the entry" in " ".join(trade_story.quality_notes({**base, "best_r": 0.1}))
    assert trade_story.quality_notes({"best_r": None}) == []


@pytest.mark.parametrize("bot, group", [("bot-gap-mgd", "orb"), ("bot-gap-score", "orb"), ("bot-GO", "swing"),
                                        ("rev-trend-vol", "rev"), ("xfade-chop", "setups"), ("me", None)])
def test_each_bot_has_its_switch_in_the_simulator(bot, group):
    assert trade_story.replay_group(bot) == group


def test_not_traded_and_health(owner):
    with session_scope() as s:
        for day, stage, counts in ((MON, "no_signal", {"no gap": 700}),
                                   (TUE, "blocked", {"no gap": 10, "volume too low": 900})):
            s.add(BotDecision(user_id=owner, day=day, ticker="AAA", bot="bot-gap-mgd", stage=stage,
                              reason="volume too low", counts=counts, first_ts=et(day, "09:31"),
                              last_ts=et(day, "15:59")))
        s.add(WorkerSession(day=MON, first_scan=et(MON, "09:30"), last_scan=et(MON, "16:00"), scans=780,
                            failures=1, covered_s=23_400, longest_gap_s=40, release="1.0.26"))
        s.add(WorkerSession(day=TUE, first_scan=et(TUE, "09:30"), last_scan=et(TUE, "16:00"), scans=600,
                            failures=0, covered_s=18_000, longest_gap_s=5_400, release="1.0.26"))
    line, = activity.summarize(activity._REPO.decisions(owner, MON, FRI))
    assert line["got to"] == "Signal, but blocked" and line["days blocked"] == 1
    assert line["stopped most by"] == "volume too low" and line["times"] == 900
    health = activity.health_rows(activity._REPO.sessions(MON, FRI), MON, FRI, date(2026, 12, 9))
    assert [h["state"] for h in health] == ["no record", "gaps", "ok"]
    assert health[1]["covered"] == 77 and health[1]["longest gap"] == "1h 30m"


def _story_page(owner, monkeypatch, today):
    from streamlit.testing.v1 import AppTest

    def script(user_id, first, last):
        import streamlit as st

        from stockanalyzer import rangereport
        from stockanalyzer.ui import trade_story as story
        if st.session_state.get("page") != "replay":
            story.render(user_id, rangereport.load(first, last, user_id=user_id).rows.iloc[0].to_dict())

    monkeypatch.setattr(trade_story, "_bars", lambda ticker: bars([MON]))
    monkeypatch.setattr(trade_story, "now_et", lambda: at(today, "18:00"))
    app = AppTest.from_function(script, args=(owner, MON, FRI)).run(timeout=60)
    assert not app.exception, app.exception
    return app


def test_the_simulator_button_opens_the_same_ticker_day_and_bot(owner, monkeypatch):
    trade(owner, "AAA", "bot-gap-mgd", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    tq.update(at(MON, "16:30"), lambda t: bars([MON]))
    app = _story_page(owner, monkeypatch, TUE)
    assert app.metric[4].label == "Best reached" and app.metric[4].value == "+0.40R"
    app.button[0].click().run(timeout=60)
    ss = app.session_state
    assert ss["page"] == "replay" and ss["rp_goto"] == ("AAA", pd.Timestamp(MON))
    assert ss["rp_bots"] == {"orb": True, "rev": False, "swing": False, "setups": False}
    assert ss["rp_real"]["entry"] == 100 and ss["rp_real"]["exit"] == 102


def test_the_simulator_is_off_for_old_trades(owner, monkeypatch):
    trade(owner, "AAA", "bot-gap-mgd", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    assert _story_page(owner, monkeypatch, MON + timedelta(days=80)).button[0].disabled
