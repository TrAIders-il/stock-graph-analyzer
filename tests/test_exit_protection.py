"""Open positions keep their exits whatever happens to the radar: no plan, a failed provider,
a restart after the close, an early close or two workers marking at once."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from stockanalyzer import radar_worker as worker, virtualbook
from tests.conftest import looked_up

ET = "America/New_York"


def _at(text):
    return pd.Timestamp(text, tz=ET)


def _open(owner, ticker="AAA", when="2026-12-23 11:00", trader="bot-gap-mgd", **kw):
    looked_up(owner, ticker)
    row = virtualbook.open_position(**{**dict(
        ticker=ticker, trader=trader, entry=100, stop=98, target=104, horizon_days=1,
        now=_at(when).timestamp(), user_id=owner), **kw})
    assert row is not None
    return row


def _row(owner, ticker="AAA"):
    [row] = [r for r in virtualbook.load(user_id=owner) if r["ticker"] == ticker]
    return row


class Provider:
    """The forming five-minute bar of each ticker, or the exception it raises."""
    def __init__(self, now, **prices):
        self.now, self.prices, self.reads = now, prices, []

    def fetch_cached(self, ticker, timeframe, live_mode=False):
        self.reads.append(ticker)
        price = self.prices[ticker]
        if isinstance(price, Exception):
            raise price
        px, age = price if isinstance(price, tuple) else (price, 0)
        idx = pd.DatetimeIndex([self.now.floor("5min") - pd.Timedelta(minutes=age)])
        return pd.DataFrame({"close": [px]}, index=idx)


def test_a_stop_is_honoured_without_a_radar_plan_or_assignment(owner):
    _open(owner)
    now = _at("2026-12-23 11:07")
    assert worker.protection_pass(Provider(now, AAA=97.0), now) == []
    row = _row(owner)
    assert row["close_reason"] == "stop_hit" and row["exit_price"] == 97.0


def test_one_failed_symbol_never_blocks_the_others(owner):
    for ticker in ("AAA", "BBB", "CCC"):
        _open(owner, ticker)
    now = _at("2026-12-23 11:07")
    provider = Provider(now, AAA=RuntimeError("provider down"), BBB=97.5, CCC=(97.0, 15))
    # AAA failed and CCC is fifteen minutes old: both are named, neither is guessed.
    assert worker.protection_pass(provider, now) == ["AAA", "CCC"]
    assert _row(owner, "BBB")["close_reason"] == "stop_hit"
    assert _row(owner, "AAA")["status"] == _row(owner, "CCC")["status"] == "open"


def test_one_owners_failed_mark_does_not_skip_the_next(owner, monkeypatch):
    _open(owner, "AAA")
    _open(owner, "BBB")
    real = virtualbook.mark

    def mark(ticker, *a, **kw):
        if ticker == "AAA":
            raise RuntimeError("database busy")
        return real(ticker, *a, **kw)
    monkeypatch.setattr(virtualbook, "mark", mark)
    now = _at("2026-12-23 11:07")
    assert worker.protection_pass(Provider(now, AAA=97.0, BBB=97.0), now) == ["AAA"]
    assert _row(owner, "BBB")["close_reason"] == "stop_hit"


def test_nothing_trades_outside_the_regular_session(owner):
    _open(owner)
    now = _at("2026-12-23 17:00")
    provider = Provider(now, AAA=50.0)
    assert worker.protection_pass(provider, now) == [] and provider.reads == []
    assert _row(owner)["status"] == "open"


@pytest.mark.parametrize("opened,before,due", [
    ("2026-12-23 11:00", "2026-12-23 15:54", "2026-12-23 15:55"),       # an ordinary day
    ("2026-12-18 11:00", "2026-12-18 15:54", "2026-12-18 15:58"),       # a Friday
    ("2026-12-24 11:00", "2026-12-24 12:54", "2026-12-24 12:58"),       # an early close
])
def test_day_trades_are_flat_before_the_exchange_closes(owner, opened, before, due):
    _open(owner, when=opened)
    for clock, status in ((before, "open"), (due, "closed")):
        now = _at(clock)
        worker.protection_pass(Provider(now, AAA=101.0), now)
        assert _row(owner)["status"] == status, clock
    row = _row(owner)
    assert row["close_reason"] == "eod" and row["exit_price"] == 101.0
    assert row["closed_ts"] == _at(due).timestamp()


def test_a_late_restart_closes_yesterdays_day_trade_at_the_first_real_price(owner):
    """The worker was down over the close. The missed exit is booked when a price exists
    again, at that price and time. It is not backdated to 15:55."""
    _open(owner)
    now = _at("2026-12-24 09:31")
    worker.protection_pass(Provider(now, AAA=99.0), now)
    row = _row(owner)
    assert row["close_reason"] == "eod" and row["exit_price"] == 99.0
    assert row["closed_ts"] == now.timestamp()


@pytest.mark.parametrize("last,first", [("2026-12-24 12:54", "2026-12-24 12:55"),
                                        ("2026-12-23 15:54", "2026-12-23 15:55")])
def test_no_entry_whose_first_bar_is_the_flattening_bar(owner, last, first):
    kw = dict(ticker="AAA", trader="bot-gap-mgd", entry=100, stop=98, target=104,
              horizon_days=1, user_id=owner)
    assert virtualbook.open_position(**kw, now=_at(first).timestamp()) is None
    assert virtualbook.open_position(**kw, now=_at(last).timestamp()) is not None


def test_two_marks_at_once_close_a_position_once(owner):
    _open(owner)
    now = _at("2026-12-23 11:07").timestamp()
    gate = threading.Barrier(2)

    def mark(_):
        gate.wait()
        return virtualbook.mark("AAA", 97.0, now=now, user_id=owner)
    with ThreadPoolExecutor(2) as pool:
        closed = [row for rows in pool.map(mark, range(2)) for row in rows]
    assert len(closed) == 1
    row = _row(owner)
    assert row["close_reason"] == "stop_hit" and row["pnl_usd"] == closed[0]["pnl_usd"]


def test_the_protection_thread_beats_only_after_it_read_the_book(monkeypatch):
    """The radar loop can be alive while exits are not serviced. That must be visible."""
    stop, beats, calls = threading.Event(), [], []

    def one_pass():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database down")
        stop.set()
        return ["AAA"]
    monkeypatch.setattr(worker, "protection_pass", one_pass)
    worker.protect_positions(stop, 0.01, beat=lambda: beats.append(len(calls)))
    assert calls == [1, 1] and beats == [2]


def test_a_missing_plan_still_marks_the_position(owner, monkeypatch):
    """``process_analysis`` services the exit before it looks for a plan."""
    _open(owner)
    monkeypatch.setattr(worker.swingwatch, "assignment_is_active", lambda *a, **k: True)
    monkeypatch.setattr(worker, "build_radar_plan", lambda result: None)
    now = _at("2026-12-23 11:07")
    result = NS(quote=NS(price=97.0, observed_ts=now.timestamp()))
    report = worker.process_analysis(owner, "AAA", result, now.to_pydatetime())
    assert report.changed == 1 and _row(owner)["close_reason"] == "stop_hit"


@pytest.mark.parametrize("lost, report", [
    ("removed before the scan", (0, 0, 0)),
    ("removed during the scan", (1, 1, 0)),
    ("analysis failed", (1, 0, 1)),
])
def test_a_held_position_outlives_its_place_on_the_radar(owner, lost, report):
    """The radar loses the stock while it is under its stop. The radar cycle then does nothing
    for it, and the protection pass, which reads the book and not the radar, sells it."""
    from stockanalyzer import swingwatch
    from stockanalyzer.db.repositories.swingwatch import SwingWatchRepository
    _open(owner)
    swingwatch.add("AAA", user_id=owner)
    now = _at("2026-12-23 11:07")

    def analyze(ticker):
        if lost == "analysis failed":
            raise RuntimeError("no data")
        swingwatch.remove(ticker, user_id=owner)
        return NS(quote=NS(price=97.0, observed_ts=now.timestamp()), reports={})
    if lost == "removed before the scan":
        swingwatch.remove("AAA", user_id=owner)
    done = worker.run_cycle(SwingWatchRepository(), analyze=analyze,
                            process=worker.process_analysis, clock=now.to_pydatetime)
    assert (done.assignments, done.tickers_analyzed, done.failures) == report
    assert _row(owner)["status"] == "open"
    assert worker.protection_pass(Provider(now, AAA=97.0), now) == []
    row = _row(owner)
    assert (row["close_reason"], row["exit_price"]) == ("stop_hit", 97.0)


# --------------------------------------------------------------------------- prices in order
def _print(price, when):
    from stockanalyzer.data.schema import Print
    return Print(price, _at(when).timestamp())


def test_an_older_print_never_acts_after_a_newer_one(owner):
    now = _at("2026-12-23 11:04").timestamp()
    _open(owner, quote_ts=_at("2026-12-23 10:59:50").timestamp())
    assert virtualbook.mark("AAA", _print(97.0, "2026-12-23 10:59"), now=now, user_id=owner) == []
    virtualbook.mark("AAA", _print(101.0, "2026-12-23 11:03"), now=now, user_id=owner)
    # the app read this one before, and is only now ready to use it
    assert virtualbook.mark("AAA", _print(97.0, "2026-12-23 11:02"), now=now, user_id=owner) == []
    virtualbook.manage("AAA", _print(103.0, "2026-12-23 11:02"), now=now, user_id=owner)
    row = _row(owner)
    assert (row["status"], row["mfe_pct"], row["last_mark_ts"]) == (
        "open", 0, _at("2026-12-23 11:03").timestamp())
    (closed,) = virtualbook.mark("AAA", _print(97.0, "2026-12-23 11:03"), now=now, user_id=owner)
    assert closed["close_reason"] == "stop_hit"                 # the same second counts


def test_a_symbol_is_watched_only_while_its_last_print_is_recent(owner):
    """The radar marked it inside this bar and then lost the symbol. The bar's own price can't
    be shown to be newer, so after a while the position is reported, not assumed safe."""
    _open(owner)
    virtualbook.mark("AAA", _print(101.0, "2026-12-23 11:06"),
                     now=_at("2026-12-23 11:06").timestamp(), user_id=owner)
    soon, later, next_bar = (_at(f"2026-12-23 {t}") for t in ("11:07", "11:08", "11:10"))
    assert worker.protection_pass(Provider(soon, AAA=97.0), soon) == []
    assert _row(owner)["status"] == "open"
    assert worker.protection_pass(Provider(later, AAA=97.0), later) == ["AAA"]
    assert worker.protection_pass(Provider(next_bar, AAA=97.0), next_bar) == []
    assert _row(owner)["close_reason"] == "stop_hit"


def test_a_live_worker_still_names_the_symbols_it_cannot_price(owner, monkeypatch):
    from stockanalyzer import workerstatus
    from stockanalyzer.ui import info
    monkeypatch.setattr(workerstatus, "_started", False)
    workerstatus.beat()
    stop = threading.Event()
    monkeypatch.setattr(worker, "protection_pass", lambda: stop.set() or ["CCC", "AAA"])
    worker.protect_positions(stop, 0.01)
    status = {**workerstatus.current(), "phase": "regular"}
    summary = info.worker_summary(status)
    assert summary["state"] == "running" and status["unwatched"] == ["AAA", "CCC"]
    assert any("No fresh price for AAA, CCC" in line for line in summary["lines"])


def test_a_price_keeps_its_time_through_a_copy():
    import copy
    import pickle
    price = _print(97.0, "2026-12-23 11:02")
    for same in (copy.deepcopy(price), pickle.loads(pickle.dumps(price))):
        assert same == 97.0 and same.observed_ts == price.observed_ts
    assert type(price + 1) is float
