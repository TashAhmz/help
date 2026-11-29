"""Intraday recent-swing liquidity-sweep / rejection proxy.

This is an OHLC pattern approximation: candles cannot identify actual resting
orders or prove that institutional liquidity was swept.
"""

from __future__ import annotations

import pandas as pd

from strategy.session_utils import session_for_timestamp


def generate_signals(
    df: pd.DataFrame,
    *,
    windows: tuple[dict, ...],
    lookback: int = 20,
    sweep_buffer_atr: float = 0.05,
    min_wick_fraction: float = 0.30,
    wick_to_body: float = 1.20,
    long_rsi_max: float = 48.0,
    short_rsi_min: float = 52.0,
    max_signals_per_session_day: int = 1,
) -> pd.DataFrame:
    required = {"open", "high", "low", "close", "atr_14", "rsi_14"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("Data must have a timezone-aware DatetimeIndex")
    if lookback < 5 or sweep_buffer_atr < 0:
        raise ValueError("Invalid sweep lookback or buffer")
    if not 0 < min_wick_fraction < 1 or wick_to_body <= 0:
        raise ValueError("Invalid wick-rejection thresholds")
    if not 0 < long_rsi_max < 50 or not 50 < short_rsi_min < 100:
        raise ValueError("RSI thresholds must straddle 50")

    result = df.sort_index().copy()
    result.index = result.index.tz_convert("UTC")
    if result.index.has_duplicates:
        raise ValueError("Data contains duplicate timestamps")

    # Previous swing levels exclude the current candle to avoid look-ahead.
    prior_high = result["high"].rolling(lookback, min_periods=lookback).max().shift(1)
    prior_low = result["low"].rolling(lookback, min_periods=lookback).min().shift(1)
    result["prior_swing_high"] = prior_high
    result["prior_swing_low"] = prior_low
    result["signal"] = "HOLD"
    result["session_name"] = ""
    result["signal_family"] = "LIQUIDITY_SWEEP_REVERSAL"

    used: dict[tuple[object, str], int] = {}

    for timestamp, row in result.iterrows():
        session = session_for_timestamp(timestamp, windows)
        if session is None:
            continue

        key = (timestamp.date(), session)
        if used.get(key, 0) >= max_signals_per_session_day:
            continue

        values = [
            row["open"], row["high"], row["low"], row["close"],
            row["atr_14"], row["rsi_14"], row["prior_swing_high"],
            row["prior_swing_low"],
        ]
        if any(pd.isna(value) for value in values):
            continue

        open_price = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        atr = float(row["atr_14"])
        if atr <= 0 or high <= low:
            continue

        body = abs(close - open_price)
        candle_range = high - low
        upper_wick = high - max(open_price, close)
        lower_wick = min(open_price, close) - low
        buffer_price = sweep_buffer_atr * atr

        # Sweep below a recent swing low, then reclaim it with a bullish body
        # and a meaningful lower rejection wick.
        bullish_sweep = (
            low < float(row["prior_swing_low"]) - buffer_price
            and close > float(row["prior_swing_low"])
            and close > open_price
            and lower_wick / candle_range >= min_wick_fraction
            and lower_wick >= max(body * wick_to_body, 1e-12)
            and float(row["rsi_14"]) <= long_rsi_max
        )

        bearish_sweep = (
            high > float(row["prior_swing_high"]) + buffer_price
            and close < float(row["prior_swing_high"])
            and close < open_price
            and upper_wick / candle_range >= min_wick_fraction
            and upper_wick >= max(body * wick_to_body, 1e-12)
            and float(row["rsi_14"]) >= short_rsi_min
        )

        if bullish_sweep:
            result.at[timestamp, "signal"] = "BUY"
        elif bearish_sweep:
            result.at[timestamp, "signal"] = "SELL"
        else:
            continue

        result.at[timestamp, "session_name"] = session
        used[key] = used.get(key, 0) + 1

    return result
