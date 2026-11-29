"""Print broker-provided symbol specifications; does not place orders."""

import MetaTrader5 as mt5


FIELDS = [
    "name",
    "description",
    "currency_base",
    "currency_profit",
    "currency_margin",
    "trade_contract_size",
    "trade_tick_size",
    "trade_tick_value",
    "trade_tick_value_profit",
    "trade_tick_value_loss",
    "point",
    "digits",
    "spread",
    "volume_min",
    "volume_max",
    "volume_step",
    "trade_stops_level",
    "trade_freeze_level",
    "trade_mode",
    "chart_mode",
    "swap_long",
    "swap_short",
    "swap_mode",
    "swap_rollover3days",
]


def main() -> None:
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialization failed: {mt5.last_error()}")
    try:
        symbol = "XAUUSD"
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"Could not select {symbol}: {mt5.last_error()}")
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"Could not retrieve {symbol} specifications")

        print(f"\n{symbol} BROKER SPECIFICATIONS")
        print("=" * 36)
        for field in FIELDS:
            print(f"{field}: {getattr(info, field, 'Unavailable')}")
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
