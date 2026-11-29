"""Intraday volatility/momentum expansion through prior-range breakout.

Uses only current completed-candle information and shifted rolling reference
levels. MT5 tick volume is used as a relative activity proxy.
"""

from __future__ import annotations

import pandas as pd

from strategy.session_utils import session_for_timestamp


def generate_signals(
    df: pd.DataFrame,
    *,
    windows: tuple[dict, ...],
    lookback: int = 20,
    atr_baseline_lookback: int = 48,
    atr_expansion_ratio: float = 1.03,
    min_body_fraction: float = 0.55,
    min_relative_tick_volume: float = 1.00,
    long_rsi_min: float = 55.0,
    short_rsi_max: float = 45.0,
    breakout_buffer_atr: float = 0.02,
    max_signals_per_session_day: int = 1,
) -> pd.DataFrame:
    required = {
        "open", "high", "low", "close", "ema_20", "ema_50",
        "ema_200", "rsi_14", "atr_14", "volume",
    }
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("Data must have a timezone-aware DatetimeIndex")
    if lookback < 5 or atr_baseline_lookback < 10:
        raise ValueError("Lookback periods are too short")
    if atr_expansion_ratio <= 0 or not 0 < min_body_fraction <= 1:
        raise ValueError("Invalid expansion or candle-body threshold")
    if min_relative_tick_volume <= 0 or breakout_buffer_atr < 0:
        raise ValueError("Invalid relative volume or breakout buffer")
    if not 50 < long_rsi_min < 100 or not 0 < short_rsi_max < 50:
        raise ValueError("RSI thresholds must straddle 50")

    result = df.sort_index().copy()
    result.index = result.index.tz_convert("UTC")
    if result.index.has_duplicates:
        raise ValueError("Data contains duplicate timestamps")

    prior_high = result["high"].rolling(lookback, min_periods=lookback).max().shift(1)
    prior_low = result["low"].rolling(lookback, min_periods=lookback).min().shift(1)
    atr_baseline = result["atr_14"].rolling(
        atr_baseline_lookback,
        min_periods=max(10, atr_baseline_lookback // 2),
    ).median().shift(1)
    volume_baseline = result["volume"].rolling(
        lookback, min_periods=lookback
    ).mean().shift(1)

    result["prior_range_high"] = prior_high
    result["prior_range_low"] = prior_low
    result["atr_expansion_ratio"] = result["atr_14"] / atr_baseline
    result["relative_tick_volume"] = result["volume"] / volume_baseline.replace(0, float("nan"))
    result["signal"] = "HOLD"
    result["session_name"] = ""
    result["signal_family"] = "MOMENTUM_EXPANSION"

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
            row["ema_20"], row["ema_50"], row["ema_200"], row["rsi_14"],
            row["atr_14"], row["atr_expansion_ratio"],
            row["relative_tick_volume"], row["prior_range_high"],
            row["prior_range_low"],
        ]
        if any(pd.isna(value) for value in values):
            continue

        open_price = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        candle_range = high - low
        if candle_range <= 0:
            continue

        atr = float(row["atr_14"])
        body_fraction = abs(close - open_price) / candle_range
        close_location = (close - low) / candle_range
        expansion = float(row["atr_expansion_ratio"]) >= atr_expansion_ratio
        active_volume = float(row["relative_tick_volume"]) >= min_relative_tick_volume
        buffer_price = breakout_buffer_atr * atr

        bullish = (
            close > float(row["prior_range_high"]) + buffer_price
            and close > open_price
            and body_fraction >= min_body_fraction
            and close_location >= 0.70
            and expansion
            and active_volume
            and float(row["rsi_14"]) >= long_rsi_min
            and close > float(row["ema_20"]) > float(row["ema_50"])
        )
        bearish = (
            close < float(row["prior_range_low"]) - buffer_price
            and close < open_price
            and body_fraction >= min_body_fraction
            and close_location <= 0.30
            and expansion
            and active_volume
            and float(row["rsi_14"]) <= short_rsi_max
            and close < float(row["ema_20"]) < float(row["ema_50"])
        )

        if bullish:
            result.at[timestamp, "signal"] = "BUY"
        elif bearish:
            result.at[timestamp, "signal"] = "SELL"
        else:
            continue

        result.at[timestamp, "session_name"] = session
        used[key] = used.get(key, 0) + 1

    return result
