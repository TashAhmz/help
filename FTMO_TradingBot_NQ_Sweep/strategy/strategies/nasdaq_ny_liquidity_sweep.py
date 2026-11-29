"""NAS100 M15 New York post-open liquidity-sweep reversal strategy.

This is a candle-based swing-level sweep/reclaim proxy, not direct observation
of exchange order-book liquidity. A signal is confirmed at candle close and
entered at the next candle open by the shared backtester.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd


def _parse_hhmm(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


def generate_signals(
    df: pd.DataFrame,
    *,
    timezone: str = "America/New_York",
    cash_open: str = "09:30",
    wait_after_open_minutes: int = 60,
    entry_window_hours: int = 3,
    force_flat_time: str = "16:00",
    lookback: int = 20,
    sweep_buffer_atr: float = 0.05,
    stop_buffer_atr: float = 0.10,
    min_wick_fraction: float = 0.35,
    wick_to_body: float = 1.20,
    max_stop_atr: float = 2.50,
    max_signals_per_day: int = 2,
    bar_minutes: int = 15,
) -> pd.DataFrame:
    required = {"open", "high", "low", "close", "atr_14"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("Data must have a timezone-aware DatetimeIndex")
    if lookback < 5 or bar_minutes <= 0 or max_signals_per_day < 1:
        raise ValueError("Invalid lookback, bar duration or daily signal limit")
    if wait_after_open_minutes < 0 or entry_window_hours <= 0:
        raise ValueError("Invalid New York trading window")
    if sweep_buffer_atr < 0 or stop_buffer_atr <= 0 or max_stop_atr <= 0:
        raise ValueError("Invalid ATR buffers")
    if not 0 < min_wick_fraction < 1 or wick_to_body <= 0:
        raise ValueError("Invalid wick rejection thresholds")

    zone = ZoneInfo(timezone)
    cash_open_time = _parse_hhmm(cash_open)
    flat_time = _parse_hhmm(force_flat_time)
    open_minutes = cash_open_time.hour * 60 + cash_open_time.minute
    entry_start_minutes = open_minutes + wait_after_open_minutes
    entry_end_minutes = entry_start_minutes + entry_window_hours * 60
    if entry_end_minutes >= 24 * 60:
        raise ValueError("Entry window must finish before midnight")

    result = df.sort_index().copy()
    result.index = result.index.tz_convert("UTC")
    if result.index.has_duplicates:
        raise ValueError("Data contains duplicate timestamps")

    # Only prior candles define the liquidity reference; current candle is
    # excluded to prevent look-ahead. Signal time is candle CLOSE, not OPEN.
    result["prior_swing_high"] = (
        result["high"].rolling(lookback, min_periods=lookback).max().shift(1)
    )
    result["prior_swing_low"] = (
        result["low"].rolling(lookback, min_periods=lookback).min().shift(1)
    )
    result["signal"] = "HOLD"
    result["session_name"] = ""
    result["signal_family"] = "NASDAQ_NY_LIQUIDITY_SWEEP"
    result["stop_price"] = float("nan")
    result["force_exit_time"] = pd.Series(
        pd.NaT, index=result.index, dtype="datetime64[ns, UTC]"
    )

    signals_per_day: dict[object, int] = {}
    bar_delta = pd.Timedelta(minutes=bar_minutes)

    for timestamp, row in result.iterrows():
        candle_close = timestamp + bar_delta
        local_close = candle_close.tz_convert(zone)
        local_minutes = local_close.hour * 60 + local_close.minute
        # Signal must be fully confirmed after the one-hour wait and by the
        # end of the three-hour entry window. Entry is next bar's open.
        if not (entry_start_minutes <= local_minutes <= entry_end_minutes):
            continue

        session_day = local_close.date()
        if signals_per_day.get(session_day, 0) >= max_signals_per_day:
            continue

        values = [
            row["open"], row["high"], row["low"], row["close"], row["atr_14"],
            row["prior_swing_high"], row["prior_swing_low"],
        ]
        if any(pd.isna(value) for value in values):
            continue

        opn = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        atr = float(row["atr_14"])
        if atr <= 0 or high <= low:
            continue

        body = abs(close - opn)
        candle_range = high - low
        upper_wick = high - max(opn, close)
        lower_wick = min(opn, close) - low
        sweep_buffer = sweep_buffer_atr * atr
        stop_buffer = max(stop_buffer_atr * atr, 1e-12)

        prior_low = float(row["prior_swing_low"])
        prior_high = float(row["prior_swing_high"])

        # Sweep below a prior low, reclaim it, and close bullish with rejection.
        long_sweep = (
            low < prior_low - sweep_buffer
            and close > prior_low
            and close > opn
            and lower_wick / candle_range >= min_wick_fraction
            and lower_wick >= max(body * wick_to_body, 1e-12)
        )
        # Sweep above a prior high, reclaim down through it, and close bearish.
        short_sweep = (
            high > prior_high + sweep_buffer
            and close < prior_high
            and close < opn
            and upper_wick / candle_range >= min_wick_fraction
            and upper_wick >= max(body * wick_to_body, 1e-12)
        )

        if long_sweep:
            stop = low - stop_buffer
            risk_distance = close - stop
            signal = "BUY"
        elif short_sweep:
            stop = high + stop_buffer
            risk_distance = stop - close
            signal = "SELL"
        else:
            continue

        # Reject unusually wide sweep candles; they create poor 3R geometry
        # and can cause minimum-lot sizing to exceed the configured risk.
        if risk_distance <= 0 or risk_distance > max_stop_atr * atr:
            continue

        # Position must be entered before the end of the allowed entry window.
        # Since the backtester enters at candle_close, an exact end-time entry
        # is permitted; the force-flat remains the New York cash close.
        flat_local = datetime.combine(local_close.date(), flat_time, tzinfo=zone)
        flat_utc = pd.Timestamp(flat_local).tz_convert("UTC")
        if candle_close >= flat_utc:
            continue

        result.at[timestamp, "signal"] = signal
        result.at[timestamp, "session_name"] = "NEW_YORK_POST_OPEN"
        result.at[timestamp, "stop_price"] = stop
        result.at[timestamp, "force_exit_time"] = flat_utc
        signals_per_day[session_day] = signals_per_day.get(session_day, 0) + 1

    return result
