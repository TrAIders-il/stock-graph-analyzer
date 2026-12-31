from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier, Event, Timer

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from scripts import archive_bars
from stockanalyzer.auth import AuthError, AuthService
from stockanalyzer.brokers import ledger
from stockanalyzer.brokers.base import Fill, Position
from stockanalyzer.db.models import Base
from stockanalyzer.db.repositories.bar_archive import BarArchiveRepository
from stockanalyzer.db.repositories.ohlcv import OhlcvRepository
from stockanalyzer.db.repositories.rate_limits import RateLimitRepository
from stockanalyzer.db.repositories.trades import TradeRepository
from stockanalyzer.db.repositories.watchlist import WatchlistRepository
from stockanalyzer.db.session import configure_engine
from stockanalyzer.user_management import UserManagementService

_POSTGRES_URL = os.getenv("POSTGRES_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    not _POSTGRES_URL.startswith(("postgresql://", "postgresql+psycopg://")),
    reason="POSTGRES_TEST_URL is not configured",
)


@pytest.fixture()
def postgres_database():
    engine = configure_engine(_POSTGRES_URL)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_postgres_user_isolation(postgres_database):
    auth = AuthService()
    owner = auth.create_user("pg-owner", "correct horse battery staple")
    other = auth.create_user("pg-other", "another sufficiently long password")
    watchlist = WatchlistRepository()
    watchlist.add(owner.id, "msft")
    assert watchlist.list(owner.id) == ["MSFT"]
    assert watchlist.list(other.id) == []


def test_postgres_concurrent_failed_logins_lock_account(postgres_database):
    service = AuthService(max_failures=5, lockout_minutes=15)
    service.create_user("lock-owner", "correct horse battery staple")

    def fail_login(_):
        with pytest.raises(AuthError):
            service.authenticate("lock-owner", "wrong password")

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(fail_login, range(5)))
    with pytest.raises(AuthError):
        service.authenticate("lock-owner", "correct horse battery staple")


def test_postgres_bar_archive_saves_exports_and_imports(postgres_database, tmp_path):
    repo = BarArchiveRepository()
    index = pd.date_range("2026-03-02 14:30", periods=1500, freq="5min", tz="UTC")
    bars = pd.DataFrame({c: 100 / 3 for c in ("open", "high", "low", "close", "volume")},
                        index=index)
    through = date(2026, 3, 7)
    for _ in range(2):                          # the second save updates, not duplicates
        repo.save("SNDK", bars, first_available=index[0].date(), covered_through=through)
    assert repo.totals() == {"SNDK": 1500}
    archive_bars.export(repo, tmp_path)
    repo.save("SNDK", bars.iloc[:10] * 8, first_available=index[0].date(),
              covered_through=date(2026, 3, 2), replace=True)
    assert archive_bars.import_(repo, tmp_path)
    pd.testing.assert_frame_equal(repo.load("SNDK"), bars, check_freq=False,
                                  check_index_type=False)
    assert repo.states()["SNDK"]["covered_through"] == through


def test_postgres_prevents_duplicate_active_positions(postgres_database):
    owner = AuthService().create_user("trade-lock-owner", "correct horse battery staple")
    repository = TradeRepository()

    def insert_trade(index):
        trade = {
            "id": f"active{index:04d}", "ticker": "MSFT", "trader": "bot-GO",
            "status": "open", "kind": "immediate", "opened_ts": float(index + 1),
            "opened": "2026-07-20 12:00", "entry": 100.0, "stop": 95.0,
            "target": 110.0, "stake": 1000.0, "shares": 10.0,
            "horizon_days": 3,
        }
        try:
            repository.insert(owner.id, trade)
            return True
        except IntegrityError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        inserted = list(pool.map(insert_trade, range(2)))
    assert sorted(inserted) == [False, True]
    assert len(repository.list(owner.id)) == 1


def test_postgres_daily_counter_is_atomic(postgres_database):
    repository = RateLimitRepository()
    with ThreadPoolExecutor(max_workers=12) as pool:
        values = list(pool.map(lambda _: repository.increment("finnhub", limit=20), range(60)))
    consumed = sorted(value for value in values if value is not None)
    assert consumed == list(range(1, 21))
    assert repository.remaining("finnhub", limit=20) == 0


def _ohlcv_frame(start: int, count: int) -> pd.DataFrame:
    values = [float(minute) for minute in range(start, start + count)]
    return pd.DataFrame(
        {"open": values, "high": values, "low": values, "close": values, "volume": values},
        index=pd.Timestamp("2026-07-20T10:00:00Z") + pd.to_timedelta(values, unit="min"),
    )


def test_postgres_ohlcv_store_does_not_rewrite_unchanged_bars(postgres_database):
    repository = OhlcvRepository()

    def row_versions():
        with postgres_database.connect() as connection:
            return dict(connection.execute(
                text("SELECT bar_time, ctid::text FROM ohlcv_bars")).all())

    repository.store("yfinance:MSFT:1D", _ohlcv_frame(0, 50))
    before = row_versions()
    repository.store("yfinance:MSFT:1D", _ohlcv_frame(0, 50))
    after = row_versions()

    assert before.keys() == after.keys()
    assert [bar for bar in before if before[bar] != after[bar]] == [max(before)]


def test_postgres_concurrent_ohlcv_stores_leave_one_snapshot(postgres_database):
    repository = OhlcvRepository()
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda start: repository.store("yfinance:MSFT:1D", _ohlcv_frame(start, 50)),
                      list(range(6)) * 5))
    closes = repository.load_stale("yfinance:MSFT:1D")["close"].tolist()
    assert closes == [closes[0] + offset for offset in range(50)]


def test_postgres_concurrent_admin_disables_cannot_remove_all_admins(postgres_database):
    auth = AuthService()
    first = auth.create_user("first-admin", "correct horse battery staple", is_admin=True)
    second = auth.create_user("second-admin", "another sufficiently long password", is_admin=True)

    def disable(pair):
        actor, target = pair
        try:
            UserManagementService().set_active(actor.id, target.id, False)
            return True
        except (ValueError, PermissionError):
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(disable, ((first, second), (second, first))))

    assert sorted(outcomes) == [False, True]
    assert sum(bool(auth.session_user(user.id)) for user in (first, second)) == 1


def test_postgres_virtual_book_lifecycle_and_analytics(postgres_database):
    from stockanalyzer import papertrade, virtualbook as vb

    owner = AuthService().create_user("book-pg-owner", "correct horse battery staple").id
    snap = {"score": 72, "setup": "Pullback to 20-EMA",
            "timeframes": {"6M": {"signals": [{"name": "MACD cross", "direction": "bear",
                                               "strength": 0.5, "category": "momentum"}],
                                  "indicators": {"rsi": 41.0}, "bias_score": 0.2}},
            "checks": [{"name": "Engine bias agrees", "ok": False, "weight": 2}]}
    for trader in ("bot-GO", "me"):                       # one idea, two bots
        vb.open_position(ticker="NOK", trader=trader, entry=14.0, stop=13.3,
                         target=14.8, snapshot=snap, now=1_000_000.0, user_id=owner)
    changed = vb.mark("NOK", 13.2, now=1_000_100.0, user_id=owner)
    assert {c["close_reason"] for c in changed} == {"stop_hit"}

    managed = vb.open_position(ticker="AAA", trader="bot-gap-mgd", entry=100.0,
                               stop=98.0, target=104.0, managed=True, init_stop=98.0,
                               snapshot={"setup": "gap_and_go_orb"}, now=1_000_000.0,
                               user_id=owner)
    vb.manage("AAA", 102.0, now=1_000_100.0, friday_flat=False, user_id=owner)
    # +1R moves the stop to where ten shares get their costs back: $5 fee + 10 x $0.10
    # execution = $6, so $0.60 a share over the $100 entry (it was entry + $0.02).
    assert {t["id"]: t for t in vb.load(user_id=owner)}[managed["id"]]["stop"] == 100.60

    ideas = vb.algorithm_correctness(user_id=owner)["totals"]
    assert ideas["n_ideas"] == 1 and ideas["n_trades"] == 2
    patterns = vb.losing_trade_patterns(user_id=owner)
    assert patterns["n"] == 2
    assert patterns["failed_checks"] == {"Engine bias agrees": 2}
    assert patterns["common_signals"] == {"MACD cross:bear": 2}
    assert patterns["avg_indicators"]["avg_rsi"] == 41.0
    assert vb.stats(user_id=owner)["traders"]["me"]["losses"] == 1

    rec = {"ts": 1_000_000.0, "ticker": "NOK", "level": 70, "entry": 14.0,
           "stop": 13.3, "target": 14.8}
    assert papertrade.record(rec, user_id=owner) is True
    assert papertrade.record(dict(rec), user_id=owner) is False


def test_postgres_trade_query_sources(postgres_database):
    """The connection-string and psql readers return the same trades, read-only."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from scripts import trade_query as tq
    from stockanalyzer import virtualbook

    owner = AuthService().create_user("query-owner", "correct horse battery staple").id
    position = virtualbook.open_position(
        ticker="MU", trader="sb-mkt", entry=100.0, stop=98.0, target=106.0,
        snapshot={"setup": "Silver bullet"}, now=1_790_000_000.0, user_id=owner)
    virtualbook.close_position(position["id"], 104.0, reason="target_hit",
                               now=1_790_003_600.0, user_id=owner)

    by_url = tq.fetch_url(_POSTGRES_URL, None)
    select_sql = tq.ssh_sql().split(";\n", 1)[1].rstrip().rstrip(";")
    with postgres_database.connect() as conn:
        by_psql = conn.exec_driver_sql(select_sql.replace(":'uname'", "'query-owner'")).scalar_one()
    question = "SELECT ticker, strategy, setup, r, pnl_usd, hold_min FROM closed_trades"
    # 10 shares x $4 = $40, less the $5 fee and 10 x $0.10 execution: $34 = 3.4%, on 2% risk 1.7R
    expected = [("MU", "sb-mkt", "Silver bullet", 1.7, 34.0, 60)]
    assert tq.build(by_url).execute(question).fetchall() == expected
    assert tq.build(by_psql).execute(question).fetchall() == expected

    original = tq.SOURCES["events"]
    tq.SOURCES["events"] = "DELETE FROM trades WHERE user_id = {uid}"
    try:
        with pytest.raises(DBAPIError, match="read-only"):
            tq.fetch_url(_POSTGRES_URL, None)
    finally:
        tq.SOURCES["events"] = original
    with postgres_database.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM trades")).scalar_one() == 1


def test_postgres_daily_report_reads_the_book_and_is_saved(postgres_database):
    from stockanalyzer import dailyreport, virtualbook

    owner = AuthService().create_user("pg-report", "correct horse battery staple").id
    day = date(2026, 12, 8)
    start, _ = dailyreport.day_bounds(day)
    trade = virtualbook.open_position(
        ticker="AAA", trader="bot-GO", entry=100.0, stop=95.0, target=110.0,
        snapshot={"setup": "pullback"}, now=start - 86400, user_id=owner)
    virtualbook.close_position(trade["id"], 110.0, "target_hit", start + 50400, user_id=owner)
    now = pd.Timestamp("2026-12-08 16:31", tz=dailyreport.ET).to_pydatetime()
    dailyreport.write_due(now, lambda tickers: {})
    report = dailyreport.report(day, user_id=owner)
    assert report["updated_at"] == now
    assert [(r["ticker"], r["setup"], r["carried"]) for r in report["closed"]] == [
        ("AAA", "pullback", True)]


def _position(**kw):
    return dict(id="x", ticker="ABC", trader="bot-GO", status="open", kind="immediate",
                opened_ts=1.0, opened="2026-12-07 10:00", activated_ts=1.0, entry=100.0, stop=95.0,
                target=110.0, init_stop=95.0, stake=1000.0, shares=10.0, horizon_days=3,
                fee_usd=5.0, snapshot={"drag_per_share": 0.1}) | kw


def _together(*calls):
    """Run every call at the same moment on its own connection; a deadlock is an error."""
    barrier = Barrier(len(calls))

    def go(call):
        barrier.wait(10)
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [f.result(30) for f in [pool.submit(go, c) for c in calls]]


def test_postgres_two_clients_open_one_position(postgres_database):
    owner = AuthService().create_user("pg-race", "correct horse battery staple").id
    repo = TradeRepository()

    def open_as(trade_id):
        def call():
            try:
                return repo.insert(owner, _position(id=trade_id), reserve_since=0.0)
            except IntegrityError:
                return None
        return call

    for n in range(5):
        won = _together(*(open_as(f"r{n}-{k}") for k in range(4)))
        assert sum(w is not None for w in won) == 1
        [row] = [p for p in repo.list(owner) if p["status"] == "open"]
        # the exit marks and the radar's manage work on the same row while an entry tries again
        closed, managed, again = _together(
            lambda: repo.mark(owner, "ABC", 94.0, 2.0 + n),
            lambda: repo.manage(owner, "ABC", 101.0, None, None, 2.0 + n),
            open_as(f"r{n}-again"))
        repo.mark(owner, "ABC", 94.0, 3.0 + n)
        assert repo.list(owner)[-1]["status"] == "closed"
        with postgres_database.begin() as connection:
            connection.execute(text("DELETE FROM trades"))


def test_postgres_two_marks_close_a_position_once(postgres_database):
    owner = AuthService().create_user("pg-mark", "correct horse battery staple").id
    repo = TradeRepository()
    for n in range(5):
        repo.insert(owner, _position(id=f"m{n}"))
        won = _together(*(lambda k=k: repo.mark(owner, "ABC", 94.0 - k, 2.0) for k in range(4)))
        assert sum(len(w) for w in won) == 1
        assert repo.list(owner)[0]["status"] == "closed"


def test_postgres_broker_ledger_admits_one_client_at_a_time(postgres_database):
    """The second client waits for the first, then finds its unconfirmed order."""
    def client(order):
        def call():
            try:
                with ledger.account_lock("ibkr/paper/PG") as book:
                    ledger.reserve(book, order)
                    return order
            except ValueError as exc:
                return str(exc)
        return call

    results = _together(*(client(f"sa-{k}") for k in range(4)))
    won = [r for r in results if r.startswith("sa-")]
    assert len(won) == 1 and sum("unconfirmed" in r for r in results) == 3
    with ledger.account_lock("ibkr/paper/PG") as book:
        assert book.pending == won[0]
        ledger.acknowledge(book, won[0])
    # None = not reported yet. A reported 0.0 is a confirmed zero and would not be replaced.
    fill = Fill("a", "ABC", "buy", 10, 100 / 3, None, 1.5, "one")
    held = [Position("ABC", 10, 100 / 3)]
    _together(*(lambda: _reconcile(fill, held) for _ in range(4)))
    late = replace(fill, commission=0.37)
    assert _reconcile(late, held) == [late]

    # Four clients make the same correction of a known commission: it is refused as a report,
    # and one of the four writes it.
    with pytest.raises(ValueError, match="correction"):
        _reconcile(replace(fill, commission=2.5), held)

    def correct():
        with ledger.account_lock("ibkr/paper/PG") as book:
            return ledger.correct_commission(book, "one", was=0.37, commission=2.5,
                                             positions=held, ts=2.0, note="statement")
    assert sorted(_together(*(correct for _ in range(4)))) == [False, False, False, True]
    assert _reconcile(late, held) == [replace(fill, commission=2.5)]    # the old report again
    with ledger.account_lock("ibkr/paper/PG") as book:
        assert [e["event_id"] for e in book.events()] == ["fee:one:000:0.37:2.5"]


def _reconcile(fill, held):
    with ledger.account_lock("ibkr/paper/PG") as book:
        return ledger.reconcile(book, [fill], held)


def test_postgres_the_next_worker_waits_for_the_protection_pass(postgres_database, monkeypatch):
    """The real advisory lock: refused while the first worker may still mark, free after."""
    from stockanalyzer import radar_worker as worker

    in_pass, let_go, marked = Event(), Event(), []

    def slow_pass():
        in_pass.set()
        assert let_go.wait(10)
        marked.append(True)
        return []

    monkeypatch.setattr(worker, "protection_pass", slow_pass)
    with worker.worker_lease(postgres_database) as first:
        assert first
        with worker.position_protection(Event(), 0.01) as thread:
            assert in_pass.wait(10)
            with worker.worker_lease(postgres_database) as second:
                assert not second
            Timer(0.3, let_go.set).start()
        assert marked and not thread.is_alive()
    with worker.worker_lease(postgres_database) as second:
        assert second
