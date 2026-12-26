from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from scripts import archive_bars
from stockanalyzer.auth import AuthError, AuthService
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
    assert {t["id"]: t for t in vb.load(user_id=owner)}[managed["id"]]["stop"] == 100.02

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
    expected = [("MU", "sb-mkt", "Silver bullet", 1.75, 35.0, 60)]  # net of the $5 fee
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
