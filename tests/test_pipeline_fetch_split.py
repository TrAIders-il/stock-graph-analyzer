"""analyze_ticker reads fresh cached frames on the calling thread, sends only the
timeframes that need the network to the pool, and analyses in timeframe order.
The reports must not depend on which of the two routes a frame came by."""
from __future__ import annotations

import threading

import numpy as np
import pandas as pd
import pytest

from stockanalyzer import pipeline
from stockanalyzer.data.providers import BaseProvider, ProviderError
from stockanalyzer.data.schema import Timeframe


def _bars(seed: int, n: int = 260) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    idx = pd.date_range("2026-01-02", periods=n, freq="B", tz="America/New_York")
    return pd.DataFrame({"open": close - 0.2, "high": close + 1.0, "low": close - 1.0,
                         "close": close, "volume": rng.integers(1e5, 1e6, n)}, index=idx)


class _Provider(BaseProvider):
    name = "fake"

    def __init__(self, fresh: set[Timeframe], broken: set[Timeframe] = frozenset()):
        self.fresh, self.broken = fresh, broken
        self.fetched: list[Timeframe] = []
        self.fetch_threads: set[int] = set()
        self._frames = {tf: _bars(i) for i, tf in enumerate(Timeframe)}

    def cached(self, ticker, timeframe, live_mode=False):
        return self._frames[timeframe].copy() if timeframe in self.fresh else None

    def fetch_cached(self, ticker, timeframe, live_mode=False, notices=None):
        self.fetched.append(timeframe)
        self.fetch_threads.add(threading.get_ident())
        if timeframe in self.broken:
            raise ProviderError(f"no data for {timeframe.value}")
        return self._frames[timeframe].copy()


def _run(monkeypatch, provider):
    monkeypatch.setattr(pipeline, "get_provider", lambda prefer=None: provider)
    return pipeline.analyze_ticker("TEST", include_fundamentals=False)


def test_all_cached_never_fetches_or_starts_a_pool(monkeypatch):
    def _no_pool(*a, **k):
        raise AssertionError("no thread pool is needed when every frame is cached")
    monkeypatch.setattr(pipeline, "ThreadPoolExecutor", _no_pool)
    prov = _Provider(fresh=set(Timeframe))
    res = _run(monkeypatch, prov)
    assert prov.fetched == []
    assert list(res.reports) == list(Timeframe)
    assert res.errors == {}


def test_only_missing_timeframes_go_to_the_network(monkeypatch):
    missing = {Timeframe.D1, Timeframe.Y1}
    prov = _Provider(fresh=set(Timeframe) - missing)
    res = _run(monkeypatch, prov)
    assert set(prov.fetched) == missing and len(prov.fetched) == 2
    assert threading.get_ident() not in prov.fetch_threads
    assert list(res.reports) == list(Timeframe)


def test_reports_do_not_depend_on_the_route(monkeypatch):
    warm = _run(monkeypatch, _Provider(fresh=set(Timeframe)))
    cold = _run(monkeypatch, _Provider(fresh=set()))
    assert list(warm.reports) == list(cold.reports)
    for tf in Timeframe:
        pd.testing.assert_frame_equal(warm.reports[tf].df, cold.reports[tf].df)
        assert warm.reports[tf].meta == cold.reports[tf].meta
    assert warm.verdict == cold.verdict
    assert warm.quote == cold.quote


def test_a_failed_fetch_is_reported_and_the_rest_still_analysed(monkeypatch):
    prov = _Provider(fresh=set(Timeframe) - {Timeframe.D1}, broken={Timeframe.D1})
    res = _run(monkeypatch, prov)
    assert res.errors == {Timeframe.D1.value: "no data for 1D"}
    assert Timeframe.D1 not in res.reports
    assert len(res.reports) == len(Timeframe) - 1


def test_an_unreadable_cache_entry_falls_back_to_fetch_cached(monkeypatch):
    prov = _Provider(fresh=set())
    def _boom(*a, **k):
        raise RuntimeError("cache unreadable")
    prov.cached = _boom
    res = _run(monkeypatch, prov)
    assert len(prov.fetched) == len(Timeframe)
    assert res.errors == {}


@pytest.mark.parametrize("live", [False, True])
def test_cached_matches_what_fetch_cached_would_serve(monkeypatch, live):
    from stockanalyzer.data import cache, providers

    class _P(BaseProvider):
        name = "unit"
        def fetch(self, ticker, timeframe):
            raise AssertionError("must not fetch")

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(cache, "_memory", {})
    p = _P()
    assert p.cached("abc", Timeframe.D1, live_mode=live) is None
    cache.store("unit:ABC:1D", _bars(1))
    got = p.cached("abc", Timeframe.D1, live_mode=live)
    pd.testing.assert_frame_equal(got, p.fetch_cached("abc", Timeframe.D1, live_mode=live))
    assert providers.BaseProvider.cached is type(p).cached


# --- prefetch: fill the cache for several tickers before a loop over them ---

class _Counting(_Provider):
    def __init__(self, fresh_keys: set[tuple[str, Timeframe]], broken=frozenset()):
        super().__init__(fresh=set(), broken=broken)
        self.fresh_keys = fresh_keys
        self.calls: list[tuple[str, Timeframe]] = []

    def cached(self, ticker, timeframe, live_mode=False):
        return self._frames[timeframe].copy() if (ticker, timeframe) in self.fresh_keys else None

    def fetch_cached(self, ticker, timeframe, live_mode=False, notices=None):
        self.calls.append((ticker, timeframe))
        return super().fetch_cached(ticker, timeframe, live_mode, notices)


def test_prefetch_requests_only_what_is_not_cached(monkeypatch):
    fresh = {("AAA", tf) for tf in Timeframe} | {("BBB", Timeframe.Y5)}
    prov = _Counting(fresh)
    monkeypatch.setattr(pipeline, "get_provider", lambda prefer=None: prov)
    asked = pipeline.prefetch(["AAA", "BBB", "BBB"])
    assert asked == len(Timeframe) - 1
    assert sorted(prov.calls, key=str) == sorted(
        [("BBB", tf) for tf in Timeframe if tf is not Timeframe.Y5], key=str)


def test_prefetch_with_everything_cached_starts_no_pool(monkeypatch):
    prov = _Counting({("AAA", tf) for tf in Timeframe})
    monkeypatch.setattr(pipeline, "get_provider", lambda prefer=None: prov)
    monkeypatch.setattr(pipeline, "ThreadPoolExecutor",
                        lambda *a, **k: pytest.fail("no pool needed"))
    assert pipeline.prefetch(["AAA"]) == 0 and prov.calls == []


def test_prefetch_swallows_a_failed_fetch(monkeypatch):
    prov = _Counting(set(), broken={Timeframe.D1})
    monkeypatch.setattr(pipeline, "get_provider", lambda prefer=None: prov)
    assert pipeline.prefetch(["AAA"]) == len(Timeframe)      # no exception
