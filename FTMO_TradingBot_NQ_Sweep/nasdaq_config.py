"""Configuration for the NAS100 / Nasdaq New York liquidity-sweep test."""

# Leave blank for automatic discovery. If more than one matching broker symbol
# exists, set this to the exact MT5 Market Watch symbol (e.g. US100.cash).
NASDAQ_SYMBOL = ""
TIMEFRAME = "M1"
HISTORICAL_CANDLES = 20_000
MINIMUM_HISTORY = 5_000
TRAIN_FRACTION = 0.70

INITIAL_BALANCE = 10_000.0
RISK_PER_TRADE = 0.005
MAX_DAILY_LOSS_PCT = 0.02
MAX_TRADES_PER_DAY = 2

# NYSE/Nasdaq cash-session open is 09:30 America/New_York. Wait 60 minutes,
# then allow signal candles to complete between 10:30 and 13:30 New York time.
SESSION_TIMEZONE = "America/New_York"
CASH_OPEN = "09:30"
WAIT_AFTER_OPEN_MINUTES = 60
ENTRY_WINDOW_HOURS = 3
FORCE_FLAT_TIME = "16:00"  # New York local time; no overnight positions.

SWING_LOOKBACK = 20
SWEEP_BUFFER_ATR = 0.05
STOP_BUFFER_ATR = 0.10
MIN_WICK_FRACTION = 0.35
WICK_TO_BODY = 1.20
MAX_STOP_ATR = 2.50
MAX_SIGNALS_PER_DAY = 2
REWARD_RISK = 2.0

# Index CFDs are often commission-free, but verify the exact FTMO account
# schedule. Spread is taken from MT5 historical candles; one tick adverse
# slippage per side is a conservative research assumption, not a fill promise.
COMMISSION_RATE_PER_SIDE = 0.0
SLIPPAGE_TICKS = 1.0
BAR_MINUTES = 1
LAST_ENTRY_UTC = "23:00"
FLAT_TIME_UTC = "23:45"
