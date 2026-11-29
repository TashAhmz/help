"""Compare five XAUUSD M15 strategies on the same chronological holdout.

Research only. This script downloads read-only MT5 history and never sends
trade requests. All strategies share account, risk, sizing and execution-cost
assumptions. VWAP mean-reversion may use a signal-time VWAP target.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import MetaTrader5 as mt5
import pandas as pd

from backtesting.backtest import run_backtest
from config import (
    ATR_MULTIPLIER,
    BAR_MINUTES,
    COMMISSION_RATE_PER_SIDE,
    FLAT_TIME_UTC,
    HISTORICAL_CANDLES,
    INITIAL_BALANCE,
    INTRADAY_WINDOWS,
    LAST_ENTRY_UTC,
    MAX_DAILY_LOSS_PCT,
    MAX_TRADES_PER_DAY,
    MINIMUM_HISTORY,
    MOMENTUM_ATR_BASELINE_LOOKBACK,
    MOMENTUM_ATR_EXPANSION_RATIO,
    MOMENTUM_LOOKBACK,
    MOMENTUM_MIN_BODY_FRACTION,
    MOMENTUM_MIN_RELATIVE_TICK_VOLUME,
    MOMENTUM_RSI_LONG_MIN,
    MOMENTUM_RSI_SHORT_MAX,
    ORB_BREAKOUT_BUFFER_ATR,
    ORB_LONG_RSI_THRESHOLD,
    ORB_MAXIMUM_RANGE_ATR,
    ORB_MINIMUM_RANGE_ATR,
    ORB_REQUIRE_EMA20_CONFIRMATION,
    ORB_SESSIONS,
    ORB_SHORT_RSI_THRESHOLD,
    REWARD_RISK,
    RISK_PER_TRADE,
    SLIPPAGE_TICKS,
    SWEEP_LOOKBACK,
    SWEEP_BUFFER_ATR,
    SWEEP_MIN_WICK_FRACTION,
    SWEEP_RSI_LONG_MAX,
    SWEEP_RSI_SHORT_MIN,
    SWEEP_WICK_TO_BODY,
    SYMBOL,
    TARGET_14D_RETURN_PCT,
    TIMEFRAME,
    TRAIN_FRACTION,
    VWAP_ENTRY_ZSCORE,
    VWAP_MAX_TARGET_ATR,
    VWAP_MIN_TARGET_ATR,
    VWAP_RSI_LONG_MAX,
    VWAP_RSI_SHORT_MIN,
    VWAP_STD_LOOKBACK,
)
from data.market_data import MarketData
from strategy.indicators import add_indicators
from strategy.strategies.ema_m15 import generate_signals as ema_signals
from strategy.strategies.opening_range_breakout import generate_signals as orb_signals
from strategy.strategies.vwap_mean_reversion import generate_signals as vwap_signals
from strategy.strategies.momentum_expansion import generate_signals as momentum_signals
from strategy.strategies.liquidity_sweep_reversal import generate_signals as sweep_signals


def _profit_factor(trades: pd.DataFrame) -> float:
    if trades.empty:
        return 0.0
    profits = float(trades.loc[trades["net_pnl"] > 0, "net_pnl"].sum())
    losses = float(-trades.loc[trades["net_pnl"] < 0, "net_pnl"].sum())
    if losses == 0:
        return math.inf if profits > 0 else 0.0
    return profits / losses


def _rolling_returns(equity: pd.DataFrame) -> pd.Series:
    if equity.empty:
        return pd.Series(dtype=float)
    daily = (
        equity.set_index("time")["equity"]
        .resample("1D")
        .last()
        .ffill()
    )
    return daily.pct_change(14).dropna() * 100.0


def _session_breakdown(trades: pd.DataFrame, output_path: Path) -> None:
    if trades.empty or "session_name" not in trades.columns:
        return
    rows = []
    for session_name, group in trades.groupby("session_name", dropna=False):
        rows.append({
            "session": session_name or "UNSPECIFIED",
            "trades": int(len(group)),
            "net_pnl": float(group["net_pnl"].sum()),
            "win_rate_pct": float((group["net_pnl"] > 0).mean() * 100.0),
            "profit_factor": _profit_factor(group),
            "average_r": float(group["r_multiple"].mean()),
            "average_holding_minutes": float(group["holding_minutes"].mean()),
        })
    pd.DataFrame(rows).to_csv(output_path, index=False)


def _run_one(name: str, signals: pd.DataFrame, broker: dict):
    trades, equity, stats = run_backtest(
        signals,
        initial_balance=INITIAL_BALANCE,
        risk_per_trade=RISK_PER_TRADE,
        max_daily_loss_pct=MAX_DAILY_LOSS_PCT,
        max_trades_per_day=MAX_TRADES_PER_DAY,
        atr_multiplier=ATR_MULTIPLIER,
        reward_risk=REWARD_RISK,
        point=broker["point"],
        tick_size=broker["tick_size"],
        tick_value=broker["tick_value"],
        contract_size=broker["contract_size"],
        volume_min=broker["volume_min"],
        volume_max=broker["volume_max"],
        volume_step=broker["volume_step"],
        commission_rate_per_side=COMMISSION_RATE_PER_SIDE,
        slippage_ticks=SLIPPAGE_TICKS,
        bar_minutes=BAR_MINUTES,
        last_entry_utc=LAST_ENTRY_UTC,
        flat_time_utc=FLAT_TIME_UTC,
    )

    if equity.empty:
        raise RuntimeError(f"{name} produced an empty equity curve")

    final_equity = float(equity["equity"].iloc[-1])
    return_pct = (final_equity / INITIAL_BALANCE - 1.0) * 100.0
    max_drawdown = abs(float(equity["drawdown_pct"].min()))
    rolling = _rolling_returns(equity)

    if trades.empty:
        wins = losses = trades
        win_rate = average_r = average_hold = maximum_hold = 0.0
        commission_total = spread_total = slippage_total = 0.0
    else:
        wins = trades.loc[trades["net_pnl"] > 0]
        losses = trades.loc[trades["net_pnl"] < 0]
        win_rate = len(wins) / len(trades) * 100.0
        average_r = float(trades["r_multiple"].mean())
        average_hold = float(trades["holding_minutes"].mean())
        maximum_hold = float(trades["holding_minutes"].max())
        commission_total = float(trades["commission"].sum())
        spread_total = float(trades["spread_cost"].sum())
        slippage_total = float(trades["slippage_cost"].sum())

    result = {
        "strategy": name,
        "initial_balance": INITIAL_BALANCE,
        "final_equity": final_equity,
        "net_pnl": final_equity - INITIAL_BALANCE,
        "return_pct": return_pct,
        "max_drawdown_pct": max_drawdown,
        "trades": int(len(trades)),
        "win_rate_pct": win_rate,
        "profit_factor": _profit_factor(trades),
        "average_r": average_r,
        "average_holding_minutes": average_hold,
        "maximum_holding_minutes": maximum_hold,
        "commission_total": commission_total,
        "spread_cost_total": spread_total,
        "slippage_cost_total": slippage_total,
        "best_14d_return_pct": float(rolling.max()) if len(rolling) else None,
        "worst_14d_return_pct": float(rolling.min()) if len(rolling) else None,
        "average_14d_return_pct": float(rolling.mean()) if len(rolling) else None,
        "rolling_14d_windows": int(len(rolling)),
        "rolling_14d_target_hits": int((rolling >= TARGET_14D_RETURN_PCT).sum()),
        "stats": stats,
    }

    if len(trades):
        entry_dates = pd.to_datetime(trades["entry_time"], utc=True).dt.date
        exit_dates = pd.to_datetime(trades["exit_time"], utc=True).dt.date
        result["cross_utc_day_trades"] = int((entry_dates != exit_dates).sum())
    else:
        result["cross_utc_day_trades"] = 0

    safe_name = name.lower().replace(" ", "_").replace("/", "_")
    log_dir = Path("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    trades.to_csv(log_dir / f"{safe_name}_trades_oos.csv", index=False)
    equity.to_csv(log_dir / f"{safe_name}_equity_oos.csv", index=False)
    rolling.rename("return_pct").to_csv(log_dir / f"{safe_name}_rolling_14d.csv")
    _session_breakdown(trades, log_dir / f"{safe_name}_session_breakdown.csv")

    return result, trades, equity, rolling


def _json_safe(value):
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def main() -> None:
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialization failed: {mt5.last_error()}")

    try:
        account = mt5.account_info()
        if account is None:
            raise RuntimeError(f"Could not read MT5 account: {mt5.last_error()}")
        if not mt5.symbol_select(SYMBOL, True):
            raise RuntimeError(f"Could not select {SYMBOL}: {mt5.last_error()}")

        info = mt5.symbol_info(SYMBOL)
        if info is None:
            raise RuntimeError(f"Could not read {SYMBOL} specifications")
        if info.chart_mode != 0:
            raise RuntimeError("This research engine expects bid-based MT5 candles")
        if account.currency != info.currency_profit:
            raise RuntimeError("Account currency conversion is not implemented")

        tick_value = (
            info.trade_tick_value_loss
            if info.trade_tick_value_loss > 0
            else info.trade_tick_value
        )
        if tick_value <= 0:
            raise RuntimeError("Broker returned an invalid tick value")

        broker = {
            "point": float(info.point),
            "tick_size": float(info.trade_tick_size),
            "tick_value": float(tick_value),
            "contract_size": float(info.trade_contract_size),
            "volume_min": float(info.volume_min),
            "volume_max": float(info.volume_max),
            "volume_step": float(info.volume_step),
        }

        print("\nACCOUNT AND INSTRUMENT")
        print("=" * 56)
        print(f"Account currency: {account.currency}")
        print(f"Demo balance (not used as simulated starting equity): {account.balance:,.2f}")
        print(f"Instrument/timeframe: {SYMBOL} / {TIMEFRAME}")
        print(f"Contract/tick size/tick value: {info.trade_contract_size} / {info.trade_tick_size} / {tick_value}")
        print(f"Volume min/step/max: {info.volume_min} / {info.volume_step} / {info.volume_max}")

        print("\nDOWNLOADING SHARED HISTORICAL DATA")
        print("=" * 56)
        raw = MarketData().get_historical_data(
            SYMBOL, timeframe=TIMEFRAME, count=HISTORICAL_CANDLES
        )
        if len(raw) < MINIMUM_HISTORY:
            raise RuntimeError(
                f"Only {len(raw)} candles returned; minimum is {MINIMUM_HISTORY}. "
                "Increase MT5 Max. bars in chart and retry."
            )

        features = add_indicators(raw)
        split_index = int(len(features) * TRAIN_FRACTION)
        if split_index < 2 or split_index >= len(features):
            raise RuntimeError("Invalid chronological train/test split")
        test_index = features.index[split_index - 1 :]

        print(f"Total candles: {len(features):,}")
        print(f"Development candles: {split_index:,}")
        print(f"Out-of-sample candles (including context): {len(test_index):,}")
        print(f"Out-of-sample begins: {features.index[split_index]}")
        print(f"Data ends: {features.index[-1]}")
        print("\nAll strategy signals are calculated chronologically before slicing the same holdout.")

        # Generate every strategy on the same full chronological feature set.
        full_signal_sets = {
            "EMA M15 benchmark": ema_signals(features),
            "Opening-range breakout": orb_signals(
                features,
                sessions=ORB_SESSIONS,
                bar_minutes=BAR_MINUTES,
                breakout_buffer_atr=ORB_BREAKOUT_BUFFER_ATR,
                minimum_range_atr=ORB_MINIMUM_RANGE_ATR,
                maximum_range_atr=ORB_MAXIMUM_RANGE_ATR,
                long_rsi_threshold=ORB_LONG_RSI_THRESHOLD,
                short_rsi_threshold=ORB_SHORT_RSI_THRESHOLD,
                require_ema20_confirmation=ORB_REQUIRE_EMA20_CONFIRMATION,
            ),
            "VWAP mean reversion": vwap_signals(
                features,
                windows=INTRADAY_WINDOWS,
                entry_zscore=VWAP_ENTRY_ZSCORE,
                long_rsi_max=VWAP_RSI_LONG_MAX,
                short_rsi_min=VWAP_RSI_SHORT_MIN,
                min_target_atr=VWAP_MIN_TARGET_ATR,
                max_target_atr=VWAP_MAX_TARGET_ATR,
                std_lookback=VWAP_STD_LOOKBACK,
            ),
            "Momentum expansion": momentum_signals(
                features,
                windows=INTRADAY_WINDOWS,
                lookback=MOMENTUM_LOOKBACK,
                atr_baseline_lookback=MOMENTUM_ATR_BASELINE_LOOKBACK,
                atr_expansion_ratio=MOMENTUM_ATR_EXPANSION_RATIO,
                min_body_fraction=MOMENTUM_MIN_BODY_FRACTION,
                min_relative_tick_volume=MOMENTUM_MIN_RELATIVE_TICK_VOLUME,
                long_rsi_min=MOMENTUM_RSI_LONG_MIN,
                short_rsi_max=MOMENTUM_RSI_SHORT_MAX,
            ),
            "Liquidity sweep reversal": sweep_signals(
                features,
                windows=INTRADAY_WINDOWS,
                lookback=SWEEP_LOOKBACK,
                sweep_buffer_atr=SWEEP_BUFFER_ATR,
                min_wick_fraction=SWEEP_MIN_WICK_FRACTION,
                wick_to_body=SWEEP_WICK_TO_BODY,
                long_rsi_max=SWEEP_RSI_LONG_MAX,
                short_rsi_min=SWEEP_RSI_SHORT_MIN,
            ),
        }

        print("\nOUT-OF-SAMPLE SIGNAL COUNTS")
        print("=" * 56)
        test_signal_sets: dict[str, pd.DataFrame] = {}
        for name, full_signals in full_signal_sets.items():
            test_signals = full_signals.loc[test_index].copy()
            test_signal_sets[name] = test_signals
            counts = test_signals["signal"].value_counts()
            buys = int(counts.get("BUY", 0))
            sells = int(counts.get("SELL", 0))
            holds = int(counts.get("HOLD", 0))
            print(f"\n{name}: BUY {buys} | SELL {sells} | HOLD {holds}")
            if "session_name" in test_signals.columns:
                session_counts = test_signals.loc[
                    test_signals["signal"] != "HOLD", "session_name"
                ].replace("", "UNSPECIFIED").value_counts()
                if not session_counts.empty:
                    print("Signals by session:")
                    print(session_counts.to_string())

        results = []
        for name, signal_data in test_signal_sets.items():
            print(f"\nRunning {name}...")
            result, trades, equity, rolling = _run_one(name, signal_data, broker)
            results.append(result)
            print(
                f"{name}: {result['return_pct']:.2f}% return | "
                f"{result['max_drawdown_pct']:.2f}% max DD | "
                f"{result['trades']} trades | PF {result['profit_factor']:.3f}"
            )
            if result["cross_utc_day_trades"]:
                raise RuntimeError(f"{name} generated a trade crossing a UTC day boundary")

        comparison = pd.DataFrame([
            {key: value for key, value in result.items() if key != "stats"}
            for result in results
        ])
        Path("logs").mkdir(parents=True, exist_ok=True)
        comparison.to_csv("logs/strategy_comparison.csv", index=False)

        summary = {
            "symbol": SYMBOL,
            "timeframe": TIMEFRAME,
            "total_candles": int(len(features)),
            "development_candles": int(split_index),
            "test_start": str(features.index[split_index]),
            "test_end": str(features.index[-1]),
            "starting_equity": INITIAL_BALANCE,
            "risk_per_trade": RISK_PER_TRADE,
            "commission_rate_per_side": COMMISSION_RATE_PER_SIDE,
            "slippage_ticks_per_side": SLIPPAGE_TICKS,
            "opening_range_sessions": ORB_SESSIONS,
            "other_intraday_windows": INTRADAY_WINDOWS,
            "results": results,
            "methodology_note": (
                "All strategies use the same chronological 70/30 holdout and "
                "the same risk, position sizing, spread, commission and slippage "
                "assumptions. Rolling 14-calendar-day windows overlap and are "
                "not independent. Candle-level fills are approximate; no orders "
                "are sent. VWAP uses tick volume as a CFD activity proxy."
            ),
        }
        Path("logs/strategy_comparison.json").write_text(
            json.dumps(_json_safe(summary), indent=2), encoding="utf-8"
        )

        show_columns = [
            "strategy", "return_pct", "max_drawdown_pct", "trades",
            "win_rate_pct", "profit_factor", "average_r",
            "average_holding_minutes", "best_14d_return_pct",
            "rolling_14d_target_hits",
        ]
        print("\nSTRATEGY COMPARISON")
        print("=" * 120)
        print(comparison[show_columns].to_string(index=False))
        print("\nSaved individual trade/equity reports, session breakdowns, and combined comparison in logs/.")
        print("Research only: no MT5 orders have been submitted.")

    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
