"""Offline tests for session timing and session-specific exits."""

import unittest

import pandas as pd

from backtesting.backtest import run_backtest
from strategy.strategies.opening_range_breakout import generate_signals


class OpeningRangeStrategyTests(unittest.TestCase):
    def _market_frame(self, start, end):
        index = pd.date_range(start, end, freq="15min", tz="UTC")
        frame = pd.DataFrame(index=index)
        frame["open"] = 100.0
        frame["high"] = 101.0
        frame["low"] = 99.5
        frame["close"] = 100.0
        frame["ema_20"] = 100.0
        frame["rsi_14"] = 50.0
        frame["atr_14"] = 2.0
        frame["spread"] = 47
        return frame

    def test_london_and_new_york_dst_aware_breakouts(self):
        # In January, London 08:00 is 08:00 UTC and New York 08:00 is 13:00 UTC.
        frame = self._market_frame("2026-01-05 07:00", "2026-01-05 17:00")

        # London breakout candle starts 09:00 UTC.
        frame.loc[pd.Timestamp("2026-01-05 09:00", tz="UTC"),
                  ["open", "high", "low", "close", "ema_20", "rsi_14"]] = [
            100.8, 102.2, 100.7, 102.0, 100.5, 60.0
        ]

        # New York breakout candle starts 14:00 UTC.
        frame.loc[pd.Timestamp("2026-01-05 14:00", tz="UTC"),
                  ["open", "high", "low", "close", "ema_20", "rsi_14"]] = [
            100.8, 102.2, 100.7, 102.0, 100.5, 60.0
        ]

        signals = generate_signals(frame)
        london_time = pd.Timestamp("2026-01-05 09:00", tz="UTC")
        ny_time = pd.Timestamp("2026-01-05 14:00", tz="UTC")

        self.assertEqual(signals.at[london_time, "signal"], "BUY")
        self.assertEqual(signals.at[london_time, "session_name"], "LONDON")
        self.assertEqual(
            signals.at[london_time, "force_exit_time"],
            pd.Timestamp("2026-01-05 11:30", tz="UTC"),
        )

        self.assertEqual(signals.at[ny_time, "signal"], "BUY")
        self.assertEqual(signals.at[ny_time, "session_name"], "NEW_YORK")
        self.assertEqual(
            signals.at[ny_time, "force_exit_time"],
            pd.Timestamp("2026-01-05 16:00", tz="UTC"),
        )

        # Exactly one signal per session for this local date.
        self.assertEqual(int((signals["signal"] != "HOLD").sum()), 2)

    def test_summer_daylight_saving_offsets(self):
        # In July, London 08:00 is 07:00 UTC and New York 08:00 is 12:00 UTC.
        frame = self._market_frame("2026-07-06 06:00", "2026-07-06 16:00")
        for timestamp in (
            pd.Timestamp("2026-07-06 08:00", tz="UTC"),
            pd.Timestamp("2026-07-06 13:00", tz="UTC"),
        ):
            frame.loc[timestamp,
                      ["open", "high", "low", "close", "ema_20", "rsi_14"]] = [
                100.8, 102.2, 100.7, 102.0, 100.5, 60.0
            ]

        signals = generate_signals(frame)
        london_time = pd.Timestamp("2026-07-06 08:00", tz="UTC")
        ny_time = pd.Timestamp("2026-07-06 13:00", tz="UTC")

        self.assertEqual(signals.at[london_time, "signal"], "BUY")
        self.assertEqual(
            signals.at[london_time, "force_exit_time"],
            pd.Timestamp("2026-07-06 10:30", tz="UTC"),
        )
        self.assertEqual(signals.at[ny_time, "signal"], "BUY")
        self.assertEqual(
            signals.at[ny_time, "force_exit_time"],
            pd.Timestamp("2026-07-06 15:00", tz="UTC"),
        )

    def test_incomplete_opening_range_does_not_signal(self):
        frame = self._market_frame("2026-01-05 08:00", "2026-01-05 11:30")
        # Remove one of the four M15 opening-range candles.
        frame = frame.drop(pd.Timestamp("2026-01-05 08:30", tz="UTC"))
        breakout_time = pd.Timestamp("2026-01-05 09:00", tz="UTC")
        frame.loc[breakout_time,
                  ["open", "high", "low", "close", "ema_20", "rsi_14"]] = [
            100.8, 102.2, 100.7, 102.0, 100.5, 60.0
        ]

        signals = generate_signals(frame)
        self.assertEqual(signals.at[breakout_time, "signal"], "HOLD")


class SessionExitBacktestTests(unittest.TestCase):
    def test_position_closes_at_session_deadline(self):
        index = pd.date_range(
            "2026-01-05 10:00", periods=4, freq="15min", tz="UTC"
        )
        frame = pd.DataFrame(index=index)
        frame["open"] = [2000.0, 2000.0, 2000.0, 2000.0]
        frame["high"] = [2001.0, 2001.0, 2001.0, 2001.0]
        frame["low"] = [1999.0, 1999.0, 1999.0, 1999.0]
        frame["close"] = [2000.0, 2000.2, 2000.1, 2000.3]
        frame["atr_14"] = 10.0
        frame["spread"] = 47
        frame["signal"] = "HOLD"
        frame.loc[index[0], "signal"] = "BUY"
        frame["session_name"] = "LONDON"
        frame["force_exit_time"] = pd.Series(
            pd.NaT, index=index, dtype="datetime64[ns, UTC]"
        )
        frame.at[index[0], "force_exit_time"] = pd.Timestamp(
            "2026-01-05 11:00", tz="UTC"
        )

        trades, equity, _ = run_backtest(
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

        self.assertEqual(len(trades), 1)
        self.assertEqual(trades.iloc[0]["exit_reason"], "SESSION_END")
        self.assertEqual(
            trades.iloc[0]["exit_time"],
            pd.Timestamp("2026-01-05 11:00", tz="UTC"),
        )
        self.assertEqual(trades.iloc[0]["session_name"], "LONDON")
        self.assertFalse(equity.empty)


if __name__ == "__main__":
    unittest.main()
