import unittest

import pandas as pd

from backtesting.backtest import run_backtest
from strategy.strategies.nasdaq_ny_liquidity_sweep import generate_signals


class NasdaqSessionSweepTests(unittest.TestCase):
    def _frame(self):
        idx_local = pd.date_range(
            "2026-01-05 04:30", "2026-01-05 11:15", freq="15min",
            tz="America/New_York",
        )
        idx = idx_local.tz_convert("UTC")
        frame = pd.DataFrame(index=idx)
        frame["open"] = 100.0
        frame["high"] = 101.0
        frame["low"] = 99.0
        frame["close"] = 100.0
        frame["atr_14"] = 1.0
        frame["spread"] = 0
        # At 10:30 New York, this M15 candle closes at 10:45 and can signal.
        signal_time = pd.Timestamp("2026-01-05 10:30", tz="America/New_York").tz_convert("UTC")
        frame.loc[signal_time, ["open", "high", "low", "close"]] = [
            99.3, 100.0, 98.5, 99.8
        ]
        return frame, signal_time

    def test_signal_only_after_one_hour_wait_and_inside_three_hour_window(self):
        frame, signal_time = self._frame()
        result = generate_signals(frame, lookback=20)
        self.assertEqual(result.at[signal_time, "signal"], "BUY")
        self.assertEqual(result.at[signal_time, "session_name"], "NEW_YORK_POST_OPEN")
        self.assertLess(result.at[signal_time, "stop_price"], frame.at[signal_time, "low"])
        self.assertEqual(
            result.at[signal_time, "force_exit_time"],
            pd.Timestamp("2026-01-05 16:00", tz="America/New_York").tz_convert("UTC"),
        )

    def test_dst_conversion_keeps_new_york_local_window(self):
        frame, signal_time = self._frame()
        result = generate_signals(frame, lookback=20)
        self.assertEqual(signal_time.tz_convert("America/New_York").strftime("%H:%M"), "10:30")
        self.assertEqual(result.at[signal_time, "signal"], "BUY")

    def test_custom_structural_stop_produces_exact_three_r_target(self):
        idx = pd.date_range("2026-01-05 15:30", periods=5, freq="15min", tz="UTC")
        frame = pd.DataFrame(index=idx)
        frame["open"] = [100.0, 100.0, 100.5, 101.0, 102.0]
        frame["high"] = [100.2, 101.0, 102.0, 103.1, 103.2]
        frame["low"] = [99.8, 99.9, 100.2, 100.8, 101.8]
        frame["close"] = [100.0, 100.8, 101.8, 103.0, 103.0]
        frame["atr_14"] = 1.0
        frame["spread"] = 0
        frame["signal"] = "HOLD"
        frame["session_name"] = "NEW_YORK_POST_OPEN"
        frame["stop_price"] = float("nan")
        frame["force_exit_time"] = pd.Series(pd.NaT, index=idx, dtype="datetime64[ns, UTC]")
        frame.loc[idx[0], "signal"] = "BUY"
        frame.loc[idx[0], "stop_price"] = 99.0
        frame.loc[idx[0], "force_exit_time"] = pd.Timestamp("2026-01-05 21:00", tz="UTC")

        trades, _, stats = run_backtest(
            frame,
            initial_balance=10_000,
            risk_per_trade=0.005,
            max_daily_loss_pct=0.02,
            max_trades_per_day=2,
            atr_multiplier=1.5,
            reward_risk=3.0,
            point=0.01,
            tick_size=0.01,
            tick_value=1.0,
            contract_size=1.0,
            volume_min=0.01,
            volume_max=100.0,
            volume_step=0.01,
            commission_rate_per_side=0.0,
            slippage_ticks=0.0,
            bar_minutes=15,
            last_entry_utc="23:00",
            flat_time_utc="23:45",
        )
        self.assertEqual(len(trades), 1)
        trade = trades.iloc[0]
        self.assertAlmostEqual(trade["stop"], 99.0, places=2)
        self.assertAlmostEqual(trade["target"], 103.0, places=2)
        self.assertEqual(trade["exit_reason"], "TARGET")
        self.assertEqual(stats["invalid_stop_signals"], 0)


if __name__ == "__main__":
    unittest.main()
