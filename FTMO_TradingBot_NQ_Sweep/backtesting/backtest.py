"""Cash-based, single-position M15 backtester for bid-based MT5 OHLC data.

This is a candle-level approximation, not a tick-accurate execution simulator.
It does not send orders and does not model swaps, market impact, or broker-specific
stop slippage beyond the configurable adverse slippage assumption.
"""

from __future__ import annotations

import math
from datetime import datetime

import pandas as pd

from risk.risk_manager import calculate_position_size


def _parse_time(value: str):
    try:
        return datetime.strptime(value, "%H:%M").time()
    except ValueError as exc:
        raise ValueError(f"Time must use HH:MM format: {value!r}") from exc


def _spread_price(row: pd.Series, point: float) -> float:
    spread_points = float(row["spread"])
    if not math.isfinite(spread_points) or spread_points < 0:
        raise ValueError("Historical spread must be finite and non-negative")
    return spread_points * point


def _find_exit(position: dict, row: pd.Series, spread: float):
    """Return (reference_fill, reason) or None.

    Prices in MT5 historical bars are assumed to be BID-based. BUY positions
    are closed against bid; SELL positions are closed against ask. The candle
    open is checked first for gap-through stops/targets. If both intrabar
    levels are touched, the stop is assumed to occur first.
    """
    direction = position["direction"]
    bid_open = float(row["open"])
    bid_high = float(row["high"])
    bid_low = float(row["low"])

    if direction == "BUY":
        if bid_open <= position["stop"]:
            return bid_open, "STOP_GAP"
        if bid_open >= position["target"]:
            return bid_open, "TARGET_GAP"
        if bid_low <= position["stop"]:
            return position["stop"], "STOP"
        if bid_high >= position["target"]:
            return position["target"], "TARGET"
    else:
        ask_open = bid_open + spread
        ask_high = bid_high + spread
        ask_low = bid_low + spread
        if ask_open >= position["stop"]:
            return ask_open, "STOP_GAP"
        if ask_open <= position["target"]:
            return ask_open, "TARGET_GAP"
        if ask_high >= position["stop"]:
            return position["stop"], "STOP"
        if ask_low <= position["target"]:
            return position["target"], "TARGET"

    return None


def _calculate_trade(
    position: dict,
    exit_reference: float,
    exit_spread: float,
    exit_time: pd.Timestamp,
    exit_reason: str,
    *,
    tick_size: float,
    tick_value: float,
    contract_size: float,
    commission_rate_per_side: float,
    slippage_ticks: float,
) -> dict:
    """Calculate realised cash P&L using simulated bid/ask fills."""
    direction = position["direction"]
    lots = position["lots"]
    slippage_price = slippage_ticks * tick_size

    if direction == "BUY":
        exit_fill = exit_reference - slippage_price
        price_pnl = (
            (exit_fill - position["entry_fill"])
            / tick_size * tick_value * lots
        )
        exit_mid = exit_reference + exit_spread / 2
        gross_move = exit_mid - position["entry_mid"]
    else:
        exit_fill = exit_reference + slippage_price
        price_pnl = (
            (position["entry_fill"] - exit_fill)
            / tick_size * tick_value * lots
        )
        exit_mid = exit_reference - exit_spread / 2
        gross_move = position["entry_mid"] - exit_mid

    gross_pnl = gross_move / tick_size * tick_value * lots
    spread_cost = (
        (position["entry_spread"] + exit_spread)
        / (2 * tick_size) * tick_value * lots
    )
    slippage_cost = 2 * slippage_ticks * tick_value * lots
    commission = (
        contract_size * lots * commission_rate_per_side
        * (abs(position["entry_fill"]) + abs(exit_fill))
    )
    net_pnl = price_pnl - commission

    return {
        "entry_time": position["entry_time"],
        "exit_time": exit_time,
        "direction": direction,
        "lots": lots,
        "entry_price": position["entry_fill"],
        "exit_price": exit_fill,
        "stop": position["stop"],
        "target": position["target"],
        "exit_reason": exit_reason,
        "gross_pnl_before_costs": gross_pnl,
        "spread_cost": spread_cost,
        "slippage_cost": slippage_cost,
        "commission": commission,
        "net_pnl": net_pnl,
        "planned_risk_cash": position["planned_risk_cash"],
        "r_multiple": (
            net_pnl / position["planned_risk_cash"]
            if position["planned_risk_cash"] > 0 else 0.0
        ),
        "session_name": position.get("session_name", ""),
        "target_type": position.get("target_type", "FIXED_RR"),
    }


def run_backtest(
    df: pd.DataFrame,
    *,
    initial_balance: float = 10_000.0,
    risk_per_trade: float = 0.005,
    max_daily_loss_pct: float = 0.02,
    max_trades_per_day: int = 5,
    atr_multiplier: float = 1.5,
    reward_risk: float = 2.0,
    point: float = 0.01,
    tick_size: float = 0.01,
    tick_value: float = 1.0,
    contract_size: float = 100.0,
    volume_min: float = 0.01,
    volume_max: float = 100.0,
    volume_step: float = 0.01,
    commission_rate_per_side: float = 0.000007,
    slippage_ticks: float = 1.0,
    bar_minutes: int = 15,
    last_entry_utc: str = "18:00",
    flat_time_utc: str = "20:45",
):
    """Run an intraday backtest and return (trades, equity_curve, stats).

    Entry: next candle open after the signal candle has completed.
    Open positions are forcibly closed by flat_time_utc (UTC), with a
    calendar-day boundary fallback to prevent overnight holdings.
    Daily loss limit is measured against the realised balance at the start
    of each UTC day; open-position equity is also checked on each bar.
    """
    required = {
        "open", "high", "low", "close", "atr_14", "signal", "spread"
    }
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if len(df) < 2:
        raise ValueError("At least two candles are required")
    if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
        raise ValueError("DataFrame index must be a timezone-aware DatetimeIndex")
    if initial_balance <= 0:
        raise ValueError("initial_balance must be positive")
    if not 0 < risk_per_trade < 1:
        raise ValueError("risk_per_trade must be between zero and one")
    if not 0 < max_daily_loss_pct < 1:
        raise ValueError("max_daily_loss_pct must be between zero and one")
    if max_trades_per_day < 1:
        raise ValueError("max_trades_per_day must be at least one")
    if min(point, tick_size, tick_value, contract_size) <= 0:
        raise ValueError("Invalid point, tick, or contract specification")
    if min(volume_min, volume_max, volume_step) <= 0 or volume_min > volume_max:
        raise ValueError("Invalid volume specifications")
    if atr_multiplier <= 0 or reward_risk <= 0 or bar_minutes <= 0:
        raise ValueError("ATR multiplier, reward/risk, and bar duration must be positive")
    if commission_rate_per_side < 0 or slippage_ticks < 0:
        raise ValueError("Commission and slippage cannot be negative")

    last_entry_time = _parse_time(last_entry_utc)
    flat_time = _parse_time(flat_time_utc)
    if last_entry_time >= flat_time:
        raise ValueError("Last entry time must be earlier than flat time")

    data = df.sort_index().copy()
    data.index = data.index.tz_convert("UTC")
    if "force_exit_time" in data.columns:
        data["force_exit_time"] = pd.to_datetime(
            data["force_exit_time"], utc=True, errors="coerce"
        )
    else:
        data["force_exit_time"] = pd.NaT
    if "session_name" not in data.columns:
        data["session_name"] = ""
    if data.index.has_duplicates:
        raise ValueError("Historical data contains duplicate timestamps")
    if not data["signal"].isin(["BUY", "SELL", "HOLD"]).all():
        raise ValueError("Signal column must contain only BUY, SELL, or HOLD")

    for column in ("open", "high", "low", "close"):
        if not data[column].map(math.isfinite).all():
            raise ValueError(f"Invalid or non-finite prices in {column}")
    if (data["high"] < data["low"]).any():
        raise ValueError("Historical candle contains high < low")
    if (data["high"] < data[["open", "close"]].max(axis=1)).any():
        raise ValueError("Historical candle high is below open or close")
    if (data["low"] > data[["open", "close"]].min(axis=1)).any():
        raise ValueError("Historical candle low is above open or close")

    bar_delta = pd.Timedelta(minutes=bar_minutes)
    balance = float(initial_balance)
    peak_equity = float(initial_balance)
    position = None
    trades: list[dict] = []
    equity_history: list[dict] = []

    active_day = data.index[0].date()
    daily_start_balance = balance
    daily_locked = False
    trades_today = 0

    stats = {
        "skipped_minimum_lot": 0,
        "late_signals": 0,
        "invalid_atr_signals": 0,
        "daily_loss_locked_signals": 0,
        "daily_trade_limit_skips": 0,
        "daily_loss_lock_days": 0,
        "session_fallbacks": 0,
        "invalid_target_signals": 0,
        "invalid_stop_signals": 0,
    }

    def lock_day_if_needed() -> None:
        nonlocal daily_locked
        threshold = daily_start_balance * (1 - max_daily_loss_pct)
        if balance <= threshold and not daily_locked:
            daily_locked = True
            stats["daily_loss_lock_days"] += 1

    def close_position(
        exit_reference: float,
        exit_spread: float,
        exit_time: pd.Timestamp,
        reason: str,
    ) -> None:
        nonlocal balance, position
        trade = _calculate_trade(
            position,
            exit_reference,
            exit_spread,
            exit_time,
            reason,
            tick_size=tick_size,
            tick_value=tick_value,
            contract_size=contract_size,
            commission_rate_per_side=commission_rate_per_side,
            slippage_ticks=slippage_ticks,
        )
        trade["holding_minutes"] = (
            exit_time - position["entry_time"]
        ).total_seconds() / 60
        balance += trade["net_pnl"]
        trade["balance_after"] = balance
        trades.append(trade)
        position = None
        lock_day_if_needed()

    first_time = data.index[0]
    equity_history.append({
        "time": first_time,
        "balance": balance,
        "unrealised_pnl": 0.0,
        "equity": balance,
        "drawdown_pct": 0.0,
    })

    for i in range(1, len(data)):
        row = data.iloc[i]
        previous = data.iloc[i - 1]
        timestamp = data.index[i]
        previous_timestamp = data.index[i - 1]
        current_day = timestamp.date()
        bar_end = timestamp + bar_delta
        spread = _spread_price(row, point)
        closed_this_bar = False

        # If a data gap crosses UTC midnight, close at the previous
        # available candle close. This is a safety fallback, not a fill
        # claim about what the broker could have achieved during the gap.
        if current_day != active_day:
            if position is not None:
                previous_spread = _spread_price(previous, point)
                if position["direction"] == "BUY":
                    exit_reference = float(previous["close"])
                else:
                    exit_reference = float(previous["close"]) + previous_spread
                fallback_time = (
                    previous_timestamp.normalize()
                    + pd.Timedelta(days=1)
                    - pd.Timedelta(microseconds=1)
                )
                close_position(
                    exit_reference,
                    previous_spread,
                    fallback_time,
                    "MISSING_SESSION_CUTOFF",
                )
                stats["session_fallbacks"] += 1

            active_day = current_day
            daily_start_balance = balance
            daily_locked = False
            trades_today = 0

        # Manage an open position before considering a new signal.
        if position is not None:
            session_deadline = position.get("force_exit_time")
            has_session_deadline = (
                session_deadline is not None and pd.notna(session_deadline)
            )

            # If the market-data series resumes after the session cutoff,
            # close at the first available bid/ask open after that deadline.
            if has_session_deadline and timestamp >= session_deadline:
                if position["direction"] == "BUY":
                    exit_reference = float(row["open"])
                else:
                    exit_reference = float(row["open"]) + spread
                close_position(
                    exit_reference, spread, timestamp, "SESSION_END_OPEN"
                )
                closed_this_bar = True
            elif timestamp.time() >= flat_time:
                if position["direction"] == "BUY":
                    exit_reference = float(row["open"])
                else:
                    exit_reference = float(row["open"]) + spread
                close_position(exit_reference, spread, timestamp, "DAY_END_OPEN")
                closed_this_bar = True
            else:
                exit_info = _find_exit(position, row, spread)
                if exit_info is not None:
                    exit_reference, reason = exit_info
                    exit_time = bar_end
                    if exit_time.date() != current_day:
                        exit_time = (
                            timestamp.normalize()
                            + pd.Timedelta(days=1)
                            - pd.Timedelta(microseconds=1)
                        )
                    close_position(exit_reference, spread, exit_time, reason)
                    closed_this_bar = True
                elif has_session_deadline and bar_end >= session_deadline:
                    # Session cutoffs are configured on M15 boundaries. The
                    # candle closes at the cutoff; do not carry into later bars.
                    if position["direction"] == "BUY":
                        exit_reference = float(row["close"])
                    else:
                        exit_reference = float(row["close"]) + spread
                    close_position(
                        exit_reference,
                        spread,
                        session_deadline,
                        "SESSION_END",
                    )
                    closed_this_bar = True
                elif bar_end.time() >= flat_time or bar_end.date() != current_day:
                    if position["direction"] == "BUY":
                        exit_reference = float(row["close"])
                    else:
                        exit_reference = float(row["close"]) + spread
                    exit_time = bar_end
                    if exit_time.date() != current_day:
                        exit_time = (
                            timestamp.normalize()
                            + pd.Timedelta(days=1)
                            - pd.Timedelta(microseconds=1)
                        )
                    close_position(exit_reference, spread, exit_time, "DAY_END")
                    closed_this_bar = True

        lock_day_if_needed()

        # Only accept a signal from the immediately preceding completed
        # candle in the same UTC day. Gaps/weekend transitions cannot reuse
        # a stale signal.
        previous_bar_is_current_session = (
            previous_timestamp + bar_delta == timestamp
            and previous_timestamp.date() == current_day
        )

        if position is None and not closed_this_bar and previous_bar_is_current_session:
            signal = previous["signal"]
            atr = previous["atr_14"]

            if signal in ("BUY", "SELL"):
                signal_force_exit = previous.get("force_exit_time", pd.NaT)
                if pd.isna(signal_force_exit):
                    signal_force_exit = None
                else:
                    signal_force_exit = pd.Timestamp(signal_force_exit).tz_convert("UTC")

                entry_allowed = (
                    timestamp.time() <= last_entry_time
                    and bar_end.time() <= flat_time
                    and bar_end.date() == current_day
                    and (
                        signal_force_exit is None
                        or timestamp < signal_force_exit
                    )
                )

                if not entry_allowed:
                    stats["late_signals"] += 1
                elif daily_locked:
                    stats["daily_loss_locked_signals"] += 1
                elif trades_today >= max_trades_per_day:
                    stats["daily_trade_limit_skips"] += 1
                elif pd.isna(atr) or not math.isfinite(float(atr)) or atr <= 0:
                    stats["invalid_atr_signals"] += 1
                else:
                    bid_open = float(row["open"])
                    slippage_price = slippage_ticks * tick_size

                    # Entry execution: BUY at ask, SELL at bid, with adverse slippage.
                    if signal == "BUY":
                        entry_reference = bid_open + spread
                        entry_fill = entry_reference + slippage_price
                    else:
                        entry_reference = bid_open
                        entry_fill = entry_reference - slippage_price

                    # A strategy may supply a structural stop, e.g. beyond
                    # the wick that swept a prior swing. The stop is known at
                    # signal time and is validated against the actual next-bar
                    # entry. Otherwise the engine uses its ATR stop fallback.
                    custom_stop = previous.get("stop_price", float("nan"))
                    valid_custom_stop = False
                    if pd.notna(custom_stop):
                        custom_stop = float(custom_stop)
                        if math.isfinite(custom_stop):
                            if signal == "BUY":
                                stop = math.floor(custom_stop / tick_size + 1e-10) * tick_size
                                valid_custom_stop = stop < entry_fill - tick_size * 0.5
                            else:
                                stop = math.ceil(custom_stop / tick_size - 1e-10) * tick_size
                                valid_custom_stop = stop > entry_fill + tick_size * 0.5
                        if not valid_custom_stop:
                            stats["invalid_stop_signals"] += 1

                    if pd.isna(custom_stop):
                        signal_stop_multiple = previous.get(
                            "stop_atr_multiplier", atr_multiplier
                        )
                        if (
                            pd.isna(signal_stop_multiple)
                            or not math.isfinite(float(signal_stop_multiple))
                            or float(signal_stop_multiple) <= 0
                        ):
                            stats["invalid_atr_signals"] += 1
                            signal_stop_multiple = atr_multiplier
                        risk_distance = (
                            math.ceil(
                                float(atr) * float(signal_stop_multiple) / tick_size - 1e-12
                            ) * tick_size
                        )
                        stop = (
                            entry_fill - risk_distance
                            if signal == "BUY"
                            else entry_fill + risk_distance
                        )
                        valid_custom_stop = True
                    else:
                        risk_distance = abs(entry_fill - stop) if valid_custom_stop else 0.0

                    if signal == "BUY":
                        default_target = entry_fill + math.ceil(
                            risk_distance * reward_risk / tick_size - 1e-12
                        ) * tick_size
                    else:
                        default_target = entry_fill - math.ceil(
                            risk_distance * reward_risk / tick_size - 1e-12
                        ) * tick_size

                    # Strategies may provide a signal-time target, e.g. VWAP.
                    # It is accepted only when still on the profitable side of
                    # the actual next-bar entry. Otherwise the signal is skipped.
                    custom_target = previous.get("target_price", float("nan"))
                    target_type = "FIXED_RR"
                    if pd.notna(custom_target):
                        custom_target = float(custom_target)
                        is_favourable = math.isfinite(custom_target) and (
                            custom_target > entry_fill + tick_size * 0.5
                            if signal == "BUY"
                            else custom_target < entry_fill - tick_size * 0.5
                        )
                        if not is_favourable:
                            stats["invalid_target_signals"] += 1
                            target = default_target
                            target_type = "FIXED_RR_FALLBACK"
                        else:
                            target = round(custom_target / tick_size) * tick_size
                            target_type = "STRATEGY_TARGET"
                    else:
                        target = default_target

                    sizing = (
                        calculate_position_size(
                            balance=balance,
                            risk_fraction=risk_per_trade,
                            direction=signal,
                            entry_fill=entry_fill,
                            stop_price=stop,
                            tick_size=tick_size,
                            tick_value=tick_value,
                            contract_size=contract_size,
                            volume_min=volume_min,
                            volume_max=volume_max,
                            volume_step=volume_step,
                            commission_rate_per_side=commission_rate_per_side,
                            slippage_ticks=slippage_ticks,
                        )
                        if valid_custom_stop
                        else {"lots": 0.0, "planned_risk_cash": 0.0}
                    )

                    if not valid_custom_stop:
                        pass
                    elif sizing["lots"] == 0:
                        stats["skipped_minimum_lot"] += 1
                    else:
                        position = {
                            "direction": signal,
                            "entry_time": timestamp,
                            "entry_fill": entry_fill,
                            "entry_mid": bid_open + spread / 2,
                            "entry_spread": spread,
                            "lots": sizing["lots"],
                            "stop": stop,
                            "target": target,
                            "target_type": target_type,
                            "planned_risk_cash": sizing["planned_risk_cash"],
                            "force_exit_time": signal_force_exit,
                            "session_name": str(previous.get("session_name", "") or ""),
                        }
                        trades_today += 1

                        # Check stop/target inside the entry candle. If the
                        # session cutoff falls at this candle's close, flatten
                        # here rather than waiting for the following bar open.
                        exit_info = _find_exit(position, row, spread)
                        if exit_info is not None:
                            exit_reference, reason = exit_info
                            exit_time = bar_end
                            close_position(
                                exit_reference, spread, exit_time, reason
                            )
                            closed_this_bar = True
                        elif (
                            signal_force_exit is not None
                            and bar_end >= signal_force_exit
                        ):
                            if signal == "BUY":
                                exit_reference = float(row["close"])
                            else:
                                exit_reference = float(row["close"]) + spread
                            close_position(
                                exit_reference,
                                spread,
                                signal_force_exit,
                                "SESSION_END",
                            )
                            closed_this_bar = True

        # Mark open positions to market using a hypothetical immediate exit.
        unrealised_pnl = 0.0
        if position is not None:
            if position["direction"] == "BUY":
                mark_reference = float(row["close"])
            else:
                mark_reference = float(row["close"]) + spread

            mark = _calculate_trade(
                position,
                mark_reference,
                spread,
                bar_end,
                "MARK_TO_MARKET",
                tick_size=tick_size,
                tick_value=tick_value,
                contract_size=contract_size,
                commission_rate_per_side=commission_rate_per_side,
                slippage_ticks=slippage_ticks,
            )
            unrealised_pnl = mark["net_pnl"]

            daily_loss_threshold = daily_start_balance * (1 - max_daily_loss_pct)
            if balance + unrealised_pnl <= daily_loss_threshold:
                if position["direction"] == "BUY":
                    exit_reference = float(row["close"])
                else:
                    exit_reference = float(row["close"]) + spread
                exit_time = bar_end
                if exit_time.date() != current_day:
                    exit_time = (
                        timestamp.normalize()
                        + pd.Timedelta(days=1)
                        - pd.Timedelta(microseconds=1)
                    )
                close_position(
                    exit_reference, spread, exit_time, "DAILY_LOSS_LIMIT"
                )
                unrealised_pnl = 0.0
                closed_this_bar = True

        # On the last available candle, never leave an open position behind.
        if position is not None and i == len(data) - 1:
            if position["direction"] == "BUY":
                exit_reference = float(row["close"])
            else:
                exit_reference = float(row["close"]) + spread
            exit_time = bar_end
            if exit_time.date() != current_day:
                exit_time = (
                    timestamp.normalize()
                    + pd.Timedelta(days=1)
                    - pd.Timedelta(microseconds=1)
                )
            close_position(
                exit_reference, spread, exit_time, "END_OF_DATA"
            )
            unrealised_pnl = 0.0

        equity = balance + unrealised_pnl
        peak_equity = max(peak_equity, equity)
        drawdown_pct = (equity / peak_equity - 1) * 100
        equity_history.append({
            "time": bar_end,
            "balance": balance,
            "unrealised_pnl": unrealised_pnl,
            "equity": equity,
            "drawdown_pct": drawdown_pct,
        })

    return pd.DataFrame(trades), pd.DataFrame(equity_history), stats
