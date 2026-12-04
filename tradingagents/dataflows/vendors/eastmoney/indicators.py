"""Technical indicators for A-shares, computed locally from Eastmoney OHLCV.

Why this exists: ``technical_indicators`` used to be served by Yahoo alone, and
Yahoo rate-limits (HTTP 429) A-share requests in bursts. One throttled window
was enough to strip every MA/ATR/RSI out of a full diligence run, which the LLM
then had to report as "cannot price the instrument" — a data outage that read
like an investment conclusion.

Eastmoney's kline endpoint already feeds ``get_stock_data`` reliably, so the
same bars are enough to compute the indicator set in-process. Conventions follow
the ``stockstats`` columns name-for-name where the router, tools and prompts
already speak them (``close_50_sma``, ``macd``, ``macds``, ``macdh`` ...), with
the ``_N`` suffixes the prompts use spelled as ``close_10_ema``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

import numpy as np
import pandas as pd

from tradingagents.dataflows.errors import NoMarketDataError

from .client import is_cn_symbol, kline

# Indicator -> (中文口径, 计算说明). Same 13 names the Yahoo/stockstats vendor serves.
INDICATORS: dict[str, str] = {
    "close_50_sma": "50 日简单均线（SMA），中期趋势基准",
    "close_200_sma": "200 日简单均线（SMA），长期趋势基准",
    "close_10_ema": "10 日指数均线（EMA），短线动能基准",
    "macd": "MACD 线 = EMA12 − EMA26",
    "macds": "MACD 信号线 = MACD 的 EMA9",
    "macdh": "MACD 柱 = MACD − 信号线（正为多头动能）",
    "rsi": "RSI(14)，Wilder 平滑；70/30 为超买/超卖阈值",
    "boll": "布林带中轨 = 20 日 SMA",
    "boll_ub": "布林带上轨 = 中轨 + 2×20 日标准差",
    "boll_lb": "布林带下轨 = 中轨 − 2×20 日标准差",
    "atr": "ATR(14)，Wilder 平滑的真实波幅；用于定止损与仓位",
    "vwma": "成交量加权均线（14 日）",
    "mfi": "MFI(14)，资金流量指标；80/20 为超买/超卖阈值",
}

# 200 日均线需要足够长的历史，取 300 根日线保证 200 SMA 不被抽头截断。
_HISTORY_BARS = 300


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _wilder(series: pd.Series, period: int) -> pd.Series:
    """Wilder smoothing — the RSI/ATR convention stockstats uses."""
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


def _frame(symbol: str, as_of_date: str) -> pd.DataFrame:
    end_compact = as_of_date.replace("-", "")
    beg = (datetime.strptime(as_of_date, "%Y-%m-%d") - timedelta(days=520)).strftime("%Y%m%d")
    rows = [r for r in kline(symbol, beg, end_compact) if r["date"] <= as_of_date]
    if not rows:
        raise NoMarketDataError(symbol, symbol, f"no bars up to {as_of_date}")
    df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    return df.tail(max(_HISTORY_BARS, 60))


def _series(df: pd.DataFrame, indicator: str) -> pd.Series:
    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]

    if indicator == "close_50_sma":
        return close.rolling(50, min_periods=50).mean()
    if indicator == "close_200_sma":
        return close.rolling(200, min_periods=200).mean()
    if indicator == "close_10_ema":
        return _ema(close, 10)
    if indicator in ("macd", "macds", "macdh"):
        macd = _ema(close, 12) - _ema(close, 26)
        signal = _ema(macd, 9)
        return {"macd": macd, "macds": signal, "macdh": macd - signal}[indicator]
    if indicator == "rsi":
        delta = close.diff()
        gain = _wilder(delta.clip(lower=0), 14)
        loss = _wilder(-delta.clip(upper=0), 14)
        rs = gain / loss.replace(0, np.nan)
        return (100 - 100 / (1 + rs)).fillna(50.0)
    if indicator in ("boll", "boll_ub", "boll_lb"):
        mid = close.rolling(20, min_periods=20).mean()
        std = close.rolling(20, min_periods=20).std(ddof=0)
        return {"boll": mid, "boll_ub": mid + 2 * std, "boll_lb": mid - 2 * std}[indicator]
    if indicator == "atr":
        prev_close = close.shift()
        tr = pd.concat(
            [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
        ).max(axis=1)
        return _wilder(tr, 14)
    if indicator == "vwma":
        pv = (close * volume).rolling(14, min_periods=14).sum()
        vv = volume.rolling(14, min_periods=14).sum()
        return pv / vv.replace(0, np.nan)
    if indicator == "mfi":
        typical = (high + low + close) / 3
        flow = typical * volume
        up = flow.where(typical.diff() > 0, 0.0).rolling(14, min_periods=14).sum()
        down = flow.where(typical.diff() < 0, 0.0).rolling(14, min_periods=14).sum()
        ratio = up / down.replace(0, np.nan)
        return (100 - 100 / (1 + ratio)).fillna(50.0)

    raise ValueError(
        f"Indicator {indicator} is not supported. Please choose from: {list(INDICATORS)}"
    )


def get_indicators(
    symbol: Annotated[str, "ticker symbol of the company"],
    indicator: Annotated[str, "technical indicator to get the analysis and report of"],
    as_of_date: Annotated[str, "The current trading date you are trading on, YYYY-mm-dd"],
    look_back_days: Annotated[int, "how many days to look back"] = 30,
) -> str:
    """Indicator values over the trailing window, dated on trading days only."""
    if not is_cn_symbol(symbol):
        raise NoMarketDataError(symbol, symbol, "Eastmoney covers A-shares only")

    indicator = (indicator or "").strip().lower()
    if indicator not in INDICATORS:
        raise ValueError(
            f"Indicator {indicator} is not supported. Please choose from: {list(INDICATORS)}"
        )

    datetime.strptime(as_of_date, "%Y-%m-%d")
    df = _frame(symbol, as_of_date)
    values = _series(df, indicator)

    before = (datetime.strptime(as_of_date, "%Y-%m-%d") - timedelta(days=look_back_days)).strftime(
        "%Y-%m-%d"
    )
    window = df["date"] >= before

    lines = []
    for date_str, value in zip(df.loc[window, "date"], values[window]):
        if pd.isna(value):
            lines.append(f"{date_str}: N/A")
        else:
            lines.append(f"{date_str}: {float(value):.4f}")

    if not lines:
        raise NoMarketDataError(symbol, symbol, f"no bars between {before} and {as_of_date}")

    return (
        f"## {indicator} values from {before} to {as_of_date}:\n\n"
        + "\n".join(lines)
        + "\n\n"
        + f"{INDICATORS[indicator]}（来源：Eastmoney 前复权日线本地计算，口径对齐 stockstats）"
    )
