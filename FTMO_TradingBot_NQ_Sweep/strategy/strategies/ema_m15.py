"""M15 EMA pullback strategy. Signals are evaluated on completed candles."""

from __future__ import annotations

import pandas as pd


def generate_signals(df: pd.DataFrame) -> pd.DataFrame:
    required = ["close", "ema_20", "ema_50", "ema_200", "rsi_14"]
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError(f"Missing indicator columns: {missing}")

    result = df.copy()
    previous_close = result["close"].shift(1)
    previous_ema_20 = result["ema_20"].shift(1)

    bullish_trend = result["ema_50"] > result["ema_200"]
    bearish_trend = result["ema_50"] < result["ema_200"]

    bullish_cross = (
        (previous_close <= previous_ema_20)
        & (result["close"] > result["ema_20"])
    )
    bearish_cross = (
        (previous_close >= previous_ema_20)
        & (result["close"] < result["ema_20"])
    )

    bullish_momentum = result["rsi_14"].between(50, 70, inclusive="neither")
    bearish_momentum = result["rsi_14"].between(30, 50, inclusive="neither")

    result["signal"] = "HOLD"
    result.loc[bullish_trend & bullish_cross & bullish_momentum, "signal"] = "BUY"
    result.loc[bearish_trend & bearish_cross & bearish_momentum, "signal"] = "SELL"
    return result
