"""trade_query: read-only questions over a copy of one user's trades."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime

import pytest

from scripts import trade_query as tq
from stockanalyzer import virtualbook as vb


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=tq.ET).timestamp()


@pytest.fixture()
def raw(owner, book_db):
    """Two bots on one winning idea, a November loser, a cancelled and an open order."""
    def trade(ticker, trader, day, exit_price, reason, setup="Silver bullet", **kw):
        p = vb.open_position(**kw, ticker=ticker, trader=trader, entry=100.0, stop=98.0, target=106.0,
                             snapshot={"setup": setup, "score": 72},
                             now=_ts(f"{day}T10:05"), user_id=owner)
        if reason:
            vb.close_position(p["id"], exit_price, reason=reason, now=_ts(f"{day}T11:05"),
                              user_id=owner)
    trade("MU", "sb-mkt", "2026-12-01", 104.0, "target_hit")
    trade("MU", "sb-am-bias", "2026-12-01", 104.0, "target_hit")
    trade("AMD", "sb-mkt", "2026-11-30", 98.0, "stop_hit")
    trade("NOK", "sb-mkt", "2026-12-02", None, "cancelled",
          kind="breakout_wait", trigger=101.0)
    trade("INTC", "bot-GO", "2026-12-03", None, None, setup="Support test")
    from stockanalyzer.db.session import get_engine
    return tq.fetch_url(str(get_engine().url), None)


@pytest.fixture()
def conn(raw):
    return tq.build(raw)


def test_friendly_columns(conn):
    row = conn.execute("SELECT opened_at, entry_time, weekday, hold_min, risk_pct, r, score_band "
                       "FROM closed_trades WHERE strategy = 'sb-am-bias'").fetchone()
    assert row == ("2026-12-01 10:05", "10:00", "Tue", 60, 2.0, 1.7, "70-79")  # +4% less $5 fee, $1 execution


def test_matches_the_app_report_card(conn, owner):
    app = vb.stats(user_id=owner)["totals"]
    n, usd = conn.execute("SELECT COUNT(*), ROUND(SUM(pnl_usd), 2) FROM closed_trades").fetchone()
    assert (n, usd) == (app["n"], app["total_pnl_usd"]) and n == 3
    ideas = vb.algorithm_correctness(user_id=owner)["totals"]
    assert conn.execute("SELECT COUNT(*), SUM(win) FROM ideas").fetchone() == (
        ideas["n_ideas"], ideas["wins"])


def test_inspect_filters_strategy_and_month(conn):
    out = tq.inspect_report(conn, "SB-MKT", "2026-12", None, 5)
    assert "Bot: sb-mkt · closed 2026-12-01 to 2026-12-31" in out
    assert "1 trades from 1 distinct ideas" in out and "MU" in out
    assert "AMD" not in out and "NOK" not in out
    empty = tq.inspect_report(conn, "sb-mkt", "2026-10", None, 5)
    assert "No closed trades match." in empty and "from 2026-11-30 to 2026-12-01" in empty


def test_strategy_match(conn):
    assert tq.match_strategy(conn, "sb-") == ("strategy", ["sb-am-bias", "sb-mkt"])
    assert tq.match_strategy(conn, "silver") == ("setup", ["Silver bullet"])
    with pytest.raises(SystemExit, match="bot-GO"):
        tq.match_strategy(conn, "nope")


@pytest.mark.parametrize("sql", [
    "DELETE FROM trades", "ATTACH DATABASE 'x.db' AS x", "PRAGMA query_only = 0",
    "CREATE TABLE x (a)", "SELECT 1; DELETE FROM trades"])
def test_questions_can_only_read(conn, sql):
    with pytest.raises((sqlite3.Error, sqlite3.Warning)):
        tq.query(conn, sql)


def test_source_is_opened_read_only(raw, book_db, monkeypatch):
    """A write through the source connection must fail, not just be absent."""
    from sqlalchemy.exc import DatabaseError
    from stockanalyzer.db.session import get_engine
    monkeypatch.setitem(tq.SOURCES, "events", "DELETE FROM trades WHERE user_id = {uid}")
    with pytest.raises(DatabaseError, match="readonly"):
        tq.fetch_url(str(get_engine().url), None)


@pytest.mark.parametrize("text, expected", [
    ("december", ("2026-12-01", "2026-12-31")), ("jan", ("2026-01-01", "2026-01-31")),
    ("dec 2025", ("2025-12-01", "2025-12-31")), ("2026-02", ("2026-02-01", "2026-02-28")),
    ("last-week", ("2026-12-14", "2026-12-20")), ("last-month", ("2026-11-01", "2026-11-30")),
    ("2026-12-01..2026-12-05", ("2026-12-01", "2026-12-05")), ("today", ("2026-12-22",) * 2)])
def test_periods(text, expected):
    assert tq.parse_period(text, date(2026, 12, 22)) == expected


def test_month_name_means_latest_occurrence():
    assert tq.parse_period("december", date(2027, 1, 5))[0] == "2026-12-01"


@pytest.mark.parametrize("text", ["ju", "2026-13", "2026-12-09..2026-12-01", "soon"])
def test_bad_period(text):
    with pytest.raises(SystemExit):
        tq.parse_period(text, date(2026, 12, 22))


def test_config_file(tmp_path, monkeypatch):
    for key in tq.KEYS:
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "t.env"
    path.write_text('TRADES_DB_URL=\nTRADES_USER=ann  # me\n'
                    'TRADES_COMPOSE="docker compose -p t"  # stack\nOTHER=1\n')
    assert tq.read_config([path]) == {"TRADES_USER": "ann",
                                      "TRADES_COMPOSE": "docker compose -p t"}


def test_formatting():
    assert tq.fmt("total_usd", -1234.5) == "-$1,234.50"
    assert tq.fmt("r", 1.5) == "+1.50R" and tq.fmt("win_rate", 66.7) == "67%"
    assert tq.markdown(["a"], []) == "_No rows._"
