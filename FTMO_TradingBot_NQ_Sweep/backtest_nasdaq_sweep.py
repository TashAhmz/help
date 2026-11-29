"""Out-of-sample backtest for the NAS100 New York liquidity-sweep strategy.

Read-only MT5 access. No orders are submitted.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import MetaTrader5 as mt5
import pandas as pd

from backtesting.backtest import run_backtest
from data.market_data import MarketData
from nasdaq_config import (
    BAR_MINUTES,
    COMMISSION_RATE_PER_SIDE,
    ENTRY_WINDOW_HOURS,
    FORCE_FLAT_TIME,
    HISTORICAL_CANDLES,
    INITIAL_BALANCE,
    LAST_ENTRY_UTC,
    FLAT_TIME_UTC,
    MAX_DAILY_LOSS_PCT,
    MAX_SIGNALS_PER_DAY,
    MAX_STOP_ATR,
    MAX_TRADES_PER_DAY,
    MINIMUM_HISTORY,
    MIN_WICK_FRACTION,
    REWARD_RISK,
    RISK_PER_TRADE,
    SESSION_TIMEZONE,
    SLIPPAGE_TICKS,
    STOP_BUFFER_ATR,
    SWEEP_BUFFER_ATR,
    SWING_LOOKBACK,
    TRAIN_FRACTION,
    WAIT_AFTER_OPEN_MINUTES,
    WICK_TO_BODY,
    CASH_OPEN,
    TIMEFRAME,
    NASDAQ_SYMBOL,
)
from strategy.indicators import add_indicators
from strategy.strategies.nasdaq_ny_liquidity_sweep import generate_signals


SYMBOL_HINTS = ("NAS100", "US100", "USTEC", "NASDAQ", "USNAS")


def resolve_symbol() -> str:
    if NASDAQ_SYMBOL.strip():
        chosen = NASDAQ_SYMBOL.strip()
        if not mt5.symbol_select(chosen, True):
            raise RuntimeError(
                f"Configured NASDAQ_SYMBOL={chosen!r} is unavailable: {mt5.last_error()}"
            )
        return chosen

    all_symbols = mt5.symbols_get()
    if all_symbols is None:
        raise RuntimeError(f"Could not list MT5 symbols: {mt5.last_error()}")

    candidates = []
    for item in all_symbols:
        name = item.name.upper()
        if any(hint in name for hint in SYMBOL_HINTS):
            candidates.append(item.name)

    candidates = sorted(set(candidates))
    if len(candidates) == 1:
        if not mt5.symbol_select(candidates[0], True):
            raise RuntimeError(
                f"Could not select {candidates[0]}: {mt5.last_error()}"
            )
        return candidates[0]

    if not candidates:
        raise RuntimeError(
            "No NAS100/US100/USTEC/NASDAQ-like symbol was found in this MT5 account. "
            "Check Market Watch or run mt5.symbols_get() to identify the broker's index name."
        )

    raise RuntimeError(
        "Multiple possible Nasdaq symbols were found: " + ", ".join(candidates) +
        ". Set NASDAQ_SYMBOL in nasdaq_config.py to the exact symbol you want to test."
    )


def profit_factor(trades: pd.DataFrame) -> float:
    if trades.empty:
        return 0.0
    gains = float(trades.loc[trades.net_pnl > 0, "net_pnl"].sum())
    losses = float(-trades.loc[trades.net_pnl < 0, "net_pnl"].sum())
    if losses == 0:
        return math.inf if gains > 0 else 0.0
    return gains / losses


def main() -> None:
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialization failed: {mt5.last_error()}")

    try:
        account = mt5.account_info()
        if account is None:
            raise RuntimeError(f"Could not read MT5 account: {mt5.last_error()}")

        symbol = resolve_symbol()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"Could not read {symbol} specifications")
        if info.chart_mode != 0:
            raise RuntimeError(
                f"{symbol} uses chart_mode={info.chart_mode}, not Bid (0). "
                "This backtest assumes bid-based OHLC and must not run on Last-based candles."
            )
        if account.currency != info.currency_profit:
            raise RuntimeError(
                f"Account currency {account.currency} differs from {symbol} profit currency "
                f"{info.currency_profit}; currency conversion is not implemented."
            )

        tick_value = (
            info.trade_tick_value_loss
            if info.trade_tick_value_loss > 0
            else info.trade_tick_value
        )
        if tick_value <= 0 or info.trade_tick_size <= 0 or info.point <= 0:
            raise RuntimeError("Broker returned invalid tick/point specifications")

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
        print("=" * 64)
        print(f"Account currency: {account.currency}")
        print(f"Demo balance (not used as simulated starting equity): {account.balance:,.2f}")
        print(f"Instrument/timeframe: {symbol} / {TIMEFRAME}")
        print(f"Description: {info.description}")
        print(f"Chart mode (0=Bid, 1=Last): {info.chart_mode}")
        print(f"Contract size: {info.trade_contract_size}")
        print(f"Tick size/value: {info.trade_tick_size} / {tick_value}")
        print(f"Point/digits: {info.point} / {info.digits}")
        print(f"Volume min/step/max: {info.volume_min} / {info.volume_step} / {info.volume_max}")
        print(f"Commission assumption per side: {COMMISSION_RATE_PER_SIDE:.8f}")
        print(f"Slippage assumption per side: {SLIPPAGE_TICKS} tick(s)")

        print("\nDOWNLOADING NASDAQ HISTORICAL DATA")
        print("=" * 64)
        raw = MarketData().get_historical_data(
            symbol, timeframe=TIMEFRAME, count=HISTORICAL_CANDLES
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

        full_signals = generate_signals(
            features,
            timezone=SESSION_TIMEZONE,
            cash_open=CASH_OPEN,
            wait_after_open_minutes=WAIT_AFTER_OPEN_MINUTES,
            entry_window_hours=ENTRY_WINDOW_HOURS,
            force_flat_time=FORCE_FLAT_TIME,
            lookback=SWING_LOOKBACK,
            sweep_buffer_atr=SWEEP_BUFFER_ATR,
            stop_buffer_atr=STOP_BUFFER_ATR,
            min_wick_fraction=MIN_WICK_FRACTION,
            wick_to_body=WICK_TO_BODY,
            max_stop_atr=MAX_STOP_ATR,
            max_signals_per_day=MAX_SIGNALS_PER_DAY,
            bar_minutes=BAR_MINUTES,
        )
        test = full_signals.loc[test_index].copy()
        counts = test.signal.value_counts()

        print("\nSTRATEGY RULES")
        print("=" * 64)
        print("Underlying session: Nasdaq cash open at 09:30 New York time")
        print(f"Wait after open: {WAIT_AFTER_OPEN_MINUTES} minutes")
        print(f"Entry window: {WAIT_AFTER_OPEN_MINUTES // 60}h after open for {ENTRY_WINDOW_HOURS}h")
        print(f"Trading window (New York): 10:30 to 13:30")
        print(f"Force flat (New York): {FORCE_FLAT_TIME}")
        print(f"Swing lookback: {SWING_LOOKBACK} completed candles")
        print(f"Stop: beyond sweep wick + {STOP_BUFFER_ATR:.2f} ATR buffer")
        print(f"Target: {REWARD_RISK:.1f}R")
        print(f"Maximum signals per New York day: {MAX_SIGNALS_PER_DAY}")
        print("\nOUT-OF-SAMPLE SIGNAL COUNTS")
        print("=" * 64)
        print(f"BUY: {int(counts.get('BUY', 0))}")
        print(f"SELL: {int(counts.get('SELL', 0))}")
        print(f"HOLD: {int(counts.get('HOLD', 0))}")

        print("\nRUNNING NASDAQ LIQUIDITY-SWEEP BACKTEST")
        print("=" * 64)
        trades, equity, stats = run_backtest(
            test,
            initial_balance=INITIAL_BALANCE,
            risk_per_trade=RISK_PER_TRADE,
            max_daily_loss_pct=MAX_DAILY_LOSS_PCT,
            max_trades_per_day=MAX_TRADES_PER_DAY,
            atr_multiplier=1.5,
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

        final_equity = float(equity.equity.iloc[-1])
        total_return = (final_equity / INITIAL_BALANCE - 1.0) * 100.0
        max_dd = abs(float(equity.drawdown_pct.min()))
        rolling_daily = equity.set_index("time").equity.resample("1D").last().ffill()
        rolling_14d = rolling_daily.pct_change(14).dropna() * 100.0

        print("\nOUT-OF-SAMPLE PERFORMANCE")
        print("=" * 64)
        print(f"Initial simulated balance: ${INITIAL_BALANCE:,.2f}")
        print(f"Final equity: ${final_equity:,.2f}")
        print(f"Net P&L: ${final_equity - INITIAL_BALANCE:,.2f}")
        print(f"Return: {total_return:.2f}%")
        print(f"Maximum equity drawdown: {max_dd:.2f}%")

        print("\nTRADE STATISTICS")
        print("=" * 64)
        print(f"Completed trades: {len(trades)}")
        if not trades.empty:
            wins = trades.loc[trades.net_pnl > 0]
            print(f"Win rate: {len(wins) / len(trades) * 100:.2f}%")
            print(f"Profit factor: {profit_factor(trades):.3f}")
            print(f"Average R: {trades.r_multiple.mean():.3f}")
            print(f"Average lots: {trades.lots.mean():.3f}")
            print(f"Average holding time: {trades.holding_minutes.mean():.1f} minutes")
            print(f"Maximum holding time: {trades.holding_minutes.max():.1f} minutes")
            print(f"Commission: ${trades.commission.sum():.2f}")
            print(f"Spread cost estimate: ${trades.spread_cost.sum():.2f}")
            print(f"Slippage cost estimate: ${trades.slippage_cost.sum():.2f}")
            print("\nEXIT REASONS")
            print(trades.exit_reason.value_counts().to_string())
            print("\nLATEST 10 TRADES")
            print(trades.tail(10).to_string(index=False))

            entry_dates = pd.to_datetime(trades.entry_time, utc=True).dt.date
            exit_dates = pd.to_datetime(trades.exit_time, utc=True).dt.date
            cross_days = int((entry_dates != exit_dates).sum())
            print(f"\nTrades crossing UTC calendar days: {cross_days}")
            if cross_days:
                raise RuntimeError("A trade crossed a UTC calendar day boundary")
        else:
            print("No completed trades in the out-of-sample period.")

        print("\nRISK / EXECUTION COUNTS")
        print("=" * 64)
        for key, value in stats.items():
            print(f"{key}: {value}")

        print("\nROLLING 14-CALENDAR-DAY PERFORMANCE")
        print("=" * 64)
        print(f"Best 14-day return: {rolling_14d.max():.2f}%" if len(rolling_14d) else "Insufficient 14-day windows")
        print(f"Worst 14-day return: {rolling_14d.min():.2f}%" if len(rolling_14d) else "")
        print(f"Average 14-day return: {rolling_14d.mean():.2f}%" if len(rolling_14d) else "")
        print(f"Windows reaching 13%: {int((rolling_14d >= 13.0).sum())}" if len(rolling_14d) else "")

        # Reference figures from the earlier XAUUSD research run. These are
        # percentage metrics, but instruments/costs differ, so treat as context.
        print("\nREFERENCE: PREVIOUS XAUUSD M15 HOLDOUT (NOT LIKE-FOR-LIKE)")
        print("=" * 64)
        print("XAU opening-range breakout: +6.84% | DD 4.05% | PF 1.443 | 92 trades")
        print("XAU EMA pullback:           +3.80% | DD 11.46% | PF 1.081 | 175 trades")
        print("XAU liquidity sweep:        +1.02% | DD 3.19% | PF 1.096 | 36 trades")

        Path("logs").mkdir(parents=True, exist_ok=True)
        trades.to_csv("logs/nasdaq_ny_sweep_trades_oos.csv", index=False)
        equity.to_csv("logs/nasdaq_ny_sweep_equity_oos.csv", index=False)
        rolling_14d.rename("return_pct").to_csv("logs/nasdaq_ny_sweep_rolling_14d.csv")
        def json_safe(value):
            if isinstance(value, dict):
                return {key: json_safe(item) for key, item in value.items()}
            if isinstance(value, list):
                return [json_safe(item) for item in value]
            if isinstance(value, float) and not math.isfinite(value):
                return None
            return value

        summary = {
            "symbol": symbol,
            "timeframe": TIMEFRAME,
            "test_start": str(features.index[split_index]),
            "test_end": str(features.index[-1]),
            "initial_balance": INITIAL_BALANCE,
            "final_equity": final_equity,
            "return_pct": total_return,
            "max_drawdown_pct": max_dd,
            "trades": int(len(trades)),
            "profit_factor": profit_factor(trades),
            "risk_per_trade": RISK_PER_TRADE,
            "reward_risk": REWARD_RISK,
            "session_timezone": SESSION_TIMEZONE,
            "entry_start_after_open_minutes": WAIT_AFTER_OPEN_MINUTES,
            "entry_window_hours": ENTRY_WINDOW_HOURS,
            "force_flat_time": FORCE_FLAT_TIME,
            "broker_specs": broker,
            "commission_rate_per_side": COMMISSION_RATE_PER_SIDE,
            "slippage_ticks": SLIPPAGE_TICKS,
            "stats": stats,
            "methodology_note": (
                "Signals use prior completed swing levels and candle-close sweep/reclaim patterns. "
                "Entry is next M15 candle open. Stop is beyond the sweep wick; target is 3R from "
                "the actual simulated entry. New York local times use IANA timezone conversion. "
                "Candle-level fills, spread and slippage are approximations. No orders are sent."
            ),
        }
        Path("logs/nasdaq_ny_sweep_summary.json").write_text(
            json.dumps(json_safe(summary), indent=2, default=str, allow_nan=False), encoding="utf-8"
        )
        print("\nSAVED OUTPUTS")
        print("=" * 64)
        print("logs/nasdaq_ny_sweep_trades_oos.csv")
        print("logs/nasdaq_ny_sweep_equity_oos.csv")
        print("logs/nasdaq_ny_sweep_rolling_14d.csv")
        print("logs/nasdaq_ny_sweep_summary.json")
        print("Research only: no MT5 orders have been submitted.")

    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
