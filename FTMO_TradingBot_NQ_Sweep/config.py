"""Central configuration for the XAUUSD M15 research system."""

# Instrument and data
SYMBOL = "XAUUSD"
TIMEFRAME = "M15"
BAR_MINUTES = 15
HISTORICAL_CANDLES = 20_000
MINIMUM_HISTORY = 5_000

# Simulated account
INITIAL_BALANCE = 10_000.0
ACCOUNT_CURRENCY = "USD"

# Strategy parameters
ATR_MULTIPLIER = 1.5
REWARD_RISK = 2.0

# Risk controls (research assumptions; not representations of FTMO rules)
RISK_PER_TRADE = 0.005
MAX_DAILY_LOSS_PCT = 0.02
MAX_TRADES_PER_DAY = 5

# Trading session, expressed in UTC
LAST_ENTRY_UTC = "18:00"
FLAT_TIME_UTC = "20:45"

# Costs
# Decimal rate per side: 0.000007 = 0.0007% of notional per side.
# Verify this against the commission shown in MT5 deal history.
COMMISSION_RATE_PER_SIDE = 0.000007
SLIPPAGE_TICKS = 1.0

# Chronological holdout split. Indicators use only past data.
TRAIN_FRACTION = 0.70

# Performance objective, used for reporting only; it does not change risk.
TARGET_14D_RETURN_PCT = 13.0

# Opening-range breakout strategy settings. Times are local to each IANA
# timezone so the session automatically follows daylight-saving changes.
ORB_SESSIONS = (
    {
        "name": "LONDON",
        "timezone": "Europe/London",
        "range_start": "08:00",
        "range_end": "09:00",
        "trade_end": "11:30",
    },
    {
        "name": "NEW_YORK",
        "timezone": "America/New_York",
        "range_start": "08:00",
        "range_end": "09:00",
        "trade_end": "11:00",
    },
)
ORB_BREAKOUT_BUFFER_ATR = 0.10
ORB_MINIMUM_RANGE_ATR = 0.35
ORB_MAXIMUM_RANGE_ATR = 3.0
ORB_LONG_RSI_THRESHOLD = 55.0
ORB_SHORT_RSI_THRESHOLD = 45.0
ORB_REQUIRE_EMA20_CONFIRMATION = True

# VWAP mean-reversion strategy. Tick volume is a proxy, not exchange volume.
VWAP_ENTRY_ZSCORE = 1.50
VWAP_RSI_LONG_MAX = 42.0
VWAP_RSI_SHORT_MIN = 58.0
VWAP_MIN_TARGET_ATR = 0.75
VWAP_MAX_TARGET_ATR = 3.00
VWAP_STD_LOOKBACK = 48

# Momentum expansion strategy.
MOMENTUM_LOOKBACK = 20
MOMENTUM_ATR_BASELINE_LOOKBACK = 48
MOMENTUM_ATR_EXPANSION_RATIO = 1.03
MOMENTUM_MIN_BODY_FRACTION = 0.55
MOMENTUM_MIN_RELATIVE_TICK_VOLUME = 1.00
MOMENTUM_RSI_LONG_MIN = 55.0
MOMENTUM_RSI_SHORT_MAX = 45.0

# Liquidity-sweep / rejection strategy. This is an OHLC proxy for a sweep of
# recent swing levels; candles cannot reveal actual order-book liquidity.
SWEEP_LOOKBACK = 20
SWEEP_BUFFER_ATR = 0.05
SWEEP_MIN_WICK_FRACTION = 0.30
SWEEP_WICK_TO_BODY = 1.20
SWEEP_RSI_LONG_MAX = 48.0
SWEEP_RSI_SHORT_MIN = 52.0

# Local-time windows shared by VWAP, momentum and sweep strategies.
INTRADAY_WINDOWS = (
    {
        "name": "LONDON",
        "timezone": "Europe/London",
        "start": "08:30",
        "end": "12:30",
    },
    {
        "name": "NEW_YORK",
        "timezone": "America/New_York",
        "start": "08:30",
        "end": "11:30",
    },
)
