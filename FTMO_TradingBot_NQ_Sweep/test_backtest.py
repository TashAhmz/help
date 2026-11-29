"""Run the XAUUSD M15 research backtest. This script does not place orders."""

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
    LAST_ENTRY_UTC,
    MAX_DAILY_LOSS_PCT,
    MAX_TRADES_PER_DAY,
    MINIMUM_HISTORY,
    REWARD_RISK,
    RISK_PER_TRADE,
    SLIPPAGE_TICKS,
    SYMBOL,
    TARGET_14D_RETURN_PCT,
    TIMEFRAME,
    TRAIN_FRACTION,
)
from data.market_data import MarketData
from strategy.indicators import add_indicators
from strategy.strategies.ema_m15 import generate_signals


def _profit_factor(trades: pd.DataFrame) -> float:
    profits = trades.loc[trades["net_pnl"] > 0, "net_pnl"].sum()
    losses = -trades.loc[trades["net_pnl"] < 0, "net_pnl"].sum()
    if losses == 0:
        return float("inf") if profits > 0 else 0.0
    return float(profits / losses)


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
            raise RuntimeError(
                "This backtester assumes BID-based historical candles "
                "(MT5 chart_mode=0)."
            )
        if account.currency != info.currency_profit:
            raise RuntimeError(
                "Account currency differs from symbol profit currency. "
                "Currency conversion is not implemented in this version."
            )

        tick_value = (
            info.trade_tick_value_loss
            if info.trade_tick_value_loss > 0
            else info.trade_tick_value
        )
        if tick_value <= 0:
            raise RuntimeError("Broker returned an invalid tick value")

        print("\nACCOUNT AND INSTRUMENT")
        print("=" * 45)
        print(f"Account currency: {account.currency}")
        print(f"Live demo balance (not used as starting equity): {account.balance:,.2f}")
        print(f"Instrument: {SYMBOL}")
        print(f"Timeframe: {TIMEFRAME}")
        print(f"Chart mode (0=Bid, 1=Last): {info.chart_mode}")
        print(f"Contract size: {info.trade_contract_size}")
        print(f"Tick size/value: {info.trade_tick_size} / {tick_value}")
        print(f"Point: {info.point}")
        print(f"Volume min/step/max: {info.volume_min} / {info.volume_step} / {info.volume_max}")

        print("\nDOWNLOADING HISTORICAL DATA")
        print("=" * 45)
        market = MarketData()
        raw = market.get_historical_data(
            SYMBOL,
            timeframe=TIMEFRAME,
            count=HISTORICAL_CANDLES,
        )
        if len(raw) < MINIMUM_HISTORY:
            raise RuntimeError(
                f"Only {len(raw)} candles were returned; minimum is {MINIMUM_HISTORY}. "
                "Increase MT5's 'Max. bars in chart' setting, then retry."
            )

        data = add_indicators(raw)
        data = generate_signals(data)

        split_index = int(len(data) * TRAIN_FRACTION)
        if split_index < 2 or split_index >= len(data):
            raise RuntimeError("Invalid chronological train/test split")

        # Include one completed pre-test candle as signal context. It is not
        # itself part of the out-of-sample return measurement.
        test_data = data.iloc[split_index - 1 :].copy()

        print(f"Total candles: {len(data):,}")
        print(f"Development candles: {split_index:,}")
        print(f"Out-of-sample candles (including one context candle): {len(test_data):,}")
        print(f"Out-of-sample begins: {data.index[split_index]}")
        print(f"Data ends: {data.index[-1]}")
        print("\nSIGNAL COUNTS IN FULL DATA")
        print(data["signal"].value_counts().to_string())

        trades, equity, stats = run_backtest(
            test_data,
            initial_balance=INITIAL_BALANCE,
            risk_per_trade=RISK_PER_TRADE,
            max_daily_loss_pct=MAX_DAILY_LOSS_PCT,
            max_trades_per_day=MAX_TRADES_PER_DAY,
            atr_multiplier=ATR_MULTIPLIER,
            reward_risk=REWARD_RISK,
            point=info.point,
            tick_size=info.trade_tick_size,
            tick_value=tick_value,
            contract_size=info.trade_contract_size,
            volume_min=info.volume_min,
            volume_max=info.volume_max,
            volume_step=info.volume_step,
            commission_rate_per_side=COMMISSION_RATE_PER_SIDE,
            slippage_ticks=SLIPPAGE_TICKS,
            bar_minutes=BAR_MINUTES,
            last_entry_utc=LAST_ENTRY_UTC,
            flat_time_utc=FLAT_TIME_UTC,
        )

        if equity.empty:
            raise RuntimeError("Backtester returned an empty equity curve")

        final_equity = float(equity["equity"].iloc[-1])
        total_return_pct = (final_equity / INITIAL_BALANCE - 1) * 100
        max_drawdown_pct = abs(float(equity["drawdown_pct"].min()))

        print("\nOUT-OF-SAMPLE PERFORMANCE")
        print("=" * 45)
        print(f"Initial simulated balance: ${INITIAL_BALANCE:,.2f}")
        print(f"Final equity:              ${final_equity:,.2f}")
        print(f"Net P&L:                   ${final_equity - INITIAL_BALANCE:,.2f}")
        print(f"Return:                    {total_return_pct:.2f}%")
        print(f"Maximum equity drawdown:   {max_drawdown_pct:.2f}%")

        print("\nRISK / EXECUTION COUNTS")
        print("=" * 45)
        for key, value in stats.items():
            print(f"{key}: {value}")

        metrics = {
            "initial_balance": INITIAL_BALANCE,
            "final_equity": final_equity,
            "net_pnl": final_equity - INITIAL_BALANCE,
            "return_pct": total_return_pct,
            "max_drawdown_pct": max_drawdown_pct,
            "trades": int(len(trades)),
        }

        if not trades.empty:
            winning = trades.loc[trades["net_pnl"] > 0]
            losing = trades.loc[trades["net_pnl"] < 0]
            metrics.update(
                {
                    "win_rate_pct": len(winning) / len(trades) * 100,
                    "profit_factor": _profit_factor(trades),
                    "average_r": float(trades["r_multiple"].mean()),
                    "average_lot_size": float(trades["lots"].mean()),
                    "average_holding_minutes": float(trades["holding_minutes"].mean()),
                    "maximum_holding_minutes": float(trades["holding_minutes"].max()),
                    "gross_profit": float(winning["net_pnl"].sum()),
                    "gross_loss": float(losing["net_pnl"].sum()),
                    "commission_total": float(trades["commission"].sum()),
                    "spread_cost_total": float(trades["spread_cost"].sum()),
                    "slippage_cost_total": float(trades["slippage_cost"].sum()),
                    "buy_trades": int((trades["direction"] == "BUY").sum()),
                    "sell_trades": int((trades["direction"] == "SELL").sum()),
                }
            )

            entry_dates = pd.to_datetime(trades["entry_time"], utc=True).dt.date
            exit_dates = pd.to_datetime(trades["exit_time"], utc=True).dt.date
            cross_day_count = int((entry_dates != exit_dates).sum())
            metrics["cross_utc_day_trades"] = cross_day_count

            print("\nTRADE STATISTICS")
            print("=" * 45)
            print(f"Completed trades: {len(trades)}")
            print(f"Win rate: {metrics['win_rate_pct']:.2f}%")
            print(f"Profit factor: {metrics['profit_factor']:.3f}")
            print(f"Average R: {metrics['average_r']:.3f}")
            print(f"Average lots: {metrics['average_lot_size']:.3f}")
            print(f"Average holding time: {metrics['average_holding_minutes']:.1f} minutes")
            print(f"Maximum holding time: {metrics['maximum_holding_minutes']:.1f} minutes")
            print(f"Commission: ${metrics['commission_total']:.2f}")
            print(f"Spread cost estimate: ${metrics['spread_cost_total']:.2f}")
            print(f"Slippage cost estimate: ${metrics['slippage_cost_total']:.2f}")
            print(f"Trades crossing UTC calendar days: {cross_day_count}")
            print("\nEXIT REASONS")
            print(trades["exit_reason"].value_counts().to_string())
            print("\nLATEST 10 TRADES")
            print(trades.tail(10).to_string(index=False))

            if cross_day_count:
                raise RuntimeError(
                    "A trade crossed a UTC calendar day; inspect backtest logic before proceeding."
                )
        else:
            print("\nNo trades passed the configured risk and session constraints.")

        # Daily equity marks; forward fill non-trading dates so a 14-day
        # window means 14 calendar days, not 14 trading sessions.
        daily_equity = (
            equity.set_index("time")["equity"]
            .resample("1D")
            .last()
            .ffill()
        )
        rolling_14d = daily_equity.pct_change(14).dropna() * 100

        print("\nROLLING 14-CALENDAR-DAY PERFORMANCE")
        print("=" * 45)
        print(f"Target: {TARGET_14D_RETURN_PCT:.2f}%")
        if rolling_14d.empty:
            print("Insufficient out-of-sample history for a full 14-day window.")
            metrics["rolling_14d_windows"] = 0
            metrics["rolling_14d_target_hits"] = 0
        else:
            target_hits = int((rolling_14d >= TARGET_14D_RETURN_PCT).sum())
            metrics["best_14d_return_pct"] = float(rolling_14d.max())
            metrics["worst_14d_return_pct"] = float(rolling_14d.min())
            metrics["average_14d_return_pct"] = float(rolling_14d.mean())
            metrics["rolling_14d_windows"] = int(len(rolling_14d))
            metrics["rolling_14d_target_hits"] = target_hits
            print(f"Best 14-day return: {rolling_14d.max():.2f}%")
            print(f"Worst 14-day return: {rolling_14d.min():.2f}%")
            print(f"Average 14-day return: {rolling_14d.mean():.2f}%")
            print(f"Windows tested: {len(rolling_14d)}")
            print(f"Windows reaching target: {target_hits}")

        Path("logs").mkdir(parents=True, exist_ok=True)
        trades.to_csv("logs/trades_oos.csv", index=False)
        equity.to_csv("logs/equity_oos.csv", index=False)
        rolling_14d.rename("return_pct").to_csv("logs/rolling_14d_returns.csv")
        # JSON has no native representation for Infinity/NaN. Keep any
        # non-finite report metric readable instead of failing the run.
        safe_metrics = {}
        for key, value in metrics.items():
            if isinstance(value, float) and not math.isfinite(value):
                safe_metrics[key] = (
                    "Infinity" if value > 0
                    else "-Infinity" if value < 0
                    else None
                )
            else:
                safe_metrics[key] = value
        with open("logs/summary.json", "w", encoding="utf-8") as handle:
            json.dump({"metrics": safe_metrics, "run_settings": {
                "symbol": SYMBOL,
                "timeframe": TIMEFRAME,
                "risk_per_trade": RISK_PER_TRADE,
                "max_daily_loss_pct": MAX_DAILY_LOSS_PCT,
                "max_trades_per_day": MAX_TRADES_PER_DAY,
                "atr_multiplier": ATR_MULTIPLIER,
                "reward_risk": REWARD_RISK,
                "last_entry_utc": LAST_ENTRY_UTC,
                "flat_time_utc": FLAT_TIME_UTC,
                "commission_rate_per_side": COMMISSION_RATE_PER_SIDE,
                "slippage_ticks_per_side": SLIPPAGE_TICKS,
            }, "execution_stats": stats}, handle, indent=2, allow_nan=False)

        print("\nSAVED OUTPUTS")
        print("=" * 45)
        print("logs/trades_oos.csv")
        print("logs/equity_oos.csv")
        print("logs/rolling_14d_returns.csv")
        print("logs/summary.json")
        print("\nResearch only: no MT5 orders have been submitted.")

    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
