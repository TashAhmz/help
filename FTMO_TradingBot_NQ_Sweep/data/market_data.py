"""Read-only market data access through the MetaTrader 5 terminal."""

from __future__ import annotations

import MetaTrader5 as mt5
import pandas as pd


class MarketData:
    TIMEFRAMES = {
        "M1": mt5.TIMEFRAME_M1,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1,
    }

    def get_historical_data(
        self,
        symbol: str,
        timeframe: str = "M15",
        count: int = 1_000,
    ) -> pd.DataFrame:
        if timeframe not in self.TIMEFRAMES:
            raise ValueError(f"Unsupported timeframe: {timeframe}")
        if count <= 0:
            raise ValueError("count must be greater than zero")
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(
                f"Could not select {symbol}: {mt5.last_error()}"
            )

        # start_pos=1 excludes the currently forming candle.
        rates = mt5.copy_rates_from_pos(
            symbol, self.TIMEFRAMES[timeframe], 1, count
        )
        if rates is None or len(rates) == 0:
            raise RuntimeError(
                f"No historical data returned for {symbol}: {mt5.last_error()}"
            )

        frame = pd.DataFrame(rates)
        required = {
            "time", "open", "high", "low", "close", "tick_volume", "spread"
        }
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError(f"MT5 data is missing columns: {sorted(missing)}")

        frame["time"] = pd.to_datetime(frame["time"], unit="s", utc=True)
        frame = frame.rename(columns={"tick_volume": "volume"})
        if "real_volume" not in frame.columns:
            frame["real_volume"] = 0

        frame = (
            frame.sort_values("time")
            .drop_duplicates(subset="time")
            .set_index("time")
        )

        price_columns = ["open", "high", "low", "close"]
        if frame[price_columns].isna().any().any():
            raise ValueError("Historical OHLC data contains missing prices")
        if (frame["high"] < frame["low"]).any():
            raise ValueError("Historical data contains high < low")
        if (frame["spread"] < 0).any():
            raise ValueError("Historical data contains a negative spread")

        return frame

    def get_live_tick(self, symbol: str) -> dict:
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(
                f"Could not select {symbol}: {mt5.last_error()}"
            )
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(
                f"Could not retrieve tick for {symbol}: {mt5.last_error()}"
            )
        return {
            "symbol": symbol,
            "bid": float(tick.bid),
            "ask": float(tick.ask),
            "spread": float(tick.ask - tick.bid),
            "time": pd.to_datetime(tick.time_msc, unit="ms", utc=True),
        }
