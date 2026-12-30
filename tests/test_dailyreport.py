"""The daily report: what counts as opened, closed and held on a day, the end-of-day
snapshot the worker writes, and the page's helpers. No network."""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from stockanalyzer import dailyreport as dr
from stockanalyzer import portfoliobots, virtualbook
from stockanalyzer.ui import reports as page
from tests.conftest import looked_up

MON, TUE, WED = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)


def et(day: date, clock: str) -> float:
    return pd.Timestamp(f"{day} {clock}").tz_localize(dr.ET).timestamp()


def at(day: date, clock: str) -> datetime:
    return pd.Timestamp(et(day, clock), unit="s", tz="UTC").to_pydatetime()


def buy(owner, ticker, trader, when, entry=100.0, stop=95.0, target=110.0, **kw):
    trade = virtualbook.open_position(
        ticker=ticker, trader=trader, entry=entry, stop=stop, target=target,
        snapshot={"setup": "pullback"}, now=when, user_id=owner, **kw)
    assert trade is not None
    return trade["id"]


@pytest.fixture()
def week(owner):
    """A swing bought Monday and sold Tuesday, a Tuesday day trade, one swing held."""
    looked_up(owner, "AAA", "BBB", "CCC", "DDD")
    swing = buy(owner, "AAA", "bot-GO", et(MON, "10:00"))
    buy(owner, "BBB", "bot-70", et(MON, "11:00"))
    day_trade = buy(owner, "CCC", "bot-gap-mgd", et(TUE, "09:50"), horizon_days=1)
    armed = buy(owner, "DDD", "bot-GO", et(TUE, "10:00"), kind="breakout_wait", trigger=101.0)
    virtualbook.close_position(day_trade, 95.0, "stop_hit", et(TUE, "10:30"), user_id=owner)
    virtualbook.close_position(swing, 110.0, "target_hit", et(TUE, "15:00"), user_id=owner)
    virtualbook.close_position(armed, 100.0, "manual", et(TUE, "15:30"), user_id=owner)
    return owner


def test_a_swing_is_closed_on_the_day_it_was_sold(week):
    out = dr.report(TUE, user_id=week)
    closed = {r["ticker"]: r for r in out["closed"]}
    assert set(closed) == {"AAA", "CCC"}            # the armed order never filled
    assert closed["AAA"]["carried"] and closed["AAA"]["days_held"] == 1
    assert not closed["CCC"]["carried"]
    assert closed["AAA"]["setup"] == "pullback" and closed["AAA"]["category"] == "long"
    t = out["totals"]
    assert (t["opened"], t["closed"], t["wins"], t["held"]) == (1, 2, 1, 1)
    # $1,000 stakes: +$100 and -$50, each less the $5 fee and $1 of spread and slippage
    assert t["realized_usd"] == pytest.approx(94 - 56)
    # $2.50 an order: AAA's sell, CCC's buy and sell; AAA's buy was paid on Monday
    assert t["fees_usd"] == 7.5 and closed["AAA"]["fee_usd"] == 5
    assert out["held"][0]["fee_usd"] == 2.5 and out["held"][0]["day_fee_usd"] == 0
    assert dr.report(MON, user_id=week)["totals"]["fees_usd"] == 5       # two buys
    # the $1 of execution cost is split over the orders the same way: $0.50 each
    assert t["drag_usd"] == 1.5 and closed["AAA"]["drag_usd"] == 1 and t["drag_unknown"] == 0
    assert out["held"][0]["drag_usd"] == .5 and out["held"][0]["day_drag_usd"] == 0
    assert (closed["AAA"]["gross_usd"], closed["CCC"]["gross_usd"]) == (100, -50)
    assert closed["AAA"]["r"] == pytest.approx(1.88)
    assert sum(b["realized_usd"] for b in out["bots"].values()) == t["realized_usd"]
    assert sum(b["closed"] for b in out["tickers"].values()) == t["closed"]


def test_an_earlier_day_reads_as_it_stood_then(week):
    out = dr.report(MON, user_id=week)
    assert out["totals"]["opened"] == 2 and out["closed"] == []
    assert {r["ticker"] for r in out["held"]} == {"AAA", "BBB"}
    assert all(r["reason"] is None for r in out["held"])     # sold later, not that day
    assert out["totals"]["unpriced"] == 2 and out["updated_at"] is None


def test_a_longer_period_is_the_same_call(week):
    start, end = dr.day_bounds(MON)[0], dr.day_bounds(WED)[1]
    rows = dr._REPOSITORY.positions(week, start, end)
    t = dr.summarize(rows, start, end)["totals"]
    assert (t["opened"], t["closed"], t["held"]) == (3, 2, 1)


def test_worker_freezes_the_day_with_closing_prices(week):
    asked = []

    def closes(tickers):
        asked.append(tickers)
        return {MON: {"AAA": 101.0, "BBB": 99.0}, TUE: {"BBB": 104.0}}

    assert dr.write_due(at(TUE, "16:10"), closes) == dr.CATCH_UP_SESSIONS   # up to Monday
    assert dr._REPOSITORY.get(week, TUE) is None        # Tuesday is not settled yet
    assert dr.write_due(at(TUE, "16:31"), closes) == 1
    out = dr.report(TUE, user_id=week)
    assert out["held"][0]["price"] == 104.0
    assert out["totals"]["unrealized_usd"] == pytest.approx(37)    # +$40 less the buy's $3
    assert out["updated_at"] == at(TUE, "16:31")
    assert asked[-1] == ["AAA", "BBB"]      # AAA was sold, but its day starts at Monday's close
    assert dr.report(MON, user_id=week)["totals"]["unrealized_usd"] == pytest.approx(-6)
    assert dr.write_due(at(TUE, "16:40"), closes) == 0

    # after-hours: written once more, keeping the price when the source fails
    def broken(_):
        raise RuntimeError("no prices")

    late = buy(week, "EEE", "me", et(TUE, "15:59"))
    virtualbook.close_position(late, 102.0, "manual", et(TUE, "18:00"), user_id=week)
    assert dr.write_due(at(TUE, "20:05"), broken) == 1
    out = dr.report(TUE, user_id=week)
    assert "EEE" in {r["ticker"] for r in out["closed"]}
    assert out["held"][0]["price"] == 104.0
    assert out["held"][0]["day_usd"] == pytest.approx(50)
    assert dr.write_due(at(TUE, "20:10"), closes) == 0


def test_the_day_result_is_a_percentage_of_the_account(week):
    closes = {MON: {"AAA": 101.0, "BBB": 99.0}, TUE: {"BBB": 104.0}}
    dr.write_due(at(TUE, "16:31"), lambda tickers: closes)
    monday, tuesday = (dr.report(d, user_id=week) for d in (MON, TUE))
    # AAA made $94 in all: $7 by Monday's close, $87 on Tuesday
    assert monday["bots"]["bot-GO"]["day_usd"] == pytest.approx(7)
    go = tuesday["bots"]["bot-GO"]
    assert go["day_usd"] == pytest.approx(87) and go["realized_usd"] == pytest.approx(94)
    assert go["day_pct"] == pytest.approx(0.87, abs=0.006) and go["traded_pct"] == pytest.approx(8.7)
    # all three bots: +87 (AAA) -56 (CCC) +50 (BBB, 99 to 104)
    t = tuesday["totals"]
    assert t["day_usd"] == pytest.approx(81) and t["account_usd"] == 30_000
    assert t["day_pct"] == pytest.approx(0.27, abs=0.006) and t["traded_usd"] == 3000
    assert t["day_unknown"] == 0


def test_an_unfinished_day_starts_from_the_saved_closes(week):
    dr.write_due(at(TUE, "16:10"), lambda tickers: {MON: {"AAA": 101.0}})
    out = dr.report(TUE, user_id=week)
    assert out["updated_at"] is None
    assert out["bots"]["bot-GO"]["day_usd"] == pytest.approx(87)
    assert out["bots"]["bot-70"]["day_pct"] is None         # still held, no price: not zero
    assert out["totals"]["day_unknown"] == 1


def test_reused_money_is_counted_once_in_the_peak(owner):
    for i in range(8):                  # eight $1,000 trades, one after the other
        trade = buy(owner, f"T{i}", "bot-gap-mgd", et(TUE, f"1{i // 2}:{i % 2 * 30:02d}"))
        virtualbook.close_position(trade, 101.75, "target_hit",
                                   et(TUE, f"1{i // 2}:{i % 2 * 30 + 29}"), user_id=owner)
    bot = dr.report(TUE, user_id=owner)["bots"]["bot-gap-mgd"]
    assert bot["day_usd"] == pytest.approx(92)              # 8 x ($17.50 less $5 fee, $1 execution)
    assert bot["day_pct"] == pytest.approx(.92) and bot["traded_pct"] == pytest.approx(1.15)
    assert bot["traded_usd"] == 8000 and bot["peak_usd"] == 1000


def test_weekends_and_holidays_have_no_report():
    due = dr._due(at(date(2026, 12, 27), "12:00"), lambda day: None)     # a Sunday
    assert due[-1] == date(2026, 12, 24) and len(due) == dr.CATCH_UP_SESSIONS


def test_reports_are_per_user(week):
    from stockanalyzer.auth import AuthService
    other = AuthService().create_user("someone-else", "correct horse battery staple").id
    dr.write_due(at(TUE, "16:31"), lambda tickers: {})
    assert dr._REPOSITORY.get(other, TUE) is None
    assert dr.report(TUE, user_id=other)["totals"]["closed"] == 0


def test_thread_survives_a_failure_and_stops():
    calls, enough, stop = [], threading.Event(), threading.Event()

    def write():
        calls.append(1)
        if len(calls) > 1:
            enough.set()
        raise RuntimeError("boom")

    with dr.report_thread(stop, tick_s=0.01, write=write) as thread:
        assert enough.wait(5)
    assert stop.is_set() and not thread.is_alive()


def test_page_helpers(week):
    out = dr.report(TUE, user_id=week)
    rows = page.group_rows(out["bots"], "bot")
    assert rows[0]["bot"] == "bot-GO"                   # best result first
    assert next(r for r in rows if r["bot"] == "bot-70")["open P&L $"] is None
    assert "not finished" in page.status_line(out, TUE, MON)
    assert "No saved report" in page.status_line(out, TUE, TUE)
    dr.write_due(at(TUE, "16:31"), lambda tickers: {})
    assert "2026-12-08 16:31 ET" in page.status_line(dr.report(TUE, user_id=week), TUE, TUE)
    assert page.money(-3.5) == "-$3.50"
    assert page.percent(1) == "+1.00%" and page.percent(None) == "–"


def test_page_renders_a_day(week):
    from streamlit.testing.v1 import AppTest

    def script(user_id, day):
        import streamlit as st

        from stockanalyzer.ui.reports import render_day
        st.session_state.setdefault("report_day", day)
        render_day(user_id)

    app = AppTest.from_function(script, args=(week, TUE)).run(timeout=30)
    assert not app.exception
    assert [m.label for m in app.metric] == [
        "Net profit, closed trades", "Net % of those trades", "Day result",
            "Out of money traded", "Bots up / down", "Open P&L", "Opened", "Closed", "Still held"]
    portfoliobots.import_state("momentum_10", portfoliobots.seed_state("momentum_10"))
    app = AppTest.from_function(script, args=(week, TUE)).run(timeout=30)
    assert not app.exception
    assert "Long-term portfolio bots" in [h.value for h in app.subheader]
    app = AppTest.from_function(script, args=(week, TUE - timedelta(days=30))).run(timeout=30)
    assert not app.exception and "No trades" in app.info[0].value


def test_portfolio_bots_are_in_the_report_but_not_in_its_totals(week):
    for bot in portfoliobots.BOTS:
        portfoliobots.import_state(bot, portfoliobots.seed_state(bot))
    day = date(2026, 12, 1)                                 # the monthly re-pick
    out = dr.report(day, user_id=week)
    assert out["totals"]["closed"] == 0
    rows = {p["bot"]: p for p in out["portfolios"]}
    assert set(rows) == {"Rebound Select 50", "Momentum 10", "Momentum 3 Markets"}
    ten = rows["Momentum 10"]
    equity = {e["day"]: e["equity"] for e in portfoliobots.seed_state("momentum_10")["equity"]}
    change = equity["2026-12-01"] - equity["2026-11-30"]
    assert ten["day_usd"] == pytest.approx(change, abs=0.01)
    assert ten["day_pct"] == pytest.approx(change / 1000, abs=0.006)
    assert {t["ticker"] for t in ten["closed"]} == {"MPC", "MU", "VLO"}
    assert ten["opened"] == 3 and ten["held"] == 10
    assert ten["realized_usd"] == pytest.approx(-895.19 - 1402.86 - 775.05, abs=0.02)
    assert {"MPC", "MU"} <= set(dr.positions_frame(out)["ticker"])

    # frozen reports show them too, and an account that is behind says so
    dr.write_due(at(TUE, "16:31"), lambda tickers: {})
    assert len(dr.report(TUE, user_id=week)["portfolios"]) == 3
    late = dr.report(date(2026, 12, 24), user_id=week)["portfolios"]
    assert all(p["day_usd"] is None and p["prices_of"] == "2026-12-22" for p in late)
    assert page.portfolio_rows(late) == []                  # unknown, not "0 closed"
    assert len(page.portfolio_rows(out["portfolios"])) == 3
    assert dr.report(date(2026, 10, 1), user_id=week)["portfolios"] == []


def test_a_portfolio_day_stored_twice_counts_once():
    state = {"start_day": "2026-12-07", "start_cash": 100_000.0, "closed": [],
             "parts": {"ta": {"positions": []}},
             "equity": [{"day": "2026-12-07", "equity": 100_000.0},
                        {"day": "2026-12-08", "equity": 100_400.0},     # Tel Aviv closed
                        {"day": "2026-12-08", "equity": 101_000.0}]}    # then New York
    out = dr.portfolio_day({"name": "M3", "last_day": "2026-12-08", "state": state}, TUE)
    assert out["day_usd"] == 1000 and out["day_pct"] == 1.0
