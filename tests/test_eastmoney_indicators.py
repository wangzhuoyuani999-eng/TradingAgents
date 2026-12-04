"""Eastmoney indicator maths: computed locally from OHLCV, no network.

The vendor exists because Yahoo throttled A-shares and stripped MA/ATR/RSI out
of whole diligence runs (2026-11-30). These tests pin the arithmetic and the
indicator vocabulary so a bad formula cannot silently reach an analyst again.
"""

import numpy as np
import pandas as pd
import pytest

from tradingagents.dataflows.vendors.eastmoney import indicators as em_ind
from tradingagents.dataflows.vendors.eastmoney.indicators import INDICATORS, _series


def _frame(n: int = 260) -> pd.DataFrame:
    """Deterministic synthetic OHLCV: a mild uptrend plus a fixed wobble."""
    idx = np.arange(n, dtype=float)
    close = 10.0 + idx * 0.05 + np.sin(idx / 3.0) * 0.4
    return pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=n).strftime("%Y-%m-%d"),
            "open": close - 0.1,
            "high": close + 0.3,
            "low": close - 0.4,
            "close": close,
            "volume": 1_000_000 + (idx % 7) * 50_000,
        }
    )


@pytest.mark.unit
@pytest.mark.parametrize("indicator", sorted(INDICATORS))
def test_every_advertised_indicator_computes(indicator):
    out = _series(_frame(), indicator)
    assert len(out) == 260
    assert not np.isinf(out.to_numpy(dtype=float)).any()
    # The last value must be a real number for a 260-bar frame.
    assert not pd.isna(out.iloc[-1])


@pytest.mark.unit
def test_unknown_indicator_is_rejected():
    with pytest.raises(ValueError, match="not supported"):
        _series(_frame(), "close_20_sma")


@pytest.mark.unit
def test_sma_equals_rolling_mean_vs_hand_computation():
    df = _frame()
    got = _series(df, "close_50_sma").iloc[-1]
    assert got == pytest.approx(df["close"].tail(50).mean())


@pytest.mark.unit
def test_macd_histogram_is_line_minus_signal():
    df = _frame()
    assert (_series(df, "macdh").iloc[-1]) == pytest.approx(
        _series(df, "macd").iloc[-1] - _series(df, "macds").iloc[-1]
    )


@pytest.mark.unit
def test_bollinger_bands_bracket_the_middle_band():
    df = _frame()
    mid = _series(df, "boll").iloc[-1]
    assert _series(df, "boll_ub").iloc[-1] > mid > _series(df, "boll_lb").iloc[-1]


@pytest.mark.unit
def test_atr_positive_and_scales_with_range():
    quiet, wild = _frame(), _frame()
    wild[["high", "low"]] = wild[["high", "low"]] * np.array([1.3, 0.7])
    assert _series(quiet, "atr").iloc[-1] > 0
    assert _series(wild, "atr").iloc[-1] > _series(quiet, "atr").iloc[-1]


@pytest.mark.unit
def test_rsi_and_mfi_stay_inside_bounds():
    df = _frame()
    for indicator in ("rsi", "mfi"):
        values = _series(df, indicator).dropna()
        assert values.between(0, 100).all()


@pytest.mark.unit
def test_non_cn_symbol_raises_so_the_router_falls_back():
    from tradingagents.dataflows.errors import NoMarketDataError

    with pytest.raises(NoMarketDataError):
        em_ind.get_indicators("AAPL", "rsi", "2026-11-30", 10)
