"""The trade list: the bottom line of every trade, and a click that opens it."""
from __future__ import annotations

import pandas as pd
import pytest

from stockanalyzer import dailyreport as dr
from stockanalyzer import rangereport as rr
from stockanalyzer.ui import trade_list, trade_story
from tests.test_rangereport import CLOSES, FRI, MON, TUE, at, book, et, trade  # noqa: F401
from tests.test_tradequality import bars


def test_net_profit_is_after_costs_and_out_of_the_money_put_in(book):  # noqa: F811
    rows = rr.load(MON, FRI, user_id=book).rows
    line = trade_list.net(rows)
    assert line == {"closed": 4, "won": 3, "usd": 126.0, "pct": 3.15, "invested": 4000.0, "fees": 20.0,
                    "drag": 4.0, "older": 0}
    total = rr.measure(rows, rr.load(MON, FRI, user_id=book).ledger)
    assert (total["net_usd"], total["net_pct"], total["net_fees_usd"], total["net_drag_usd"]) == (
        126.0, 3.15, 20.0, 4.0)
    table = trade_list.table(rows).set_index("ticker")
    assert table.loc["CCC", "net profit $"] == -56 and table.loc["CCC", "net %"] == -5.6
    assert tuple(table.loc["CCC", ["before costs $", "fees $", "execution $", "costs in net"]]) == (
        -50, 5, 1, "fee + execution")
    assert table.loc["CCC", "result"] == "lost" and table.loc["AAA", "result"] == "won"
    assert table.iloc[0].name == "HLD" and table.iloc[0]["result"] == "open"      # still held first


def test_no_trades():
    assert trade_list.table(pd.DataFrame()).empty
    assert trade_list.net(pd.DataFrame())["pct"] is None


def test_one_trade_as_it_stands_now(book, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rr, "last_finished_session", lambda: FRI)
    rows = rr.load(MON, FRI, user_id=book).rows.set_index("ticker")
    held = rr.one(rows.loc["HLD", "id"], user_id=book)
    assert held["closed"] is None and held["price"] == CLOSES[FRI]["HLD"] and held["pnl_usd"] == 27
    sold = rr.one(rows.loc["AAA", "id"], user_id=book)
    assert (sold["pnl_usd"], sold["pnl_pct"], sold["reason"]) == (74.0, 7.4, "target_hit")
    assert rr.one(sold["id"], user_id="someone-else") is None


def test_a_clicked_cell_picks_the_trade_of_its_row(monkeypatch):
    class Table:
        class selection:
            cells = [(1, "net %")]

    state = {"k": Table}
    monkeypatch.setattr(trade_list.st, "session_state", state)
    trade_list._clicked("k", ["a", "b"])
    assert state.pop("tl_open") == "b"
    assert state["k"]["selection"]["cells"] == []       # so a second click on it counts too
    state["k"] = Table
    trade_list._clicked("k", ["a"])                     # the list got shorter since
    assert "tl_open" not in state


@pytest.mark.parametrize("section", ["Overview", "Trades", "One day"])
def test_a_click_opens_the_trade_and_then_the_simulator(owner, monkeypatch, section):
    from streamlit.testing.v1 import AppTest

    def script(user_id):
        import streamlit as st

        from stockanalyzer.ui.reports import render_reports
        if st.session_state.get("page") == "replay":
            st.title("simulator")
        else:
            render_reports(user_id)

    one = trade(owner, "AAA", "bot-gap-mgd", et(MON, "10:02"), et(MON, "10:33"), 102.0)
    dr.write_due(at(MON, "16:31"), lambda tickers: {})
    monkeypatch.setattr(trade_story, "_bars", lambda ticker: bars([MON]))
    monkeypatch.setattr(trade_story, "now_et", lambda: at(TUE, "18:00"))
    app = AppTest.from_function(script, args=(owner,))
    for key, value in {"rr_section": section, "rr_period": "Custom", "rr_dates": (MON, FRI),
                       "report_day": MON, "tl_open": one}.items():
        app.session_state[key] = value
    app.run(timeout=60)
    assert not app.exception, app.exception
    shown = [(m.label, m.value) for m in app.metric]
    assert ("Net profit", "$14.00") in shown and ("Net %", "+1.40%") in shown
    assert "tl_open" not in app.session_state                       # it opens once
    next(b for b in app.button if b.label == "Watch in the simulator").click().run(timeout=60)
    assert not app.exception, app.exception
    assert app.title[0].value == "simulator" and app.session_state["rp_real"]["exit"] == 102
