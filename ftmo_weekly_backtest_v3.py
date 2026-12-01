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

# ---------------------------------------------------------------------------
# Standalone, read-only FTMO M5 backtest. The function generate_signals ABOVE
# is copied verbatim from the user's original strategy module. Only explicit
# M5/4R parameters are passed; no imported bot source is required.
# ---------------------------------------------------------------------------

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, ROUND_HALF_UP
import json
import math
from pathlib import Path
import sys
from datetime import date, timezone

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
BAR = pd.Timedelta(minutes=5)
# Known FTMO US100.cash holidays in the requested default week (NY time).
# For diagnostics ONLY; the strategy's 16:00 force-flat is NOT changed.
KNOWN_EARLY_CLOSE_NY = {"2026-11-26": "13:00", "2026-11-27": "13:15"}


@dataclass(frozen=True)
class SymbolSpec:
    name: str
    point: float
    tick_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level: int = 0
    freeze_level: int = 0
    currency_profit: str = "USD"
    account_currency: str = "USD"

    def validate(self):
        vals = (self.point, self.tick_size, self.tick_value, self.volume_min,
                self.volume_max, self.volume_step)
        if self.name != "US100.cash" or not all(math.isfinite(x) and x > 0 for x in vals):
            raise ValueError("Invalid broker specifications or symbol; US100.cash required")
        if self.volume_min > self.volume_max or self.stops_level < 0 or self.freeze_level < 0:
            raise ValueError("Invalid broker volume or stop level")
        if self.account_currency != self.currency_profit:
            raise ValueError("Currency conversion needs historical FX data; refusing speculative USD P&L")


def ftmo_shifted_epoch_to_utc(raw_seconds):
    """Interpret confirmed FTMO platform-local timestamps encoded as UTC epoch.

    FTMO's published 2026 platform changes match US daylight time, NOT the
    European DST calendar. Refuse ambiguous changeover hours instead of making
    up an order for repeated candles.
    """
    pseudo = datetime.fromtimestamp(int(raw_seconds), UTC)
    options = []
    for shift in (2, 3):
        corrected = pseudo - timedelta(hours=shift)
        expected = 3 if corrected.astimezone(NY).dst() else 2
        if expected == shift:
            options.append(corrected)
    if len(options) != 1:
        raise ValueError(f"Ambiguous FTMO server timestamp near US DST change: {pseudo.isoformat()}")
    return pd.Timestamp(options[0])


def normalize_rates(rows, time_mode="ftmo"):
    """Turn MT5 structured rates or a DataFrame into audited UTC-indexed bars."""
    frame = pd.DataFrame(rows).copy()
    required = {"time", "open", "high", "low", "close", "spread"}
    if not required.issubset(frame.columns):
        raise ValueError(f"Historical MT5 bars lack columns: {sorted(required - set(frame.columns))}")
    if time_mode == "ftmo":
        timestamps = pd.DatetimeIndex([ftmo_shifted_epoch_to_utc(t) for t in frame["time"]])
    elif time_mode == "utc":
        timestamps = pd.to_datetime(frame["time"], unit="s", utc=True)
    else:
        raise ValueError("time_mode must be 'ftmo' or 'utc'")
    frame = frame.drop(columns=["time"])
    frame.index = timestamps
    frame.index.name = "time_utc"
    frame = frame.sort_index()
    if frame.empty or frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
        raise ValueError("No bars or repeated/non-ordered timestamps")
    # Some MT5 archives include isolated off-grid candles, most commonly around
    # CFD session starts/closures. One such bar must not abort the WHOLE week.
    # Equally, these are not normal completed M5 candles: never round their
    # timestamps or silently use them to invent a fill/entry/exit.
    # IMPORTANT: DatetimeIndex.asi8 is in the index's own resolution.
    # On some pandas versions (notably 3.x), constructing these timestamps
    # produces datetime64[us, UTC], so treating asi8 as nanoseconds falsely
    # flags nearly EVERY perfectly valid M5 candle as irregular.
    # UTC .floor works in all supported datetime resolutions (s/ms/us/ns).
    off_grid = (frame.index.floor("5min") != frame.index)
    irregular = []
    if off_grid.any():
        for ts, row in frame.loc[off_grid].iterrows():
            local = ts.tz_convert(NY)
            irregular.append({
                "timestamp_utc": fmt_ts(ts),
                "timestamp_ny": local.isoformat(),
                "ny_date": local.date().isoformat(),
                "ny_time": local.strftime("%H:%M:%S"),
                "open": row.get("open"), "high": row.get("high"),
                "low": row.get("low"), "close": row.get("close"),
                "spread": row.get("spread"),
            })
        if len(irregular) >= 20 and len(irregular) / len(frame) > 0.02:
            samples = ", ".join(x["timestamp_utc"] for x in irregular[:4])
            raise ValueError(
                f"{len(irregular)} of {len(frame)} broker M5 timestamps are irregular "
                f"(e.g. {samples}). The timestamp feed appears widely inconsistent; "
                "no P&L estimated. Send these examples for diagnosis."
            )
        frame = frame.loc[~off_grid].copy()
        if frame.empty:
            raise ValueError("No valid M5 bars remained after rejecting irregular bar times")
    frame.attrs["irregular_m5_bars"] = irregular
    for name in ("open", "high", "low", "close", "spread"):
        frame[name] = pd.to_numeric(frame[name], errors="coerce")
        if not frame[name].map(math.isfinite).all():
            raise ValueError(f"Invalid {name} in broker history")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("Non-positive OHLC in broker history")
    if ((frame.high < frame[["open", "close", "low"]].max(axis=1))
            | (frame.low > frame[["open", "close", "high"]].min(axis=1))).any():
        raise ValueError("Impossible OHLC bar in broker history")
    if (frame.spread < 0).any():
        raise ValueError("Negative historical spread")
    return frame


def add_original_atr(frame):
    """Exact ATR formula used by the live wrapper, past-only EWM Wilder alpha."""
    prev = frame.close.shift(1)
    tr = pd.concat([frame.high - frame.low,
                    (frame.high - prev).abs(), (frame.low - prev).abs()], axis=1).max(axis=1)
    f = frame.copy()
    f["atr_14"] = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    return f


def quantize(price, tick, way="nearest"):
    rounding = {"down": ROUND_FLOOR, "up": ROUND_CEILING, "nearest": ROUND_HALF_UP}[way]
    unit = Decimal(str(tick))
    return float((Decimal(str(price)) / unit).to_integral_value(rounding=rounding) * unit)


def rounded_lots(raw, spec):
    raw = min(raw, spec.volume_max)
    qty = (Decimal(str(raw)) / Decimal(str(spec.volume_step))).to_integral_value(rounding=ROUND_FLOOR) * Decimal(str(spec.volume_step))
    return float(qty) if qty >= Decimal(str(spec.volume_min)) else 0.0


def fmt_ts(ts):
    return pd.Timestamp(ts).tz_convert("UTC").isoformat()


def last_completed_week(today=None):
    """Previous Monday-Friday in New York, never a partial current week."""
    today = today or datetime.now(NY).date()
    this_monday = today - timedelta(days=today.weekday())
    monday = this_monday - timedelta(days=7)
    return monday, monday + timedelta(days=4)


def fetch_mt5(start, end, time_mode):
    """Read broker history and symbol specs only. No order_check/order_send."""
    try:
        import MetaTrader5 as mt5
    except ImportError as e:
        raise RuntimeError("MetaTrader5 missing. Use your bot's existing .venv on Windows") from e
    if not mt5.initialize():
        raise RuntimeError(f"Could not open MT5: {mt5.last_error()}")
    try:
        term = mt5.terminal_info()
        account = mt5.account_info()
        if not term or not term.connected or account is None:
            raise RuntimeError("MT5 must be open and connected")
        if getattr(account, "trade_mode", -999) != mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise RuntimeError("Read-only backtester requires a verified DEMO account")
        if account.server != "FTMO-Demo":
            raise RuntimeError(f"Wrong demo server {account.server!r}; expected FTMO-Demo")
        if not mt5.symbol_select("US100.cash", True):
            raise RuntimeError("Exact US100.cash symbol unavailable")
        inf = mt5.symbol_info("US100.cash")
        if inf is None or inf.name != "US100.cash":
            raise RuntimeError("Broker symbol info unavailable")
        if inf.chart_mode != getattr(mt5, "SYMBOL_CHART_MODE_BID", 0):
            raise RuntimeError("Historical data are not bid-based; cannot model bid/ask correctly")
        spec = SymbolSpec(inf.name, float(inf.point), float(inf.trade_tick_size),
                          float(inf.trade_tick_value), float(inf.volume_min),
                          float(inf.volume_max), float(inf.volume_step),
                          int(inf.trade_stops_level), int(inf.trade_freeze_level),
                          str(inf.currency_profit), str(account.currency))
        spec.validate()
        # Request a broad broker-timestamp range for ATR history plus offset
        # tolerance. Data are filtered AFTER timezone normalisation.
        since = datetime.combine(start - timedelta(days=12), time.min, UTC)
        until = datetime.combine(end + timedelta(days=3), time.min, UTC)
        rows = mt5.copy_rates_range("US100.cash", mt5.TIMEFRAME_M5, since, until)
        if rows is None or len(rows) < 100:
            raise RuntimeError(f"MT5 returned insufficient M5 bars: {mt5.last_error()}; increase chart history")
        frame = normalize_rates(rows, time_mode=time_mode)
        # Verify offset vs the last quote ONLY when recent enough. During a
        # market closure the quote could legitimately be stale.
        tick = mt5.symbol_info_tick("US100.cash")
        stamp_warning = None
        if tick is not None and int(getattr(tick, "time", 0) or 0):
            decoded = (ftmo_shifted_epoch_to_utc(tick.time) if time_mode == "ftmo"
                       else pd.Timestamp(datetime.fromtimestamp(tick.time, UTC)))
            age = (datetime.now(UTC) - decoded.to_pydatetime()).total_seconds()
            if age < -60:
                raise RuntimeError("Historical timestamp correction would make the last quote future-dated; stop and inspect")
            if age > 600:
                stamp_warning = f"Last quote is {age:.0f}s old; normal if market closed, check terminal feed"
        return frame, spec, stamp_warning
    finally:
        mt5.shutdown()


def session_end_utc(day):
    return pd.Timestamp(datetime.combine(day, time(16, 0), NY)).tz_convert("UTC")


def day_as_ny(ts):
    return pd.Timestamp(ts).tz_convert(NY).date()


def close_pos(pos, price_ref, when, reason, spec, costs, balance):
    sign = 1 if pos["direction"] == "BUY" else -1
    slip = costs["slip_ticks"] * spec.tick_size
    exit_fill = price_ref - sign * slip
    per_lot = (exit_fill - pos["entry_price"]) * sign * spec.tick_value / spec.tick_size
    gross = per_lot * pos["lots"]
    fees = (pos["lots"] * 2 * costs["comm_per_lot"] +
            costs["notional_rate"] * pos["lots"] * costs["contract_size"] *
            (abs(pos["entry_price"]) + abs(exit_fill)))
    pnl = gross - fees
    trade = {**pos, "exit_time_utc": fmt_ts(when), "exit_price": round(exit_fill, 6),
             "exit_reason": reason, "gross_pnl_usd": round(gross, 4),
             "commission_usd": round(fees, 4), "net_pnl_usd": round(pnl, 4),
             "r_multiple": round(pnl / pos["planned_risk_usd"], 4),
             "balance_after_usd": round(balance + pnl, 4)}
    return trade, balance + pnl


def at_open_exit(pos, bid_open, spread, spec):
    """Gap-through stop/target at the open; no synthetic fill at unreachable SL."""
    ask = bid_open + spread
    if pos["direction"] == "BUY":
        if bid_open <= pos["sl"]: return bid_open, "STOP_GAP"
        if bid_open >= pos["tp"]: return bid_open, "TARGET_GAP"
    else:
        if ask >= pos["sl"]: return ask, "STOP_GAP"
        if ask <= pos["tp"]: return ask, "TARGET_GAP"
    return None


def intrabar_exit(pos, row, spread):
    """OHLC ambiguity: if stop and target both touched, assume STOP first."""
    if pos["direction"] == "BUY":
        if row.low <= pos["sl"]: return pos["sl"], "STOP"
        if row.high >= pos["tp"]: return pos["tp"], "TARGET"
    else:
        ask_high = row.high + spread
        ask_low = row.low + spread
        if ask_high >= pos["sl"]: return pos["sl"], "STOP"
        if ask_low <= pos["tp"]: return pos["tp"], "TARGET"
    return None


def equity_at(bid, spread, positions, balance, spec):
    floating = 0.0
    for pos in positions:
        sign = 1 if pos["direction"] == "BUY" else -1
        out = bid if sign == 1 else bid + spread
        floating += (out - pos["entry_price"]) * sign * spec.tick_value / spec.tick_size * pos["lots"]
    return balance + floating


def run_backtest(frame, spec, start, end, *, initial_balance=10000.0,
                 max_spread=3.0, comm_per_lot=0.0, notional_rate=0.0,
                 slip_ticks=1.0, contract_size=1.0, excluded_ny_days=()):
    """Simulate requested 0.5%/2%/2-signal/2-trade/M5/4R strategy.

    Reads already-normalised, bid-based historical M5 OHLC; never contacts MT5.
    P&L is estimated, not an MT5 execution record.
    """
    spec.validate()
    excluded_ny_days = {str(day) for day in excluded_ny_days}
    if initial_balance <= 0 or max_spread <= 0 or min(comm_per_lot, notional_rate, slip_ticks) < 0:
        raise ValueError("Invalid balance/spread/commission/slippage inputs")
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.tz is None:
        raise ValueError("Frame must have timezone-aware datetime index")
    if frame.empty or frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
        raise ValueError("Historical candles must be non-empty, unique and ordered")
    for col in ("open", "high", "low", "close", "spread"):
        if col not in frame.columns:
            raise ValueError(f"Missing {col} column")
    featured = add_original_atr(frame)
    signed = generate_signals(featured, timezone="America/New_York", cash_open="09:30",
                              wait_after_open_minutes=60, entry_window_hours=3,
                              force_flat_time="16:00", lookback=20, sweep_buffer_atr=0.05,
                              stop_buffer_atr=0.10, min_wick_fraction=0.35,
                              wick_to_body=1.2, max_stop_atr=2.5,
                              max_signals_per_day=2, bar_minutes=5)
    budget = {"slip_ticks": slip_ticks, "comm_per_lot": comm_per_lot,
              "notional_rate": notional_rate, "contract_size": contract_size}
    balance = float(initial_balance)
    peak = balance
    max_dd = 0.0
    active = []
    trades = []
    rejected = []
    unresolved = []
    stats = Counter()
    daily = defaultdict(lambda: {"signals": 0, "trades": 0, "net_pnl_usd": 0.0,
                                 "bars_in_window": 0, "missing_window_bars": 0,
                                 "locked": False})
    current_day = None
    day_start = balance
    day_locked = False
    trades_today = 0
    index = list(signed.index)
    window_start = pd.Timestamp(datetime.combine(start, time.min, NY)).tz_convert("UTC")
    window_end = pd.Timestamp(datetime.combine(end + timedelta(days=1), time.min, NY)).tz_convert("UTC")
    if not ((signed.index >= window_start) & (signed.index < window_end)).any():
        raise ValueError("No M5 bars found in requested New York date range; check MT5 history")
    if signed.index[0] > window_start - pd.Timedelta(days=3):
        stats["limited_warmup_history"] += 1

    def add_reject(when, direction, reason):
        rejected.append({"signal_close_utc": fmt_ts(when), "direction": direction,
                         "reason": reason})
        stats[reason] += 1

    def exit_one(pos, price, when, reason):
        nonlocal balance
        record, balance = close_pos(pos, price, when, reason, spec, budget, balance)
        trades.append(record)
        daily[pos["date_ny"]]["net_pnl_usd"] += record["net_pnl_usd"]
        stats[f"exit_{reason}"] += 1

    def mark_unresolved(pos, reason):
        unresolved.append({"date_ny": pos["date_ny"], "entry_time_utc": pos["entry_time_utc"],
                           "direction": pos["direction"], "lots": pos["lots"],
                           "reason": reason, "planned_risk_usd": pos["planned_risk_usd"]})
        stats["unresolved_missing_data"] += 1

    prev_time = None
    for i, (ts, row) in enumerate(signed.iterrows()):
        if ts < window_start: # warm-up bars for correct swing and ATR.
            continue
        if ts >= window_end: # keep the selected NY days only.
            break
        ny_day = day_as_ny(ts)
        if ny_day < start or ny_day > end:
            continue
        day = ny_day.isoformat()
        # A corrupt/irregular candle during the lookback, entry or exit hours
        # makes that NY trading date unsuitable for a defensible P&L estimate.
        # Exclude the whole date: don't silently report 'zero signals' as valid.
        if day in excluded_ny_days:
            if active:
                for pos in active:
                    mark_unresolved(pos, "IRREGULAR_M5_HISTORY")
                active = []
            daily[day]["excluded_due_to_irregular_m5"] = True
            current_day = ny_day
            continue
        bar_end = ts + BAR
        close_ny = bar_end.tz_convert(NY)
        local_minutes = close_ny.hour*60 + close_ny.minute
        if 10*60+30 <= local_minutes <= 13*60+30:
            daily[day]["bars_in_window"] += 1
        spread = float(row.spread) * spec.point
        bid_open = float(row.open)
        bid_close = float(row.close)

        if ny_day != current_day:
            for pos in active:
                mark_unresolved(pos, "MISSING_16NY_FORCE_FLAT_BAR_PREVIOUS_DAY")
            active = []
            current_day = ny_day
            day_start = balance
            trades_today = 0
            day_locked = False

        if prev_time is not None and ts - prev_time > BAR and active:
            for pos in active:
                mark_unresolved(pos, "MISSING_BARS_WHILE_POSITION_OPEN")
            active = []
        prev_time = ts

        if spread <= 0:
            stats["zero_spread_bars"] += 1
            # Can still detect setups, but not trust execution/valuation.

        # Positions carried into this candle can gap through stops or targets.
        surviving = []
        for pos in active:
            if spread <= 0:
                mark_unresolved(pos, "MISSING_SPREAD_WHILE_POSITION_OPEN")
                continue
            gap = at_open_exit(pos, bid_open, spread, spec)
            if gap:
                exit_one(pos, gap[0], ts, gap[1])
            elif ts >= session_end_utc(ny_day):
                # Cannot claim a 16:00 close if no 15:55-16:00 bar existed.
                mark_unresolved(pos, "MISSING_16NY_FORCE_FLAT_BAR")
            else:
                surviving.append(pos)
        active = surviving

        if spread > 0:
            eq_open = equity_at(bid_open, spread, active, balance, spec)
            if eq_open <= day_start * 0.98:
                day_locked = True

        # Signal was known at CLOSE of previous M5 bar; fill at current OPEN.
        # Live MarketData also requires the latest 22 bars to be gap-free.
        if i >= 22:
            previous_ts = index[i-1]
            prev = signed.iloc[i-1]
            if prev.signal in ("BUY", "SELL"):
                signal_close = previous_ts + BAR
                if start <= day_as_ny(signal_close) <= end:
                    daily[day_as_ny(signal_close).isoformat()]["signals"] += 1
                    stats["raw_signals"] += 1
                    reason = None
                    recent = index[i-21:i+1]
                    if not all(recent[j+1] - recent[j] == BAR for j in range(len(recent)-1)):
                        reason = "MISSING_M5_BARS"
                    elif signal_close != ts:
                        reason = "STALE_SIGNAL_GAP"
                    elif spread <= 0:
                        reason = "NO_HISTORICAL_SPREAD"
                    elif spread > max_spread:
                        reason = "SPREAD_OVER_LIMIT"
                    elif day_locked:
                        reason = "DAILY_LOSS_LOCK"
                    elif trades_today >= 2:
                        reason = "MAX_TWO_TRADES"
                    else:
                        direction = prev.signal
                        long = direction == "BUY"
                        level = float(prev.prior_swing_low if long else prev.prior_swing_high)
                        quoted = bid_open + spread if long else bid_open
                        ask_open = bid_open + spread
                        if (long and bid_open <= level) or (not long and ask_open >= level):
                            reason = "RECLAIM_LOST_AT_ENTRY"
                        else:
                            sl = quantize(float(prev.stop_price), spec.tick_size, "down" if long else "up")
                            risk_distance = quoted - sl if long else sl - quoted
                            atr = float(prev.atr_14)
                            if risk_distance <= 0 or risk_distance > 2.5 * atr:
                                reason = "GAP_OR_INVALID_STOP"
                            else:
                                sign = 1 if long else -1
                                entry_fill = quoted + sign * slip_ticks * spec.tick_size
                                tp = quantize(entry_fill + sign * 4.0 * abs(entry_fill-sl),
                                              spec.tick_size, "nearest")
                                stop_distance = spec.stops_level * spec.point
                                if ((long and not (sl < bid_open < tp and
                                                   bid_open-sl >= stop_distance and tp-bid_open >= stop_distance)) or
                                    (not long and not (tp < ask_open < sl and
                                                       sl-ask_open >= stop_distance and ask_open-tp >= stop_distance))):
                                    reason = "BROKER_STOP_GEOMETRY"
                                else:
                                    per_lot_risk = ((abs(entry_fill - (sl-sign*slip_ticks*spec.tick_size))
                                                     /spec.tick_size)*spec.tick_value +
                                                    2*comm_per_lot +
                                                    notional_rate*contract_size*(abs(entry_fill)+abs(sl)))
                                    current_eq = equity_at(bid_open, spread, active, balance, spec)
                                    cash_budget = current_eq * 0.005
                                    floor = day_start * 0.98
                                    risk_reserved = 0.0
                                    for p in active:
                                        p_sign = 1 if p["direction"] == "BUY" else -1
                                        market_out = bid_open if p_sign == 1 else ask_open
                                        mark_profit = (market_out-p["entry_price"])*p_sign*spec.tick_value/spec.tick_size*p["lots"]
                                        risk_reserved += max(0.0, mark_profit + p["planned_risk_usd"])
                                    if cash_budget > (current_eq - floor - risk_reserved) + 1e-7:
                                        reason = "DAILY_RISK_CAPACITY"
                                    elif per_lot_risk <= 0:
                                        reason = "INVALID_CASH_RISK"
                                    else:
                                        lots = rounded_lots(cash_budget / per_lot_risk, spec)
                                        if lots <= 0:
                                            reason = "BELOW_MIN_VOLUME"
                                        else:
                                            risk_usd = lots * per_lot_risk
                                            position = {
                                                "date_ny": ny_day.isoformat(),
                                                "signal_close_utc": fmt_ts(signal_close),
                                                "entry_time_utc": fmt_ts(ts),
                                                "direction": direction,
                                                "lots": lots,
                                                "entry_price": round(entry_fill, 6),
                                                "sl": sl, "tp": tp,
                                                "planned_risk_usd": round(risk_usd, 4),
                                                "spread_entry_points": round(spread, 4)}
                                            active.append(position)
                                            trades_today += 1
                                            daily[day]["trades"] += 1
                                            stats["entries"] += 1
                    if reason is not None:
                        add_reject(signal_close, prev.signal, reason)

        # Manage stop/target after entry at the open. Conservative fill order.
        kept = []
        for pos in active:
            if spread <= 0:
                mark_unresolved(pos, "MISSING_SPREAD_AFTER_ENTRY")
                continue
            hit = intrabar_exit(pos, row, spread)
            if hit:
                exit_one(pos, hit[0], bar_end, hit[1])
            elif bar_end == session_end_utc(ny_day):
                market_out = bid_close if pos["direction"] == "BUY" else bid_close + spread
                exit_one(pos, market_out, bar_end, "FORCE_FLAT")
            else:
                kept.append(pos)
        active = kept
        if spread > 0:
            eq = equity_at(bid_close, spread, active, balance, spec)
            peak = max(peak, eq)
            max_dd = max(max_dd, (peak-eq)/peak*100 if peak else 0.0)
            if eq <= day_start*0.98:
                day_locked = True
        daily[day]["locked"] = daily[day]["locked"] or day_locked

    for pos in active:
        mark_unresolved(pos, "HISTORICAL_DATA_ENDED_BEFORE_EXIT")
    for offset in range((end-start).days+1):
        day = (start + timedelta(days=offset))
        if day.weekday() >= 5:
            continue
        details = daily[day.isoformat()]
        details["missing_window_bars"] = max(0, 37 - details["bars_in_window"])
        if details["missing_window_bars"]:
            stats["days_missing_session_candles"] += 1
    total_pnl = sum(t["net_pnl_usd"] for t in trades)
    outcomes = [t["net_pnl_usd"] for t in trades]
    summary = {"start_date_ny": str(start), "end_date_ny": str(end),
               "excluded_ny_days_due_to_irregular_m5": sorted(excluded_ny_days),
               "starting_balance_usd": round(initial_balance, 2),
               "ending_realised_balance_usd": round(balance, 2),
               "realised_net_pnl_usd": round(total_pnl, 2),
               "realised_return_pct": round(total_pnl/initial_balance*100, 3),
               "closed_trades": len(trades), "wins": sum(p>0 for p in outcomes),
               "losses": sum(p<0 for p in outcomes), "breakeven": sum(p==0 for p in outcomes),
               "win_rate_pct": round(100*sum(p>0 for p in outcomes)/len(outcomes), 2) if outcomes else None,
               "max_bar_close_drawdown_pct_approx": round(max_dd, 3),
               "raw_signals": stats["raw_signals"], "entry_attempts_passed": stats["entries"],
               "unverified_open_positions": len(unresolved),
               "rejected_signals": dict(Counter(r["reason"] for r in rejected)),
               "other_counts": dict(stats),
               "daily": {k: daily[k] for k in sorted(daily)},
               "known_ftmo_early_closes_ny": {k:v for k,v in KNOWN_EARLY_CLOSE_NY.items()
                                               if str(start) <= k <= str(end)},
               "warning": "ESTIMATE ONLY - M5 OHLC, spread snapshots, fixed slippage, no historical margin, missing execution/slippage ticks; unresolved trades excluded from realised P&L"}
    return summary, trades, rejected, unresolved, featured


def write_csv(path, records, columns=None):
    import csv
    if columns is None:
        columns = list(records[0]) if records else ["none"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="READ-ONLY FTMO US100.cash M5 strategy backtester; NEVER sends orders")
    parser.add_argument("--start", help="First New York trading date YYYY-MM-DD (default previous Mon)")
    parser.add_argument("--end", help="Last New York trading date YYYY-MM-DD (default previous Fri)")
    parser.add_argument("--initial-balance", type=float, default=10000.0)
    parser.add_argument("--max-spread", type=float, default=3.0,
                        help="Maximum Ask-Bid difference in index PRICE units")
    parser.add_argument("--commission-per-lot-per-side", type=float, default=0.0)
    parser.add_argument("--slippage-ticks", type=float, default=1.0)
    parser.add_argument("--time-mode", choices=["ftmo", "utc"], default="ftmo",
                        help="ftmo corrects the +2/+3 hour timestamps confirmed on FTMO-Demo")
    parser.add_argument("--output", default="weekly_backtest_results",
                        help="Output directory, kept separate from bot runtime")
    return parser.parse_args(argv)


def affected_dates_from_irregular_bars(irregular, start, end):
    """Dates where an irregular bar could affect an M5 sweep or open position.

    Signals start at 10:30 NY and need at least 20 previous 5-minute bars;
    08:30-16:00 NY allows a conservative pre-entry warmup plus the 16:00 close.
    Bar anomalies outside that span are still explicitly audited.
    """
    affected = set()
    for rec in irregular:
        d = date.fromisoformat(rec["ny_date"])
        if not start <= d <= end:
            continue
        local_time = rec["ny_time"]
        if "08:30:00" <= local_time <= "16:00:00":
            affected.add(d.isoformat())
    return sorted(affected)


def main(argv=None):
    args = parse_args(argv)
    start, end = last_completed_week()
    if args.start:
        start = date.fromisoformat(args.start)
    if args.end:
        end = date.fromisoformat(args.end)
    if start > end or (end-start).days > 61:
        raise ValueError("Date range invalid or >62 days; use shorter ranges")
    if end >= datetime.now(NY).date():
        raise ValueError("Backtest must end on a fully completed past NY date")
    print("FTMO M5 BACKTEST - READ ONLY - NO ORDERS", flush=True)
    print(f"New York dates: {start} to {end} | symbol US100.cash | time mode: {args.time_mode}", flush=True)
    print("Fetching M5 candles from your connected MT5 demo terminal...", flush=True)
    frame, spec, warn = fetch_mt5(start, end, args.time_mode)
    if warn:
        print("DATA WARNING:", warn)
    irregular = frame.attrs.get("irregular_m5_bars", [])
    excluded_days = affected_dates_from_irregular_bars(irregular, start, end)
    if irregular:
        print(f"DATA WARNING: {len(irregular)} irregular MT5 M5 timestamp(s) "
              "were excluded, NOT rounded or used as normal 5-minute bars.")
        print("  First irregular UTC timestamp(s): " +
              ", ".join(r["timestamp_utc"] for r in irregular[:4]))
    if excluded_days:
        print("DATA WARNING: These NY dates are excluded from P&L due to "
              "irregular timestamps during relevant market hours:", ", ".join(excluded_days))
    output = Path(args.output).resolve()
    if output == Path(__file__).resolve().parent / "runtime":
        raise RuntimeError("Never write backtest output over the live trading database")
    summary, trades, rejects, unresolved, featured = run_backtest(
        frame, spec, start, end, initial_balance=args.initial_balance,
        max_spread=args.max_spread,
        comm_per_lot=args.commission_per_lot_per_side,
        slip_ticks=args.slippage_ticks, excluded_ny_days=excluded_days)
    summary["history_quality"] = {
        "irregular_m5_bars_excluded": len(irregular),
        "first_irregular_utc": [r["timestamp_utc"] for r in irregular[:5]],
        "unreliable_ny_dates_excluded_from_pnl": excluded_days,
        "note": "Irregular timestamps are never snapped to five-minute boundaries; "
                "affected date(s) cannot be backtested reliably."
    }
    summary["broker_specifications"] = vars(spec)
    summary["time_mode"] = args.time_mode
    summary["historical_bar_count"] = len(frame)
    summary["first_bar_utc"] = fmt_ts(frame.index.min())
    summary["last_bar_utc"] = fmt_ts(frame.index.max())
    summary["assumptions"] = {"max_spread_index_points": args.max_spread,
                              "slippage_ticks_each_side": args.slippage_ticks,
                              "commission_per_lot_per_side_usd": args.commission_per_lot_per_side,
                              "risk_per_trade": 0.005, "reward_risk": 4,
                              "max_trades_and_signals_daily": 2,
                              "max_daily_loss_pct": 0.02,
                              "force_flat_ny": "16:00"}
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    write_csv(output / "irregular_m5_bars.csv", irregular,
              ["timestamp_utc", "timestamp_ny", "ny_date", "ny_time", "open",
               "high", "low", "close", "spread"])
    write_csv(output / "trades.csv", trades,
              ["date_ny", "signal_close_utc", "entry_time_utc", "direction", "lots",
               "entry_price", "sl", "tp", "planned_risk_usd", "spread_entry_points",
               "exit_time_utc", "exit_price", "exit_reason", "gross_pnl_usd",
               "commission_usd", "net_pnl_usd", "r_multiple", "balance_after_usd"])
    write_csv(output / "rejections.csv", rejects,
              ["signal_close_utc", "direction", "reason"])
    write_csv(output / "unverified_trades.csv", unresolved,
              ["date_ny", "entry_time_utc", "direction", "lots", "reason", "planned_risk_usd"])
    featured.loc[(featured.index >= pd.Timestamp(datetime.combine(start, time.min, NY)).tz_convert(UTC)) &
                 (featured.index < pd.Timestamp(datetime.combine(end + timedelta(days=1), time.min, NY)).tz_convert(UTC))].to_csv(
                     output / "m5_bars_utc.csv")
    print("\nBACKTEST SUMMARY (estimated, not broker-confirmed)")
    print("  Raw qualifying signals:", summary["raw_signals"])
    print("  Closed simulated trades:", summary["closed_trades"])
    print("  Win rate:", str(summary["win_rate_pct"]) + "%" if summary["win_rate_pct"] is not None else "N/A")
    print("  Estimated net P&L: $" + f"{summary['realised_net_pnl_usd']:,.2f}")
    print("  Starting / ending realised balance: $" + f"{args.initial_balance:,.2f} / ${summary['ending_realised_balance_usd']:,.2f}")
    print("  Unverified (excluded from P&L) trades:", summary["unverified_open_positions"])
    if excluded_days:
        print("  INCOMPLETE RESULT: excluding unreliable NY dates:", ", ".join(excluded_days))
        print("  Reported net P&L is NOT a full-week result.")
    print("  Signal rejections:", summary["rejected_signals"])
    for day, info in summary["daily"].items():
        if start.isoformat() <= day <= end.isoformat() and date.fromisoformat(day).weekday() < 5:
            if info.get("excluded_due_to_irregular_m5"):
                print(f"  {day}: EXCLUDED (irregular M5 data during strategy hours)")
            else:
                print(f"  {day}: {info['signals']} raw signal(s), {info['trades']} entry/entries, "
                      f"{info['bars_in_window']}/37 eligible M5 closes present")
    if summary["known_ftmo_early_closes_ny"]:
        print("  FTMO early closures (not used to invent exits):", summary["known_ftmo_early_closes_ny"])
    if unresolved:
        print("  WARNING: some trade exits could not be verified. Realised P&L is INCOMPLETE.")
    print("\nSaved report files to:", output)
    print("This script makes NO order_check/order_send calls. Live bot files/database unchanged.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("BACKTEST FAILED:", e, file=sys.stderr)
        sys.exit(1)
