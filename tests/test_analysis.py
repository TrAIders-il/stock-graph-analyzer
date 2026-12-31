"""Golden-data tests: build synthetic OHLCV with a known shape and assert the
right detector fires with the right direction.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from stockanalyzer.analysis.engine import analyze_timeframe
from stockanalyzer.analysis.signals import Direction
from stockanalyzer.analysis.trend import detect_trend, find_swings
from stockanalyzer.data.schema import validate_ohlcv


def _frame(closes: list[float], vol: float = 1_000_000.0) -> pd.DataFrame:
    """Build a clean OHLCV frame from a close path (small symmetric wicks)."""
    idx = pd.date_range("2024-01-01", periods=len(closes), freq="D")
    closes = np.array(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    highs = np.maximum(opens, closes) + 0.5
    lows = np.minimum(opens, closes) - 0.5
    df = pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes,
         "volume": np.full(len(closes), vol)},
        index=idx,
    )
    return validate_ohlcv(df)


def test_validate_ohlcv_rejects_empty():
    with pytest.raises(ValueError):
        validate_ohlcv(pd.DataFrame())


def test_uptrend_detected():
    # Rising zig-zag → higher highs and higher lows.
    path = []
    base = 100.0
    for i in range(8):
        base += 5
        path += [base, base - 2, base + 1, base - 1]
    df = _frame(path)
    sig = detect_trend(df)
    assert sig.direction == Direction.BULL


def test_downtrend_detected():
    path = []
    base = 200.0
    for i in range(8):
        base -= 5
        path += [base, base + 2, base - 1, base + 1]
    df = _frame(path)
    sig = detect_trend(df)
    assert sig.direction == Direction.BEAR


def test_find_swings_nonempty():
    df = _frame([10, 12, 11, 14, 9, 15, 8, 16, 7, 17])
    swings = find_swings(df, order=1)
    assert any(s.kind == "high" for s in swings)
    assert any(s.kind == "low" for s in swings)


def test_double_top_is_bearish():
    # Up to a peak, down to a trough, back to a similar peak, then break below trough.
    path = (
        list(np.linspace(100, 130, 12))
        + list(np.linspace(130, 110, 8))      # trough ~110
        + list(np.linspace(110, 129.5, 8))    # second peak ~ first
        + list(np.linspace(129.5, 104, 10))   # break below neckline
    )
    df = _frame(path)
    rep = analyze_timeframe(df, order=2)
    names = [s.name for s in rep.signals]
    assert "double_top" in names
    dt = next(s for s in rep.signals if s.name == "double_top")
    assert dt.direction == Direction.BEAR


def test_engine_runs_and_scores():
    df = _frame(list(np.linspace(50, 80, 60)))
    rep = analyze_timeframe(df)
    assert -1.0 <= rep.bias_score <= 1.0
    assert rep.trend.direction == Direction.BULL  # steady rise
    assert "last_close" in rep.meta


def test_rsi_bounds():
    from stockanalyzer.analysis.indicators import rsi

    df = _frame(list(np.linspace(10, 50, 40)))
    r = rsi(df["close"]).dropna()
    assert (r >= 0).all() and (r <= 100).all()


def test_rsi_warm_up_flat_and_one_way_windows():
    from stockanalyzer.analysis.indicators import rsi

    rising = rsi(pd.Series(np.linspace(10, 50, 40)))
    assert rising.iloc[:14].isna().all() and (rising.iloc[14:] == 100).all()
    assert (rsi(pd.Series(np.linspace(50, 10, 40))).iloc[14:] == 0).all()
    assert (rsi(pd.Series([25.0] * 40)).iloc[14:] == 50).all()
    # Wilder's own smoothing, by hand
    closes = pd.Series(np.random.default_rng(3).normal(0, 1, 60).cumsum() + 100)
    change = closes.diff().dropna()
    assert rsi(closes).iloc[-1] == pytest.approx(
        100 - 100 / (1 + _wilder(change.clip(lower=0)) / _wilder(-change.clip(upper=0))))


@pytest.mark.parametrize("changes, first", [
    ([0] * 14, 50),                             # never moved
    ([1] * 14, 100), ([0] * 13 + [1], 100),     # no loss
    ([-1] * 14, 0), ([0] * 13 + [-1], 0),       # no gain
    ([1] * 13 + [-1], 100 * 13 / 14)])          # one loss ends the 100
def test_the_first_rsi_comes_with_the_fourteenth_change(changes, first):
    from stockanalyzer.analysis.indicators import rsi

    closes = pd.Series(np.cumsum([100.0, *changes]))
    assert rsi(closes.iloc[:14]).isna().all()               # 13 changes
    got = rsi(closes)
    assert got.iloc[:14].isna().all() and got.iloc[14] == pytest.approx(first)


def test_a_high_inside_the_rsi_warm_up_is_no_divergence():
    """One way the old warm-up reached a plan: a first high read as RSI 100 made a later, higher
    high look weaker, a bearish signal out of nothing."""
    from stockanalyzer.analysis.indicator_signals import _rsi_divergence
    from stockanalyzer.analysis.indicators import rsi

    df = _frame([*range(100, 108), *range(106, 102, -1), *range(104, 116), 114, 113, 112])
    df["rsi"] = rsi(df["close"])
    assert _rsi_divergence(df) is None
    df["rsi"] = df["rsi"].fillna(100.0)                     # as it read before
    assert _rsi_divergence(df).name == "rsi_bearish_divergence"


def _wilder(x):
    avg = x.iloc[0]
    for v in x.iloc[1:]:
        avg += (v - avg) / 14
    return avg


def test_an_rsi_of_zero_is_oversold_not_missing():
    from stockanalyzer.explain.swing import _last

    df = pd.DataFrame({"rsi": [np.nan, 40.0, 0.0]})
    assert _last(df, "rsi", 50.0) == 0.0
    assert _last(df.iloc[:1], "rsi", 50.0) == 50.0


def test_volume_and_band_conventions_are_frozen():
    """Another convention is an algorithm change: thresholds were set on these."""
    from stockanalyzer.analysis.indicators import bollinger, relative_volume

    volume = pd.DataFrame({"volume": [100.0] * 19 + [154.05]})
    assert relative_volume(volume, 20) == pytest.approx(1.5, abs=.001)      # not 1.54
    close = pd.Series(np.arange(20, dtype=float))
    band = bollinger(close, 20, 2.0).iloc[-1]
    assert (band["upper"] - band["mid"]) / 2 == pytest.approx(close.std(ddof=1))
