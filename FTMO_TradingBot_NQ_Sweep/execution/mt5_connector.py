"""Read-only MT5 connection helper. No order_send method is provided."""

from __future__ import annotations

import MetaTrader5 as mt5


class MT5Connector:
    def __init__(self) -> None:
        self.connected = False

    def connect(self) -> dict:
        if not mt5.initialize():
            raise ConnectionError(f"MT5 initialization failed: {mt5.last_error()}")
        self.connected = True
        return self.account_info()

    def _require_connection(self) -> None:
        if not self.connected:
            raise ConnectionError("MT5 is not connected. Call connect() first.")

    def account_info(self) -> dict:
        self._require_connection()
        account = mt5.account_info()
        if account is None:
            raise RuntimeError(f"Could not retrieve account: {mt5.last_error()}")
        return {
            "login": account.login,
            "balance": account.balance,
            "equity": account.equity,
            "currency": account.currency,
            "leverage": account.leverage,
            "trade_allowed": account.trade_allowed,
        }

    def symbol_info(self, symbol: str):
        self._require_connection()
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"Could not select {symbol}: {mt5.last_error()}")
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"Could not retrieve {symbol}: {mt5.last_error()}")
        return info

    def get_tick(self, symbol: str):
        self._require_connection()
        self.symbol_info(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"Could not retrieve tick: {mt5.last_error()}")
        return tick

    def get_positions(self):
        self._require_connection()
        positions = mt5.positions_get()
        if positions is None:
            raise RuntimeError(f"Could not retrieve positions: {mt5.last_error()}")
        return positions

    def disconnect(self) -> None:
        if self.connected:
            mt5.shutdown()
            self.connected = False

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.disconnect()
