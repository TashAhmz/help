"""London and New York morning opening-range breakout strategy.

Signals are stamped on the completed breakout candle. The backtester enters
at the next candle open. Session times use IANA time zones so daylight-saving
changes are handled automatically.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd


DEFAULT_SESSIONS = (
    {
        "name": "LONDON",
        "timezone": "Europe/London",
        "range_start": "08:00",
        "range_end": "09:00",
        "trade_end": "11:30",
    },
    {
        "name": "NEW_YORK",
        "timezone": "America/New_York",
        "range_start": "08:00",
        "range_end": "09:00",
        "trade_end": "11:00",
    },
)


def _parse_hhmm(value: str) -> time:
    try:
        return datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Session time must use HH:MM format: {value!r}") from exc


def generate_signals(
    df: pd.DataFrame,
    *,
    sessions: tuple[dict, ...] = DEFAULT_SESSIONS,
    bar_minutes: int = 15,
    breakout_buffer_atr: float = 0.10,
    minimum_range_atr: float = 0.35,
    maximum_range_atr: float = 3.0,
    long_rsi_threshold: float = 55.0,
    short_rsi_threshold: float = 45.0,
    require_ema20_confirmation: bool = True,
) -> pd.DataFrame:
    """Generate at most one breakout signal per session per local date.

    Opening ranges include candles whose opening timestamps fall in
    [range_start, range_end). A breakout is confirmed by a completed candle
    close outside the range plus an ATR buffer, RSI and optional EMA20 filter.

    The `force_exit_time` column records the session's local trade-end instant
    converted to UTC. The backtester uses it to close the trade at that cutoff.
    """

    required = {
        "open", "high", "low", "close", "ema_20", "rsi_14", "atr_14"
    }
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("Data must have a timezone-aware DatetimeIndex")
    if bar_minutes <= 0:
        raise ValueError("bar_minutes must be positive")
    if breakout_buffer_atr < 0:
        raise ValueError("breakout_buffer_atr cannot be negative")
    if minimum_range_atr <= 0 or maximum_range_atr <= minimum_range_atr:
        raise ValueError("Invalid opening-range ATR limits")
    if not 0 <= short_rsi_threshold < long_rsi_threshold <= 100:
        raise ValueError("Invalid RSI thresholds")

    result = df.sort_index().copy()
    result.index = result.index.tz_convert("UTC")
    if result.index.has_duplicates:
        raise ValueError("Data contains duplicate timestamps")

    result["signal"] = "HOLD"
    result["session_name"] = ""
    result["range_high"] = float("nan")
    result["range_low"] = float("nan")
    result["range_width"] = float("nan")
    result["range_atr_ratio"] = float("nan")
    result["force_exit_time"] = pd.Series(
        pd.NaT,
        index=result.index,
        dtype="datetime64[ns, UTC]",
    )

    bar_delta = pd.Timedelta(minutes=bar_minutes)

    for session in sessions:
        name = str(session["name"])
        timezone_name = str(session["timezone"])
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {timezone_name}") from exc

        range_start_time = _parse_hhmm(session["range_start"])
        range_end_time = _parse_hhmm(session["range_end"])
        trade_end_time = _parse_hhmm(session["trade_end"])

        if not range_start_time < range_end_time < trade_end_time:
            raise ValueError(
                f"Session {name}: require range_start < range_end < trade_end"
            )

        local_index = result.index.tz_convert(timezone_name)
        local_dates = sorted(set(local_index.date))

        for local_day in local_dates:
            local_range_start = pd.Timestamp(
                datetime.combine(local_day, range_start_time), tz=timezone
            )
            local_range_end = pd.Timestamp(
                datetime.combine(local_day, range_end_time), tz=timezone
            )
            local_trade_end = pd.Timestamp(
                datetime.combine(local_day, trade_end_time), tz=timezone
            )

            range_start_utc = local_range_start.tz_convert("UTC")
            range_end_utc = local_range_end.tz_convert("UTC")
            trade_end_utc = local_trade_end.tz_convert("UTC")

            expected_range_index = pd.date_range(
                start=range_start_utc,
                end=range_end_utc,
                freq=bar_delta,
                inclusive="left",
            )
            if len(expected_range_index) == 0:
                continue

            # Require every expected opening-range candle. Do not construct
            # a range from incomplete history or a market-data gap.
            available_range = result.reindex(expected_range_index)
            if available_range[["high", "low"]].isna().any().any():
                continue

            range_high = float(available_range["high"].max())
            range_low = float(available_range["low"].min())
            range_width = range_high - range_low
            if not pd.notna(range_width) or range_width <= 0:
                continue

            local_day_mask = pd.Index(local_index.date) == local_day
            candidate_times = result.index[
                local_day_mask
                & (local_index.time >= range_end_time)
                & (local_index.time < trade_end_time)
            ]

            session_triggered = False

            for candle_time in candidate_times:
                # The breakout candle must finish strictly before the
                # session cutoff, because execution is on the next bar open.
                if candle_time + bar_delta >= trade_end_utc:
                    continue

                candle = result.loc[candle_time]
                atr = candle["atr_14"]
                rsi = candle["rsi_14"]
                ema20 = candle["ema_20"]

                if (
                    pd.isna(atr)
                    or pd.isna(rsi)
                    or not pd.notna(ema20)
                    or float(atr) <= 0
                ):
                    continue

                atr = float(atr)
                range_atr_ratio = range_width / atr
                if not minimum_range_atr <= range_atr_ratio <= maximum_range_atr:
                    continue

                buffer_price = breakout_buffer_atr * atr
                close = float(candle["close"])
                open_price = float(candle["open"])
                rsi = float(rsi)
                ema20 = float(ema20)

                bullish_breakout = (
                    close > range_high + buffer_price
                    and rsi >= long_rsi_threshold
                    and close > open_price
                    and (not require_ema20_confirmation or close > ema20)
                )
                bearish_breakout = (
                    close < range_low - buffer_price
                    and rsi <= short_rsi_threshold
                    and close < open_price
                    and (not require_ema20_confirmation or close < ema20)
                )

                if bullish_breakout:
                    result.at[candle_time, "signal"] = "BUY"
                elif bearish_breakout:
                    result.at[candle_time, "signal"] = "SELL"
                else:
                    continue

                result.at[candle_time, "session_name"] = name
                result.at[candle_time, "range_high"] = range_high
                result.at[candle_time, "range_low"] = range_low
                result.at[candle_time, "range_width"] = range_width
                result.at[candle_time, "range_atr_ratio"] = range_atr_ratio
                result.at[candle_time, "force_exit_time"] = trade_end_utc
                session_triggered = True
                break

            # Only the first valid confirmed breakout is used per session.
            if session_triggered:
                continue

    return result
