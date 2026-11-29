"""Offline tests for all four intraday strategy concepts and the shared engine."""

import unittest

import numpy as np
import pandas as pd

from backtesting.backtest import run_backtest
from config import INTRADAY_WINDOWS, ORB_SESSIONS
from strategy.strategies.liquidity_sweep_reversal import generate_signals as sweep_signals
from strategy.strategies.momentum_expansion import generate_signals as momentum_signals
from strategy.strategies.opening_range_breakout import generate_signals as orb_signals
from strategy.strategies.vwap_mean_reversion import generate_signals as vwap_signals


class StrategySignalTests(unittest.TestCase):
    def _base_frame(self, index):
        n = len(index)
        close = 100.0 + np.sin(np.arange(n) / 4.0) * 0.08
        frame = pd.DataFrame(index=index)
        frame["open"] = close - 0.015
        frame["high"] = close + 0.06
        frame["low"] = close - 0.06
        frame["close"] = close
        frame["ema_20"] = 99.9
        frame["ema_50"] = 99.8
        frame["ema_200"] = 99.7
        frame["rsi_14"] = 50.0
        frame["atr_14"] = 1.0
        frame["volume"] = 100.0
        frame["spread"] = 47
        return frame

    def test_vwap_mean_reversion_sets_vwap_target(self):
        index = pd.date_range(
            "2026-01-05 00:00", "2026-01-05 11:00", freq="15min", tz="UTC"
        )
        frame = self._base_frame(index)
        signal_time = pd.Timestamp("2026-01-05 10:00", tz="UTC")
        previous_time = signal_time - pd.Timedelta(minutes=15)

        frame.loc[previous_time, ["open", "high", "low", "close", "rsi_14", "atr_14"]] = [
            97.0, 97.6, 96.8, 97.2, 34.0, 1.0
        ]
        frame.loc[signal_time, ["open", "high", "low", "close", "rsi_14", "atr_14"]] = [
            97.3, 98.4, 97.1, 98.1, 38.0, 1.0
        ]

        result = vwap_signals(
            frame,
            windows=INTRADAY_WINDOWS,
            entry_zscore=1.5,
            long_rsi_max=42.0,
            short_rsi_min=58.0,
            min_target_atr=0.75,
            max_target_atr=3.0,
            std_lookback=32,
        )

        self.assertEqual(result.at[signal_time, "signal"], "BUY")
        self.assertGreater(result.at[signal_time, "target_price"], 98.1)
        self.assertEqual(result.at[signal_time, "session_name"], "LONDON")

    def test_momentum_expansion_detects_confirmed_breakout(self):
        index = pd.date_range(
            "2026-01-03 00:00", periods=300, freq="15min", tz="UTC"
        )
        frame = self._base_frame(index)
        frame["close"] = 100.0 + np.arange(len(frame)) * 0.01
        frame["open"] = frame["close"] - 0.03
        frame["high"] = frame["close"] + 0.05
        frame["low"] = frame["open"] - 0.05
        frame["ema_20"] = frame["close"] - 0.10
        frame["ema_50"] = frame["close"] - 0.20
        frame["ema_200"] = frame["close"] - 0.30
        frame["rsi_14"] = 65.0
        frame["atr_14"] = 1.0
        frame["volume"] = 100.0

        signal_time = pd.Timestamp("2026-01-05 09:00", tz="UTC")
        frame.loc[signal_time, ["open", "high", "low", "close", "rsi_14", "atr_14", "volume"]] = [
            103.0, 105.0, 102.9, 104.8, 66.0, 1.5, 250.0
        ]
        frame.loc[signal_time, "ema_20"] = 104.0
        frame.loc[signal_time, "ema_50"] = 103.5
        frame.loc[signal_time, "ema_200"] = 102.5

        result = momentum_signals(
            frame,
            windows=INTRADAY_WINDOWS,
            lookback=20,
            atr_baseline_lookback=48,
            atr_expansion_ratio=1.10,
            min_body_fraction=0.60,
            min_relative_tick_volume=1.15,
            long_rsi_min=58.0,
            short_rsi_max=42.0,
        )

        self.assertEqual(result.at[signal_time, "signal"], "BUY")
        self.assertEqual(result.at[signal_time, "session_name"], "LONDON")

    def test_liquidity_sweep_reversal_detects_reclaimed_low(self):
        index = pd.date_range(
            "2026-01-05 04:00", "2026-01-05 09:00", freq="15min", tz="UTC"
        )
        frame = self._base_frame(index)
        frame["open"] = 100.0
        frame["high"] = 101.0
        frame["low"] = 99.0
        frame["close"] = 100.0
        frame["atr_14"] = 1.0
        frame["rsi_14"] = 40.0

        signal_time = pd.Timestamp("2026-01-05 09:00", tz="UTC")
        frame.loc[signal_time, ["open", "high", "low", "close", "rsi_14"]] = [
            99.5, 100.3, 98.5, 100.1, 40.0
        ]

        result = sweep_signals(
            frame,
            windows=INTRADAY_WINDOWS,
            lookback=20,
            sweep_buffer_atr=0.05,
            min_wick_fraction=0.30,
            wick_to_body=1.20,
            long_rsi_max=48.0,
            short_rsi_min=52.0,
        )

        self.assertEqual(result.at[signal_time, "signal"], "BUY")
        self.assertEqual(result.at[signal_time, "session_name"], "LONDON")

    def test_existing_opening_range_strategy_still_generates_signals(self):
        index = pd.date_range(
            "2026-01-05 07:00", "2026-01-05 12:00", freq="15min", tz="UTC"
        )
        frame = self._base_frame(index)
        range_mask = (frame.index >= pd.Timestamp("2026-01-05 08:00", tz="UTC")) & (
            frame.index < pd.Timestamp("2026-01-05 09:00", tz="UTC")
        )
        frame.loc[range_mask, "high"] = 101.0
        frame.loc[range_mask, "low"] = 99.5
        breakout_time = pd.Timestamp("2026-01-05 09:00", tz="UTC")
        frame.loc[breakout_time, ["open", "high", "low", "close", "ema_20", "rsi_14"]] = [
            100.8, 102.2, 100.7, 102.0, 100.5, 60.0
        ]

        result = orb_signals(frame, sessions=ORB_SESSIONS, bar_minutes=15)
        self.assertEqual(result.at[breakout_time, "signal"], "BUY")
        self.assertEqual(result.at[breakout_time, "session_name"], "LONDON")


class SharedBacktestTests(unittest.TestCase):
    def test_signal_specific_vwap_target_is_used(self):
        index = pd.date_range(
            "2026-01-05 10:00", periods=4, freq="15min", tz="UTC"
        )
        frame = pd.DataFrame(index=index)
        frame["open"] = [100.0, 100.0, 100.2, 100.3]
        frame["high"] = [100.2, 100.2, 100.6, 100.4]
        frame["low"] = [99.8, 99.8, 100.1, 100.2]
        frame["close"] = [100.0, 100.1, 100.5, 100.3]
        frame["atr_14"] = 1.0
        frame["spread"] = 0
        frame["signal"] = "HOLD"
        frame["target_price"] = float("nan")
        frame.loc[index[0], "signal"] = "BUY"
        frame.loc[index[0], "target_price"] = 100.50
        frame["session_name"] = "LONDON"
        frame["force_exit_time"] = pd.NaT

        trades, equity, stats = run_backtest(
            frame,
            initial_balance=10_000,
            risk_per_trade=0.005,
            max_daily_loss_pct=0.02,
            max_trades_per_day=5,
            atr_multiplier=1.5,
            reward_risk=2.0,
            point=0.01,
            tick_size=0.01,
            tick_value=1.0,
            contract_size=100.0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            commission_rate_per_side=0.000007,
            slippage_ticks=1.0,
            bar_minutes=15,
            last_entry_utc="18:00",
            flat_time_utc="20:45",
        )

        self.assertFalse(trades.empty)
        self.assertEqual(trades.iloc[0]["target_type"], "STRATEGY_TARGET")
        self.assertAlmostEqual(trades.iloc[0]["target"], 100.50, places=2)
        self.assertGreater(len(equity), 0)
        self.assertEqual(stats["invalid_target_signals"], 0)


if __name__ == "__main__":
    unittest.main()
