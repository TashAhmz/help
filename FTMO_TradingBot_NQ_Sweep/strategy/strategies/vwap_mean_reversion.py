"""Intraday VWAP mean reversion using tick-volume-weighted VWAP.

MT5 FX/CFD tick_volume is not exchange-traded volume. VWAP here is therefore
an approximate intraday reference, not an official consolidated market VWAP.
Signals are generated only from completed M15 candles.
"""

from __future__ import annotations

import math

import pandas as pd

from strategy.session_utils import session_for_timestamp


def generate_signals(
    df: pd.DataFrame,
    *,
    windows: tuple[dict, ...],
    entry_zscore: float = 1.5,
    long_rsi_max: float = 42.0,
    short_rsi_min: float = 58.0,
    min_target_atr: float = 0.75,
    max_target_atr: float = 3.0,
    std_lookback: int = 48,
    max_signals_per_session_day: int = 1,
) -> pd.DataFrame:
    required = {"open", "high", "low", "close", "atr_14", "rsi_14"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("Data must have a timezone-aware DatetimeIndex")
    if entry_zscore <= 0 or std_lookback < 10:
        raise ValueError("Invalid VWAP threshold or standard-deviation lookback")
    if not 0 < long_rsi_max < 50 or not 50 < short_rsi_min < 100:
        raise ValueError("RSI thresholds must straddle 50")
    if min_target_atr <= 0 or max_target_atr <= min_target_atr:
        raise ValueError("Invalid VWAP target distance limits")
    if max_signals_per_session_day < 1:
        raise ValueError("max_signals_per_session_day must be at least one")

    result = df.sort_index().copy()
    result.index = result.index.tz_convert("UTC")
    if result.index.has_duplicates:
        raise ValueError("Data contains duplicate timestamps")

    if "volume" in result.columns:
        volume = pd.to_numeric(result["volume"], errors="coerce").fillna(0.0)
    elif "tick_volume" in result.columns:
        volume = pd.to_numeric(result["tick_volume"], errors="coerce").fillna(0.0)
    else:
        raise ValueError("VWAP strategy requires MT5 tick volume in 'volume'")

    # Use typical price and tick volume as the available CFD volume proxy.
    typical_price = (result["high"] + result["low"] + result["close"]) / 3.0
    positive_volume = volume.clip(lower=0.0)
    weighted_price = typical_price * positive_volume
    utc_dates = pd.Index(result.index.date)

    cumulative_volume = positive_volume.groupby(utc_dates).cumsum()
    cumulative_value = weighted_price.groupby(utc_dates).cumsum()
    result["vwap"] = cumulative_value.div(cumulative_volume.replace(0, float("nan")))

    deviation = result["close"] - result["vwap"]
    # Standard deviation uses prior observations only; the current candle is
    # compared with a baseline that was available before that candle closed.
    deviation_std = deviation.rolling(
        std_lookback, min_periods=max(10, std_lookback // 2)
    ).std().shift(1)
    result["vwap_zscore"] = deviation.div(deviation_std.replace(0, float("nan")))

    result["signal"] = "HOLD"
    result["session_name"] = ""
    result["target_price"] = float("nan")
    result["signal_family"] = "VWAP_MEAN_REVERSION"

    used: dict[tuple[object, str], int] = {}
    previous_close_series = result["close"].shift(1)

    for timestamp, row in result.iterrows():
        session = session_for_timestamp(timestamp, windows)
        if session is None:
            continue

        key = (timestamp.date(), session)
        if used.get(key, 0) >= max_signals_per_session_day:
            continue

        atr = row["atr_14"]
        rsi = row["rsi_14"]
        zscore = row["vwap_zscore"]
        vwap = row["vwap"]
        if any(pd.isna(value) for value in (atr, rsi, zscore, vwap)):
            continue
        if not math.isfinite(float(atr)) or float(atr) <= 0:
            continue

        open_price = float(row["open"])
        close = float(row["close"])
        previous_close = previous_close_series.at[timestamp]
        target_distance = abs(float(vwap) - close)
        target_atr = target_distance / float(atr)
        if not min_target_atr <= target_atr <= max_target_atr:
            continue

        # Fade a sufficiently stretched move only after a candle-level
        # reversal confirmation. The VWAP itself becomes the profit target.
        buy = (
            float(zscore) <= -entry_zscore
            and float(rsi) <= long_rsi_max
            and close > open_price
            and pd.notna(previous_close)
            and close > float(previous_close)
            and float(vwap) > close
        )
        sell = (
            float(zscore) >= entry_zscore
            and float(rsi) >= short_rsi_min
            and close < open_price
            and pd.notna(previous_close)
            and close < float(previous_close)
            and float(vwap) < close
        )

        if buy:
            result.at[timestamp, "signal"] = "BUY"
        elif sell:
            result.at[timestamp, "signal"] = "SELL"
        else:
            continue

        result.at[timestamp, "session_name"] = session
        result.at[timestamp, "target_price"] = float(vwap)
        used[key] = used.get(key, 0) + 1

    return result
