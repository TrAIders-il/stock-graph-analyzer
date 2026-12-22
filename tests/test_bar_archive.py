"""The 5-minute archive: nothing twice, finished sessions only, splits, resuming."""
from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine, inspect, text

from scripts import archive_bars
from stockanalyzer import bar_archive as ba
from stockanalyzer.db.models import OhlcvBar
from stockanalyzer.db.repositories.bar_archive import BarArchiveRepository
from stockanalyzer.db.session import bound_engine, session_scope

FIRST, TARGET = date(2026, 3, 2), date(2026, 7, 31)


class FakeHttp:
    """Twelve Data for one symbol: 78 bars per scheduled session, 100.0 unless scaled."""

    def __init__(self, first=FIRST, last=TARGET):
        self.first, self.last, self.scale = first, last, 1.0
        self.calls, self.replies = [], []

    def get(self, url, params, headers, timeout):
        self.calls.append((url.rsplit("/", 1)[1], params))
        assert "apikey" not in params
        body = self.replies.pop(0) if self.replies else self._answer(url, params)
        return type("R", (), {"json": lambda _self: body})()

    def _answer(self, url, params):
        if url.endswith("earliest_timestamp"):
            return {"datetime": f"{self.first} 09:30:00"}
        lo = max(self.first, date.fromisoformat(params["start_date"][:10]))
        hi = min(self.last, date.fromisoformat(params["end_date"][:10]))
        rows = []
        for day in pd.date_range(lo, hi):
            if not ba.is_trading_day(day.date()):
                continue
            for ts in pd.date_range(f"{day.date()} 09:30", f"{day.date()} 15:55",
                                    freq="5min", tz=ba.ET).tz_convert("UTC"):
                price = str(100.0 * self.scale)
                rows.append({"datetime": ts.strftime("%Y-%m-%d %H:%M:%S"), "open": price,
                             "high": price, "low": price, "close": price, "volume": "10"})
        return {"values": rows} if rows else {
            "status": "error", "code": 400, "message": "No data is available on the dates"}


def client(http, budget=100):
    return ba.TwelveDataHistory("key", budget=budget, http=http, sleep=lambda _s: None)


@pytest.fixture()
def repo(book_db):
    return BarArchiveRepository()


def test_backfill_then_a_saved_ticker_costs_no_request(repo):
    http = FakeHttp()
    done = ba.update("sndk", client(http), repo, TARGET)
    assert (done.status, done.covered_through) == ("saved", TARGET)
    bars = ba.load("SNDK")
    cov = ba.coverage(bars, FIRST, TARGET)
    assert not cov["missing"] and not cov["thin"]
    assert str(bars.index.tz) == ba.ET and len(bars) == done.bars

    before = len(http.calls)
    again = ba.update("SNDK", client(http), repo, TARGET)
    assert (again.status, again.requests, len(http.calls)) == ("up_to_date", 0, before)


def test_new_session_costs_one_request_and_keeps_the_old_bars(repo):
    http = FakeHttp()
    ba.update("SNDK", client(http), repo, date(2026, 7, 30))
    n = len(ba.load("SNDK"))
    step = ba.update("SNDK", client(http), repo, TARGET)
    assert (step.status, step.requests) == ("saved", 1)
    assert len(ba.load("SNDK")) == n + 78


def test_budget_stops_a_backfill_and_the_next_run_resumes(repo):
    http = FakeHttp()
    cut = ba.update("SNDK", client(http, budget=2), repo, TARGET)
    assert cut.status == "partial" and FIRST < cut.covered_through < TARGET
    http.calls.clear()
    assert ba.update("SNDK", client(http), repo, TARGET).status == "saved"
    assert http.calls[0][1]["start_date"].startswith(str(cut.covered_through))
    assert not ba.coverage(ba.load("SNDK"), FIRST, TARGET)["missing"]


def test_split_replaces_the_whole_history(repo):
    http = FakeHttp()
    ba.update("SNDK", client(http), repo, date(2026, 7, 30))
    http.scale = 0.1
    # Not enough requests for a refetch: the stored history stays as it was.
    short = ba.update("SNDK", client(http, budget=1), repo, TARGET)
    assert short.status == "partial" and set(ba.load("SNDK")["close"]) == {100.0}
    done = ba.update("SNDK", client(http), repo, TARGET)
    assert "split" in done.note and set(ba.load("SNDK")["close"]) == {10.0}
    assert not ba.coverage(ba.load("SNDK"), FIRST, TARGET)["missing"]


def test_late_provider_is_partial_and_retried(repo):
    http = FakeHttp(last=date(2026, 7, 30))
    late = ba.update("SNDK", client(http), repo, TARGET)
    assert (late.status, late.covered_through) == ("partial", date(2026, 7, 30))
    http.last = TARGET
    assert ba.update("SNDK", client(http), repo, TARGET).status == "saved"


def test_minute_limit_waits_and_daily_limit_stops(repo):
    http = FakeHttp()
    http.replies = [{"status": "error", "code": 429, "message": "limit for the current minute"}]
    assert ba.update("SNDK", client(http), repo, TARGET).status == "saved"
    http.replies = [{"status": "error", "code": 429, "message": "out of API credits for the day"}]
    stop = ba.update("NVDA", client(http), repo, TARGET)
    assert stop.status == "partial" and stop.requests == 1


def test_bad_symbol_fails_without_storing(repo):
    http = FakeHttp()
    http.replies = [{"status": "error", "code": 404, "message": "symbol not found"}]
    assert ba.update("NOPE", client(http), repo, TARGET).status == "failed"
    assert repo.states() == {}


@pytest.mark.parametrize("now, expected", [
    ("2026-12-22 14:27", date(2026, 12, 21)),       # session still open
    ("2026-12-22 16:10", date(2026, 12, 21)),       # closed, not settled
    ("2026-12-22 16:30", date(2026, 12, 22)),
    ("2026-12-24 13:30", date(2026, 12, 24)),       # early close
    ("2026-12-25 18:00", date(2026, 12, 24)),       # Christmas
    ("2026-04-05 12:00", date(2026, 4, 2)),         # Easter Sunday, after Good Friday
])
def test_last_finished_session(now, expected):
    assert ba.last_finished_session(pd.Timestamp(now, tz=ba.ET)) == expected


def test_holidays_the_exchange_observes():
    closed = [date(2021, 12, 24), date(2022, 6, 20), date(2023, 1, 2), date(2026, 7, 3)]
    opened = [date(2021, 6, 18), date(2021, 12, 31), date(2025, 7, 3)]
    assert not any(map(ba.is_trading_day, closed)) and all(map(ba.is_trading_day, opened))


def test_archive_leaves_the_rolling_cache_alone(repo):
    ba.update("SNDK", client(FakeHttp()), repo, TARGET)
    with session_scope() as s:
        assert s.query(OhlcvBar).count() == 0


def test_running_total_volume_is_repaired_on_read_and_kept_raw(repo):
    ba.update("SNDK", client(FakeHttp()), repo, TARGET)
    bars = ba.load("SNDK", TARGET, TARGET)
    bars.iloc[0, 4] = 100.0                     # a normal heavy open
    bars.iloc[20, 4] = bars.iloc[21, 4] = 290.0     # two running totals in a row
    bars.iloc[40, 4] = 80.0                     # a real burst: small next to the day
    repo.save("SNDK", bars, first_available=FIRST, covered_through=TARGET)
    volume = ba.load("SNDK", TARGET, TARGET)["volume"]
    assert [volume.iloc[i] for i in (0, 20, 21, 40)] == [100.0, 10.0, 10.0, 80.0]
    assert ba.load("SNDK", TARGET, TARGET, raw=True)["volume"].iloc[20] == 290.0


def test_daily_updates_held_tickers_then_adds_new_ones(repo, book_db, tmp_path, monkeypatch):
    listing = tmp_path / "tickers.txt"
    listing.write_text("NVDA INTC  # first\nSNDK\nQQQ\n", encoding="utf-8")
    monkeypatch.setattr(archive_bars, "wanted",
                        lambda engine, _w=archive_bars.wanted: _w(engine, listing))
    http = FakeHttp()
    ba.update("SNDK", client(http), repo, date(2026, 7, 30))
    done = archive_bars.daily(book_db, client(http), repo, new=2, target=TARGET)
    assert [r.ticker for r in done] == ["SNDK", "NVDA", "INTC"]
    again = archive_bars.daily(book_db, client(http), repo, new=0, target=TARGET)
    assert {r.requests for r in again} == {0}


def test_init_makes_two_tables_but_never_touches_an_app_database(tmp_path):
    own = create_engine(f"sqlite:///{tmp_path / 'own.db'}")
    archive_bars.init(own)
    assert set(inspect(own).get_table_names()) == {"archived_bars", "bar_archive_state"}
    app = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    with app.begin() as c:
        c.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
    with pytest.raises(archive_bars.NotConfigured):
        archive_bars.init(app)
    assert inspect(app).get_table_names() == ["alembic_version"]


def test_export_moves_the_archive_to_another_database(repo, tmp_path, capsys):
    http = FakeHttp()
    http.scale = 1 / 3                              # a price that needs every digit
    ba.update("SNDK", client(http), repo, TARGET)
    ba.update("NVDA", client(http), repo, TARGET)
    out = tmp_path / "export"
    archive_bars.export(repo, out)
    source = repo.load("SNDK")

    other = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    archive_bars.init(other)
    with bound_engine(other):
        # An older copy at a pre-split price: replaced whole, never mixed.
        old = source.iloc[:200] * 8
        repo.save("SNDK", old, first_available=FIRST, covered_through=date(2026, 3, 4))
        assert archive_bars.import_(repo, out)
        pd.testing.assert_frame_equal(repo.load("SNDK"), source)
        assert repo.states()["NVDA"] == {"first_available": FIRST, "covered_through": TARGET}
        # The next daily run has nothing to download, and a second import writes nothing.
        assert ba.update("SNDK", client(http), repo, TARGET).requests == 0
        capsys.readouterr()
        assert archive_bars.import_(repo, out)
        assert capsys.readouterr().out.count("already saved") == 2


def test_import_refuses_damaged_or_unfinished_exports(repo, tmp_path):
    ba.update("SNDK", client(FakeHttp()), repo, TARGET)
    archive_bars.export(repo, tmp_path)
    (tmp_path / "SNDK.csv.gz").write_bytes(b"cut")
    other = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    archive_bars.init(other)
    with bound_engine(other):
        assert not archive_bars.import_(repo, tmp_path)
        assert repo.states() == {}
        (tmp_path / "manifest.json").unlink()
        with pytest.raises(archive_bars.NotConfigured):
            archive_bars.import_(repo, tmp_path)


def test_missing_setting_never_falls_back_to_the_app_database(monkeypatch, capsys):
    monkeypatch.delenv("BAR_ARCHIVE_URL", raising=False)
    monkeypatch.setattr(archive_bars, "dotenv_values", lambda _p: {})
    monkeypatch.setenv("DATABASE_URL", "postgresql://app/db")
    assert archive_bars.main(["status"]) == 2
    assert "BAR_ARCHIVE_URL" in capsys.readouterr().err
