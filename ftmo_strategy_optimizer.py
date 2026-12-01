"""FTMO US100.cash M5 research optimiser (read-only).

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
# Standalone, read-only FTMO M5 optimiser. The function generate_signals ABOVE
# is copied verbatim from the user's original strategy module. Explicit M5
# research parameter variants are passed; no imported bot source is required.
# ---------------------------------------------------------------------------

import argparse
from collections import Counter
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
# These dates are excluded in common coverage; the strategy's 16:00 force-flat is NOT changed.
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
        if self.account_currency != "USD" or self.currency_profit != "USD":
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
        # MT5 limits each retrieval and retained chart history. Fetch consecutive
        # 30-day chunks, without imposing a maximum total date range. Never
        # silently fill missing chunks: the common-session coverage audit follows.
        parts = []
        cursor = since
        while cursor <= until:
            right = min(cursor + timedelta(days=30), until)
            rows = mt5.copy_rates_range("US100.cash", mt5.TIMEFRAME_M5, cursor, right)
            if rows is None or len(rows) == 0:
                print(f"  HISTORY WARNING: no bars {cursor.date()} to {right.date()}: {mt5.last_error()}", flush=True)
            else:
                part = pd.DataFrame(rows)
                if "time" not in part:
                    raise ValueError("MT5 response lacks timestamps")
                if ((part.time < int(cursor.timestamp())) | (part.time > int(right.timestamp()))).any():
                    raise ValueError("MT5 returned bars outside the requested history chunk")
                parts.append(part)
                print(f"  Fetched {len(part):,} bars: {cursor.date()} to {right.date()}", flush=True)
            cursor = right + timedelta(seconds=1)
        if not parts or sum(len(p) for p in parts) < 100:
            raise RuntimeError("Insufficient MT5 history; increase Max bars in chart, reload M5 chart and retry")
        frame = normalize_rates(pd.concat(parts, ignore_index=True), time_mode=time_mode)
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


def write_csv(path, records, columns=None):
    import csv
    if columns is None:
        columns = list(records[0]) if records else ["none"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)



# ---------------------------------------------------------------------------
# Optimisation engine. The original scalar generate_signals function above is
# retained as a reference for parity tests; this engine calculates the exact
# same predicates with vectorised arrays and reuses feature/candidate caches.
# ---------------------------------------------------------------------------
from dataclasses import asdict
from itertools import product
from functools import lru_cache
import hashlib
import numpy as np

VERSION = "1.0.0"
MIN_COVERAGE = 0.80
# Same full-session sample for every parameter combination. The earliest
# signal closes at 09:45 and the largest lookback is 30 M5 candles.
COVERAGE_FROM = time(7, 0)
COVERAGE_TO = time(16, 0)
LOOKBACKS = (10, 15, 20, 30)
REWARDS = (2.0, 3.0, 4.0, 5.0)
WAITS = (15, 30, 45, 60)
WINDOWS = (2, 3, 4)
WICK_FRACTIONS = (0.25, 0.30, 0.35, 0.40, 0.45)
WICK_BODY_RATIOS = (0.80, 1.00, 1.20, 1.50)


@dataclass(frozen=True)
class Params:
    reward_risk: float = 4.0
    lookback: int = 20
    wait_minutes: int = 60
    entry_hours: int = 3
    wick_fraction: float = 0.35
    wick_body: float = 1.20

    @property
    def key(self):
        return (f"R{self.reward_risk:g}_L{self.lookback}_W{self.wait_minutes}_"
                f"H{self.entry_hours}_F{self.wick_fraction:.2f}_B{self.wick_body:.2f}")


BASELINE = Params()


def grid():
    return [Params(*values) for values in product(REWARDS, LOOKBACKS, WAITS,
                                                   WINDOWS, WICK_FRACTIONS, WICK_BODY_RATIOS)]


def weekday_dates(start, end):
    return [start + timedelta(days=i) for i in range((end-start).days+1)
            if (start + timedelta(days=i)).weekday() < 5]


def partition_dates(days):
    # Chronological split determined by requested calendar dates, NOT returns.
    n = len(days)
    if n < 25:
        raise ValueError("Optimisation requires at least 25 requested weekdays; use a longer date range or --baseline-only")
    a, b = int(n*0.60), int(n*0.80)
    return {"train": days[:a], "validation": days[a:b], "holdout": days[b:]}


def atomic_json(path, obj):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(obj, indent=2, default=str, allow_nan=False), encoding="utf-8")
    temp.replace(path)


class ResearchData:
    """Features and audited full days shared by every candidate."""
    def __init__(self, frame, spec, start, end):
        spec.validate()
        self.spec = spec
        if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.tz is None:
            raise ValueError("History must use timezone-aware UTC timestamps")
        if frame.empty or frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
            raise ValueError("History must be non-empty, unique and ordered")
        self.frame = add_original_atr(frame)
        self.index = self.frame.index.tz_convert("UTC")
        self.op, self.hi, self.lo, self.cl, self.atr = [self.frame[c].to_numpy(dtype=float)
            for c in ("open", "high", "low", "close", "atr_14")]
        self.spread = self.frame.spread.to_numpy(dtype=float)*spec.point
        self.body = np.abs(self.cl-self.op)
        self.rng = self.hi-self.lo
        self.upper = self.hi-np.maximum(self.op,self.cl)
        self.lower = np.minimum(self.op,self.cl)-self.lo
        self.local = self.index.tz_convert(NY)
        close_local = (self.index+BAR).tz_convert(NY)
        self.close_minutes = np.asarray(close_local.hour*60+close_local.minute)
        self.day_code = np.full(len(self.index), -1, dtype=np.int64)
        self.day_bounds = {}
        self.date_for_code = {}
        self.coverage = []
        irregular_dates = {str(r["ny_date"]) for r in frame.attrs.get("irregular_m5_bars", [])}
        for d in weekday_dates(start,end):
            dstr = str(d)
            first = pd.Timestamp(datetime.combine(d,COVERAGE_FROM,NY)).tz_convert(UTC)
            end_t = pd.Timestamp(datetime.combine(d,COVERAGE_TO,NY)).tz_convert(UTC)
            expected = pd.date_range(first, end_t-BAR, freq="5min")
            ix = self.index.get_indexer(expected)
            present = int((ix >= 0).sum())
            missing = len(expected)-present
            session_ix = ix[(expected >= pd.Timestamp(datetime.combine(d,time(9,45),NY)).tz_convert(UTC)) & (ix>=0)]
            bad_spread = int(np.sum(self.spread[session_ix] <= 0))
            # 100 prior historical candles for sufficient ATR warm-up. The live
            # bot uses a bounded history; this backtest uses causal full-history ATR.
            reasons = []
            if missing: reasons.append("MISSING_REQUIRED_M5_BARS")
            if dstr in irregular_dates: reasons.append("IRREGULAR_TIMESTAMP_ON_DATE")
            if bad_spread: reasons.append("NONPOSITIVE_SPREAD")
            if present and int(ix[ix>=0][0]) < 100: reasons.append("LIMITED_ATR_WARMUP")
            if dstr in KNOWN_EARLY_CLOSE_NY: reasons.append("KNOWN_EARLY_CLOSE")
            eligible = not reasons
            self.coverage.append({"date_ny":dstr,"included":eligible,"required_bars":len(expected),
                                  "present_bars":present,"missing_bars":missing,
                                  "invalid_spread_bars":bad_spread,"reason":";".join(reasons)})
            if eligible:
                a,b = int(ix[0]),int(ix[-1])
                if b-a+1 != len(expected):
                    raise ValueError(f"Unexpected timestamps inside common session {dstr}")
                code = len(self.day_bounds)
                self.day_bounds[code]=(a,b)
                self.date_for_code[code]=d
                self.day_code[a:b+1]=code
        self.valid = (self.day_code>=0) & (self.rng>0) & np.isfinite(self.atr) & (self.atr>0)
        self.swing = {}
        for n in LOOKBACKS:
            self.swing[n]=(self.frame.low.rolling(n,min_periods=n).min().shift(1).to_numpy(),
                           self.frame.high.rolling(n,min_periods=n).max().shift(1).to_numpy())

    def coverage_for(self, days):
        requested = set(map(str,days))
        relevant = [r for r in self.coverage if r["date_ny"] in requested]
        included = sum(r["included"] for r in relevant)
        gap=longest=0
        for r in relevant:
            gap=0 if r["included"] else gap+1
            longest=max(longest,gap)
        return {"requested_weekdays":len(relevant),"included_days":included,
                "longest_consecutive_excluded_weekdays":longest,
                "excluded_days":len(relevant)-included,
                "included_fraction":included/len(relevant) if relevant else 0.0,
                "first_requested":str(days[0]) if days else None,
                "last_requested":str(days[-1]) if days else None}

    @lru_cache(maxsize=100)
    def geometric_candidates(self, lookback, fraction, ratio):
        prior_low, prior_high = self.swing[lookback]
        atr=self.atr
        # Preserve strict comparisons and wick/body formula exactly. Use
        # division (not cross multiplication) for original threshold parity.
        with np.errstate(divide="ignore", invalid="ignore"):
            buy = (self.valid & (self.lo < prior_low-0.05*atr) & (self.cl>prior_low) &
                   (self.cl>self.op) & (self.lower/self.rng>=fraction) &
                   (self.lower>=np.maximum(self.body*ratio,1e-12)))
            sell = (self.valid & (self.hi > prior_high+0.05*atr) & (self.cl<prior_high) &
                    (self.cl<self.op) & (self.upper/self.rng>=fraction) &
                    (self.upper>=np.maximum(self.body*ratio,1e-12)))
        buffer = np.maximum(0.10*atr,1e-12)
        longrisk = self.cl-(self.lo-buffer)
        shortrisk = (self.hi+buffer)-self.cl
        buy &= (longrisk>0)&(longrisk<=2.5*atr)
        sell &= (shortrisk>0)&(shortrisk<=2.5*atr)
        indices = np.flatnonzero(buy|sell)
        signs = np.where(buy[indices],1,-1)
        return indices, signs

    @lru_cache(maxsize=1024)
    def candidates(self, lookback, wait_minutes, entry_hours, fraction, ratio):
        indices, signs = self.geometric_candidates(lookback,fraction,ratio)
        begin=570+wait_minutes
        finish=begin+entry_hours*60
        valid = (self.close_minutes[indices]>=begin)&(self.close_minutes[indices]<=finish)
        indices,signs=indices[valid],signs[valid]
        codes=self.day_code[indices]
        # Keep at most the first two qualifying signals per NY day, BEFORE
        # execution filters, matching the original strategy's daily cap.
        keep=np.ones(len(indices),dtype=bool)
        if len(indices)>2: keep[2:]=codes[2:]!=codes[:-2]
        return indices[keep],signs[keep]

    def selected_candidates(self, p, days):
        indices,signs=self.candidates(p.lookback,p.wait_minutes,p.entry_hours,p.wick_fraction,p.wick_body)
        allowed=set(days)
        grouped={}
        for i,sign in zip(indices,signs):
            code=int(self.day_code[i])
            if self.date_for_code[code] in allowed:
                grouped.setdefault(code,[]).append((int(i)+1,int(sign)))
        return grouped


@dataclass(frozen=True)
class FillSetup:
    signal_index: int
    fill_index: int
    sign: int
    fill: float
    sl: float
    tp: float
    per_lot_risk: float
    spread: float


class Simulator:
    """Fast event-driven simulation; never contacts MT5 or the live bot."""
    def __init__(self, data, initial_balance=10000., max_spread=3., slip_ticks=1., commission=0.):
        self.d=data
        self.spec=data.spec
        self.initial=float(initial_balance)
        self.max_spread=float(max_spread)
        self.slip=float(slip_ticks)*self.spec.tick_size
        self.comm=float(commission)
        self.factor=self.spec.tick_value/self.spec.tick_size
        self.cache={}
        if not all(math.isfinite(x) for x in (self.initial,self.max_spread,self.slip,self.comm)) or self.initial<=0 or self.max_spread<=0 or self.slip<0 or self.comm<0:
            raise ValueError("Invalid simulation account size or costs")

    def setup(self, p, j, sign):
        # Sizing-independent geometry cache. Wick filters and session windows
        # affect which bars are chosen, not the execution geometry for a bar.
        key=(p.lookback,p.reward_risk,j,sign)
        if key in self.cache: return self.cache[key]
        d=self.d; i=j-1; spread=float(d.spread[j]); bid=float(d.op[j]); ask=bid+spread
        reason=None; result=None
        if d.index[j]-d.index[i]!=BAR: reason="STALE_SIGNAL_GAP"
        elif spread<=0: reason="NO_HISTORICAL_SPREAD"
        elif spread>self.max_spread: reason="SPREAD_OVER_LIMIT"
        else:
            low,high=d.swing[p.lookback]
            level=float(low[i] if sign==1 else high[i])
            if (sign==1 and bid<=level) or (sign==-1 and ask>=level): reason="RECLAIM_LOST_AT_ENTRY"
            else:
                raw_sl=float(d.lo[i]-max(.10*d.atr[i],1e-12) if sign==1 else d.hi[i]+max(.10*d.atr[i],1e-12))
                sl=quantize(raw_sl,self.spec.tick_size,"down" if sign==1 else "up")
                quoted=ask if sign==1 else bid
                dist=(quoted-sl)*sign
                if dist<=0 or dist>2.5*float(d.atr[i]): reason="GAP_OR_INVALID_STOP"
                else:
                    fill=quoted+sign*self.slip
                    tp=quantize(fill+sign*p.reward_risk*abs(fill-sl),self.spec.tick_size)
                    stop_dist=self.spec.stops_level*self.spec.point
                    mark=bid if sign==1 else ask
                    if (mark-sl)*sign<=0 or (tp-mark)*sign<=0 or (mark-sl)*sign<stop_dist or (tp-mark)*sign<stop_dist:
                        reason="BROKER_STOP_GEOMETRY"
                    else:
                        risk=abs(fill-(sl-sign*self.slip))*self.factor+2*self.comm
                        if risk<=0 or not math.isfinite(risk): reason="INVALID_CASH_RISK"
                        else: result=FillSetup(i,j,sign,round(fill,6),sl,tp,risk,spread)
        self.cache[key]=(result,reason)
        return result,reason

    def simulate(self,p,days,detail=False):
        d=self.d
        grouped=d.selected_candidates(p,days)
        balance=self.initial; peak=balance; dd=0.; net=0.; gross_win=0.; gross_loss=0.; rs=0.
        trades=0; wins=0; losses=0; breakeven=0; consecutive=0; max_losing=0
        raw=0; entries=0; rejections=Counter(); exit_reasons=Counter()
        ledger=[]; daily=[]; rejects=[]
        path_digest=hashlib.sha256()
        selected_days=set(days)
        # All included dates, even no-signal dates, are recorded for monthly
        # reports. No candles outside the common audited session can trade.
        codes=[code for code in d.day_bounds if d.date_for_code[code] in selected_days] if detail else sorted(grouped)
        for code in codes:
            day=d.date_for_code[code]; day_start=balance; locked=False; count=0
            signals=grouped.get(code,[]); raw+=len(signals)
            pending={j:s for j,s in signals}; active=[]
            a,b=d.day_bounds[code]
            j=min(pending) if pending else b+1
            def mark(price,spread):
                return balance+sum((price+(spread if s.sign==-1 else 0.)-s.fill)*s.sign*self.factor*lots for s,lots,risk in active)
            def finish(s,lots,risk,reference,when,why):
                nonlocal balance,net,gross_win,gross_loss,rs,trades,wins,losses,breakeven,consecutive,max_losing
                fill=reference-s.sign*self.slip
                gross=(fill-s.fill)*s.sign*self.factor*lots
                fee=lots*2*self.comm; pnl=gross-fee
                balance+=pnl; net+=pnl; trades+=1; rs+=pnl/risk
                if pnl>0:
                    wins+=1;gross_win+=pnl;consecutive=0
                elif pnl<0:
                    losses+=1;gross_loss-=pnl;consecutive+=1;max_losing=max(max_losing,consecutive)
                else: breakeven+=1;consecutive=0
                exit_reasons[why]+=1
                # Exact simulated trade-path fingerprint for diverse shortlists.
                # No holdout outcomes enter this digest during training.
                path_digest.update(repr((s.fill_index,s.sign,s.fill,s.sl,s.tp,lots,
                                         fmt_ts(when),fill,why,pnl)).encode("ascii"))
                path_digest.update(b"\n")
                if detail:
                    ledger.append({"date_ny":str(day),"direction":"BUY" if s.sign==1 else "SELL",
                                   "signal_close_utc":fmt_ts(d.index[s.fill_index]),"entry_time_utc":fmt_ts(d.index[s.fill_index]),
                                   "lots":lots,"entry_price":s.fill,"sl":s.sl,"tp":s.tp,"planned_risk_usd":round(risk,4),
                                   "spread_entry_points":round(s.spread,4),"exit_time_utc":fmt_ts(when),"exit_price":round(fill,6),
                                   "exit_reason":why,"gross_pnl_usd":round(gross,4),"commission_usd":round(fee,4),
                                   "net_pnl_usd":round(pnl,4),"r_multiple":round(pnl/risk,4),"balance_after_usd":round(balance,4)})
            while j<=b:
                spread=float(d.spread[j]); bid=float(d.op[j]); ask=bid+spread
                # Gap fills and existing positions before the new entry.
                kept=[]
                for s,lots,risk in active:
                    out=bid if s.sign==1 else ask
                    if (out-s.sl)*s.sign<=0: finish(s,lots,risk,out,d.index[j],"STOP_GAP")
                    elif (out-s.tp)*s.sign>=0: finish(s,lots,risk,out,d.index[j],"TARGET_GAP")
                    else: kept.append((s,lots,risk))
                active=kept
                eq=mark(bid,spread)
                if eq<=day_start*.98: locked=True
                if j in pending:
                    sign=pending.pop(j)
                    setup,reason=self.setup(p,j,sign)
                    # Same ordering as original reference: spread before risk;
                    # other geometry may be cached but cannot override risk lock.
                    if reason not in ("STALE_SIGNAL_GAP","NO_HISTORICAL_SPREAD","SPREAD_OVER_LIMIT"):
                        if locked: reason="DAILY_LOSS_LOCK"
                        elif count>=2: reason="MAX_TWO_TRADES"
                    if reason is None:
                        reserved=sum(max(0.,(bid+(spread if s.sign==-1 else 0.)-s.fill)*s.sign*self.factor*lots+risk)
                                     for s,lots,risk in active)
                        budget=eq*.005
                        if budget>eq-day_start*.98-reserved+1e-7: reason="DAILY_RISK_CAPACITY"
                        else:
                            lots=rounded_lots(budget/setup.per_lot_risk,self.spec)
                            if lots<=0: reason="BELOW_MIN_VOLUME"
                            else:
                                active.append((setup,lots,lots*setup.per_lot_risk)); entries+=1;count+=1
                    if reason:
                        rejections[reason]+=1
                        if detail: rejects.append({"date_ny":str(day),"signal_close_utc":fmt_ts(d.index[j]),"direction":"BUY" if sign==1 else "SELL","reason":reason})
                # Intrabar fill model: same adverse stop-first rule as v3.
                kept=[]
                for s,lots,risk in active:
                    low=float(d.lo[j]); high=float(d.hi[j]); close=float(d.cl[j])
                    if s.sign==1:
                        stop_hit=low<=s.sl; target_hit=high>=s.tp; out=close
                    else:
                        stop_hit=high+spread>=s.sl; target_hit=low+spread<=s.tp;out=close+spread
                    if stop_hit: finish(s,lots,risk,s.sl,d.index[j]+BAR,"STOP")
                    elif target_hit: finish(s,lots,risk,s.tp,d.index[j]+BAR,"TARGET")
                    elif j==b: finish(s,lots,risk,out,d.index[j]+BAR,"FORCE_FLAT")
                    else: kept.append((s,lots,risk))
                active=kept
                eq=mark(float(d.cl[j]),spread)
                peak=max(peak,eq); dd=max(dd,(peak-eq)/peak*100 if peak>0 else 0.)
                if eq<=day_start*.98: locked=True
                # No open exposure: skipping flat bars cannot affect cash,
                # drawdown, day lock or next entry. Never skip an active bar.
                if active: j+=1
                elif pending: j=min(pending)
                else: break
            if active or pending:
                raise RuntimeError(f"Internal error: unclosed positions or signals at audited day end {day}")
            if detail:
                daily.append({"date_ny":str(day),"signals":len(signals),"entries":count,
                              "net_pnl_usd":round(balance-day_start,4),"ending_balance_usd":round(balance,4),"daily_locked":locked})
        if entries!=trades or raw!=entries+sum(rejections.values()):
            raise RuntimeError("Internal trade/signal reconciliation failed")
        ret=(balance/self.initial-1)*100
        if not math.isfinite(ret) or not math.isfinite(dd):
            raise RuntimeError("Non-finite simulation result")
        result={"candidate_id":p.key,**asdict(p),"requested_days":len(days),
                "included_days":sum(1 for code in d.day_bounds if d.date_for_code[code] in selected_days),
                "raw_signals":raw,"entries":entries,"closed_trades":trades,"wins":wins,"losses":losses,"breakeven":breakeven,
                "win_rate_pct":100*wins/trades if trades else None,"net_pnl_usd":round(net,4),
                "return_pct":round(ret,6),"ending_balance_usd":round(balance,4),
                "max_bar_close_drawdown_pct_approx":round(dd,6),
                "profit_factor":gross_win/gross_loss if gross_loss else None,
                "gross_winning_pnl_usd":round(gross_win,4),"gross_losing_pnl_usd":round(gross_loss,4),
                "mean_r":rs/trades if trades else None,"max_consecutive_losses":max_losing,
                "rejected_signals":sum(rejections.values()),"rejection_reasons":dict(rejections),"exit_reasons":dict(exit_reasons),
                "trade_path_sha256":path_digest.hexdigest(),
                # A floor prevents a tiny estimated drawdown inflating rank.
                "score":round(ret/max(1.,dd),8)}
        return result,ledger,daily,rejects


def baseline_distance(r):
    return sum(r[k] != v for k,v in asdict(BASELINE).items())


def rank_key(r, min_trades):
    # Enough trades and positive return outrank speculative sparse winners.
    qualifies=r["closed_trades"]>=min_trades and r["return_pct"]>0
    enough=r["closed_trades"]>=min_trades
    return (-int(qualifies),-int(enough),-r["score"],-r["return_pct"],
            r["max_bar_close_drawdown_pct_approx"],baseline_distance(r),r["candidate_id"])


def from_row(r):
    return Params(**{k:r[k] for k in asdict(BASELINE)})


def monthly(daily, ledger):
    totals={}
    for row in daily:
        month=row["date_ny"][:7]
        v=totals.setdefault(month,{"month_ny":month,"days":0,"signals":0,"entries":0,"net_pnl_usd":0.,"wins":0,"losses":0,"breakeven":0})
        v["days"]+=1; v["signals"]+=row["signals"];v["entries"]+=row["entries"];v["net_pnl_usd"]+=row["net_pnl_usd"]
    for t in ledger:
        v=totals[t["date_ny"][:7]]
        v["wins" if t["net_pnl_usd"]>0 else "losses" if t["net_pnl_usd"]<0 else "breakeven"]+=1
    return list(totals.values())


def write_run(output, label, run):
    result,ledger,daily,rejects=run
    atomic_json(output/f"{label}_summary.json",result)
    write_csv(output/f"{label}_trades.csv",ledger,["date_ny","direction","signal_close_utc","entry_time_utc","lots","entry_price","sl","tp","planned_risk_usd","spread_entry_points","exit_time_utc","exit_price","exit_reason","gross_pnl_usd","commission_usd","net_pnl_usd","r_multiple","balance_after_usd"])
    write_csv(output/f"{label}_daily.csv",daily,["date_ny","signals","entries","net_pnl_usd","ending_balance_usd","daily_locked"])
    write_csv(output/f"{label}_rejections.csv",rejects,["date_ny","signal_close_utc","direction","reason"])
    write_csv(output/f"{label}_monthly.csv",monthly(daily,ledger))


def print_result(label,r):
    win="n/a" if r["win_rate_pct"] is None else f'{r["win_rate_pct"]:.1f}%'
    pf="n/a (no realised losses)" if r["profit_factor"] is None else f'{r["profit_factor"]:.2f}'
    print(f'{label}: {r["closed_trades"]} closed | win {win} | P&L ${r["net_pnl_usd"]:+,.2f} | return {r["return_pct"]:+.2f}% | DD {r["max_bar_close_drawdown_pct_approx"]:.2f}% | PF {pf}',flush=True)


def optimize(sim, days, output, args):
    parts=partition_dates(days)
    coverage={k:sim.d.coverage_for(v) for k,v in parts.items()}
    for k,c in coverage.items():
        print(f'  {k}: {c["included_days"]}/{c["requested_weekdays"]} complete NY weekdays ({c["first_requested"]} to {c["last_requested"]})',flush=True)
    atomic_json(output/"split_coverage.json",coverage)
    if any(c["included_fraction"]<MIN_COVERAGE or c["included_days"]<5 or c["longest_consecutive_excluded_weekdays"]>=5 for c in coverage.values()):
        raise ValueError("Insufficient complete days in at least one split. See coverage.csv; extend history or use dates with adequate data. No optimiser ranking produced.")
    all_params=grid()
    print(f"Training all {len(all_params):,} combinations; validation and holdout are later dates.",flush=True)
    training=[]
    for i,p in enumerate(all_params,1):
        r=sim.simulate(p,parts["train"])[0];training.append(r)
        if i%200==0 or i==len(all_params): print(f"  Trained {i:,}/{len(all_params):,}",flush=True)
    training.sort(key=lambda r:rank_key(r,args.min_train_trades))
    for i,r in enumerate(training,1):
        r["train_rank"]=i
        r["train_eligible"]=r["closed_trades"]>=args.min_train_trades and r["return_pct"]>0
    write_csv(output/"training_rankings.csv",training)
    # Sensitivity table compares baseline with every single-factor change on
    # the same training dates, separate from the combined-grid search.
    single=[]
    for row in training:
        changed=[k for k,v in asdict(BASELINE).items() if row[k]!=v]
        if len(changed)<=1:
            single.append({"changed_parameter":changed[0] if changed else "baseline",**row})
    write_csv(output/"one_at_a_time_training.csv",single)
    # Shortlist determined by training only. Baseline included as benchmark,
    # not an extra tuned choice unless it made the shortlist on training rank.
    shortlist=[]; seen_paths=set()
    for row in training:
        key=row["trade_path_sha256"]
        if key in seen_paths: continue
        seen_paths.add(key);shortlist.append(row)
        if len(shortlist)>=args.shortlist: break
    print(f"Validating {len(shortlist)} distinct training trade paths (duplicate paths skipped).",flush=True)
    validation=[]
    for tr in shortlist:
        v=sim.simulate(from_row(tr),parts["validation"])[0]
        v["train_rank"]=tr["train_rank"]; v["train_return_pct"]=tr["return_pct"]
        v["train_trades"]=tr["closed_trades"];v["train_eligible"]=tr["train_eligible"]
        v["selection_eligible"]=tr["train_eligible"] and v["closed_trades"]>=args.min_validation_trades and v["return_pct"]>0
        validation.append(v)
    validation.sort(key=lambda r:(-int(r["selection_eligible"]),-int(r["train_eligible"]),*rank_key(r,args.min_validation_trades)))
    for i,v in enumerate(validation,1):v["validation_rank"]=i
    write_csv(output/"validation_rankings.csv",validation)
    chosen_row=validation[0];chosen=from_row(chosen_row)
    # Freeze the selected settings BEFORE running holdout. No re-ranking or
    # replacement on the basis of holdout P&L, even if it loses money.
    selection={"selected_candidate":asdict(chosen),"selected_candidate_id":chosen.key,
               "selected_on":"training shortlist and validation score only",
               "passes_train_validation_minimums":chosen_row["selection_eligible"],
               "min_train_trades":args.min_train_trades,"min_validation_trades":args.min_validation_trades,
               "shortlist_size":len(shortlist),"grid_size":len(all_params),
               "shortlist_policy":"Training rank, one representative per identical training trade path; ties prefer fewer baseline parameter changes.",
               "score_definition":"return_pct / max(1.0, max_bar_close_drawdown_pct_approx)",
               "splits":coverage}
    atomic_json(output/"selection_frozen.json",selection)
    print(f"\nSelected research candidate (before holdout): {chosen.key}",flush=True)
    print("Evaluating frozen candidate and baseline on holdout...",flush=True)
    comparison={}
    for name,p in (("baseline",BASELINE),("selected",chosen)):
        comparison[name]={}
        for k,sub in parts.items():
            run=sim.simulate(p,sub,detail=True);comparison[name][k]=run[0]
            if k=="holdout": write_run(output,f"{name}_holdout",run)
        # Full history is descriptive only; does not feed selection. Each
        # isolated split starts at the same initial capital; full compounds.
        run=sim.simulate(p,days,detail=True);comparison[name]["full_descriptive"]=run[0]
        write_run(output,name,run)
    hold=comparison["selected"]["holdout"]
    hold_enough=hold["closed_trades"]>=args.min_validation_trades
    hold_positive=hold["return_pct"]>0
    selection["holdout_positive"]=hold_positive
    selection["holdout_minimum_trades_met"]=hold_enough
    selection["research_status"]=("POSITIVE_ON_ALL_SPLITS_NOT_PROOF_OF_EDGE" if chosen_row["selection_eligible"] and hold_enough and hold_positive
                                  else "NO_CANDIDATE_VALIDATED_BY_THIS_RUN")
    selection["results"]=comparison
    atomic_json(output/"optimizer_summary.json",selection)
    with (output/"candidate_parameters.txt").open("w",encoding="utf-8") as f:
        f.write("RESEARCH ONLY - DO NOT AUTOMATICALLY APPLY TO LIVE BOT\n"+selection["research_status"]+"\n")
        for field,value in (("REWARD_RISK",chosen.reward_risk),("SWING_LOOKBACK",chosen.lookback),
                            ("WAIT_AFTER_OPEN_MINUTES",chosen.wait_minutes),("ENTRY_WINDOW_HOURS",chosen.entry_hours),
                            ("MIN_WICK_FRACTION",chosen.wick_fraction),("WICK_TO_BODY",chosen.wick_body)):
            f.write(f"{field} = {value}\n")
    print("\nRESULTS (all estimates; full range is in-sample + out-of-sample descriptive only)")
    for k in ("train","validation","holdout","full_descriptive"):
        print_result(f"Baseline {k}",comparison["baseline"][k]);print_result(f"Selected {k}",comparison["selected"][k])
    print("Research status:",selection["research_status"],flush=True)
    return selection


def default_dates():
    # Default to previous 3 completed calendar months; override freely.
    today=datetime.now(NY).date(); first=today.replace(day=1); end=first-timedelta(days=1)
    start=first
    for _ in range(3): start=(start-timedelta(days=1)).replace(day=1)
    return start,end


def parse_optimizer_args(argv=None):
    a=argparse.ArgumentParser(description="FTMO US100.cash M5 read-only backtester and 3840-combination optimiser; no 62-day limit")
    a.add_argument("--start",type=date.fromisoformat,help="First NY date YYYY-MM-DD (default previous 3 completed months)")
    a.add_argument("--end",type=date.fromisoformat,help="Last completed NY date YYYY-MM-DD")
    a.add_argument("--output",default="optimizer_results",help="New output folder; never overwrites existing results")
    a.add_argument("--initial-balance",type=float,default=10000.)
    a.add_argument("--max-spread",type=float,default=3.)
    a.add_argument("--slippage-ticks",type=float,default=1.)
    a.add_argument("--commission-per-lot-per-side",type=float,default=0.)
    a.add_argument("--time-mode",choices=("ftmo","utc"),default="ftmo")
    a.add_argument("--shortlist",type=int,default=30,help="Maximum distinct training trade paths evaluated on validation, default 30")
    a.add_argument("--min-train-trades",type=int,default=15)
    a.add_argument("--min-validation-trades",type=int,default=5)
    a.add_argument("--baseline-only",action="store_true",help="Run original settings over full selected range, no tuning")
    a.add_argument("--self-test",action="store_true",help="Offline test with synthetic candles; no MT5 connection")
    return a.parse_args(argv)


def unique_output(value):
    # Never overwrite the bot's database, existing backtests or a user file.
    base=Path(value).resolve()
    if base.exists():
        for i in range(2,100000):
            candidate=base.with_name(f"{base.name}_{i}")
            if not candidate.exists(): base=candidate;break
        else: raise ValueError("Too many output directories with this name")
    base.mkdir(parents=True,exist_ok=False)
    return base


def optimizer_main(argv=None):
    args=parse_optimizer_args(argv)
    if args.self_test:
        self_test();return 0
    default_start,default_end=default_dates();start=args.start or default_start;end=args.end or default_end
    if start>end or end>=datetime.now(NY).date(): raise ValueError("Choose an ordered date range ending on a completed past New York date")
    if not all(math.isfinite(v) for v in (args.initial_balance,args.max_spread,args.slippage_ticks,args.commission_per_lot_per_side)) or args.initial_balance<=0 or args.max_spread<=0 or min(args.slippage_ticks,args.commission_per_lot_per_side)<0:
        raise ValueError("Invalid initial balance or cost arguments")
    if not 1<=args.shortlist<=len(grid()) or min(args.min_train_trades,args.min_validation_trades)<1:
        raise ValueError("Shortlist and minimum trade counts must be positive and within grid size")
    days=weekday_dates(start,end)
    if not days: raise ValueError("No weekdays in date range")
    if not args.baseline_only: partition_dates(days)
    print("FTMO M5 OPTIMISER - READ ONLY - NO ORDERS",flush=True)
    print(f"NY dates {start} to {end}; original baseline {BASELINE.key}; no 62-day date limit",flush=True)
    output=unique_output(args.output)
    print("New results folder:",output,flush=True)
    frame,spec,warn=fetch_mt5(start,end,args.time_mode)
    if warn: print("DATA WARNING:",warn,flush=True)
    d=ResearchData(frame,spec,start,end)
    write_csv(output/"coverage.csv",d.coverage)
    write_csv(output/"irregular_m5_bars.csv",frame.attrs.get("irregular_m5_bars",[]),["timestamp_utc","timestamp_ny","ny_date","ny_time","open","high","low","close","spread"])
    coverage=d.coverage_for(days)
    # Persist assumptions and coverage before any ranking. All dates excluded
    # on a common basis, so no candidate gains from unresolved losing trades.
    meta={"version":VERSION,"start_date_ny":str(start),"end_date_ny":str(end),"coverage":coverage,
          "first_history_utc":fmt_ts(frame.index[0]),"last_history_utc":fmt_ts(frame.index[-1]),"historical_bars":len(frame),
          "timestamp_mode":args.time_mode,"last_quote_warning":warn,"specifications":asdict(spec),
          "initial_balance_usd":args.initial_balance,"max_spread_price":args.max_spread,"slippage_ticks_each_side":args.slippage_ticks,
          "commission_per_lot_per_side_usd":args.commission_per_lot_per_side,"risk_per_trade":.005,"daily_loss_lock":.02,
          "max_daily_signals":2,"max_daily_trades":2,"force_flat_ny":"16:00","atr_period":14,"sweep_buffer_atr":.05,
          "stop_buffer_atr":.10,"max_stop_atr":2.5,"common_required_ny_bars":"07:00 through 15:55 opens, closes through 16:00",
          "minimum_coverage_fraction":MIN_COVERAGE,"maximum_consecutive_excluded_weekdays":4,
          "data_policy":"Exclude entire NY weekday for missing required bars, irregular timestamps, inadequate warmup, nonpositive trading-window spreads or known early closure. Same dates across all variants.",
          "limitations":["M5 OHLC and bar spread snapshots, not tick-accurate execution; stop first if both hit; fixed adverse slippage on entry/exit; gaps filled at next available open.",
                         "No historical broker margin or order_check, latency or changing symbol specs; cannot prove FTMO execution or challenge compliance.",
                         "Drawdown and daily-loss checks at bar opens/closes only; true intrabar equity can be worse.",
                         "Current FTMO timestamp convention applied to history; DST handled on US calendar; historical convention not independently verified for every year.",
                         "Original two-signal/day cap and causal full-history EWM ATR, rather than exact bounded live ATR; baseline can differ from v3 because incomplete/holiday dates are excluded for all candidates.",
                         "All splits reset to the same starting balance; the full descriptive run compounds across included dates. Results do not represent calendar-day trades on excluded dates.",
                         "Testing thousands of combinations risks overfitting. Holdout is not used for tuning; previously inspected dates are not genuinely unseen; future forward-demo validation required."]}
    atomic_json(output/"run_metadata.json",meta)
    print(f'Complete common trading dates: {coverage["included_days"]}/{coverage["requested_weekdays"]}; see coverage.csv for exclusions.',flush=True)
    if coverage["included_fraction"]<MIN_COVERAGE:
        raise ValueError("Less than 80% of requested weekdays have complete history. In MT5 increase Tools > Options > Charts > Max bars in chart, restart MT5 and load older US100.cash M5 history; see coverage.csv. No P&L/ranking generated.")
    if coverage["longest_consecutive_excluded_weekdays"]>=5:
        raise ValueError("Five or more consecutive requested weekdays lack reliable data. Check coverage.csv and load the missing MT5 history; no ranking generated.")
    sim=Simulator(d,args.initial_balance,args.max_spread,args.slippage_ticks,args.commission_per_lot_per_side)
    if args.baseline_only:
        run=sim.simulate(BASELINE,days,detail=True);write_run(output,"baseline",run);print_result("Baseline",run[0])
    else: optimize(sim,days,output,args)
    print("\nSaved results to:",output,flush=True)
    print("READ ONLY: no trading calls, no changes to live bot config/database.",flush=True)
    return 0


def synthetic_frame(start=date(2026,9,1),end=date(2026,11,30),seed=77):
    """Synthetic test data only: not FTMO market history or a claimed edge."""
    dates=pd.date_range(pd.Timestamp(datetime.combine(start-timedelta(days=3),time.min,NY)).tz_convert(UTC),
                        pd.Timestamp(datetime.combine(end+timedelta(days=1),time.min,NY)).tz_convert(UTC)-BAR,freq="5min")
    rng=np.random.default_rng(seed)
    close=25000+np.cumsum(rng.normal(0.,7.,len(dates)))
    op=np.r_[close[0],close[:-1]]
    hi=np.maximum(op,close)+rng.exponential(6.,len(dates));lo=np.minimum(op,close)-rng.exponential(6.,len(dates))
    f=pd.DataFrame({"open":op,"high":hi,"low":lo,"close":close,"spread":np.full(len(dates),145.)},index=dates)
    return f


def self_test():
    spec=SymbolSpec("US100.cash",.01,.01,.01,.01,1000.,.01)
    start=date(2026,9,1);end=date(2026,9,30);days=weekday_dates(start,end)
    fixture=synthetic_frame(start,end)
    fixture.index=fixture.index.as_unit("us")
    d=ResearchData(fixture,spec,start,end)
    assert len(grid())==3840 and len({p.key for p in grid()})==3840
    assert BASELINE in grid()
    # Compare vectorized rules to the unchanged original scalar strategy.
    for p in (BASELINE,Params(2,10,15,4,.25,.8),Params(5,30,45,2,.45,1.5)):
        indices,signs=d.candidates(p.lookback,p.wait_minutes,p.entry_hours,p.wick_fraction,p.wick_body)
        ref=generate_signals(d.frame,bar_minutes=5,lookback=p.lookback,wait_after_open_minutes=p.wait_minutes,
                             entry_window_hours=p.entry_hours,min_wick_fraction=p.wick_fraction,wick_to_body=p.wick_body)
        expected=np.flatnonzero((ref.signal.to_numpy()!="HOLD") & (d.day_code>=0))
        assert np.array_equal(indices,expected),(p,len(indices),len(expected))
        assert np.array_equal(signs,np.where(ref.signal.to_numpy()[expected]=="BUY",1,-1))
        sim=Simulator(d)
        r,ledger,daily,_=sim.simulate(p,days,detail=True)
        assert r["entries"]==len(ledger)==r["closed_trades"]
        assert abs(sum(x["net_pnl_usd"] for x in ledger)-r["net_pnl_usd"])<.02
        assert all(x["entries"]<=2 for x in daily)
    print("SELF-TEST PASSED: grid, original signal parity, simulated accounting, daily limits. No MT5 calls.")


if __name__ == "__main__":
    try: sys.exit(optimizer_main())
    except KeyboardInterrupt:
        print("RESEARCH CANCELLED - no orders were placed. Any completed report files remain in the new output folder.",file=sys.stderr);sys.exit(130)
    except Exception as e:
        print("OPTIMIZER FAILED:",e,file=sys.stderr);sys.exit(1)
