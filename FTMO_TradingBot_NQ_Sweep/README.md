# FTMO XAUUSD M15 Strategy Research Project

A Python research and backtesting project for XAUUSD using historical prices from a logged-in MetaTrader 5 terminal. The project compares **five strategies** on the same chronological out-of-sample data and the same account, risk, spread, commission, slippage and broker-volume assumptions.

**Research only:** `compare_strategies.py` reads historical data and account/symbol information. It does not submit, modify or close MT5 orders.

## Strategy library

1. **EMA M15 pullback** — retained as a benchmark. Buys/sells EMA20 reclaim/crossovers in the EMA50/EMA200 trend with RSI confirmation.
2. **Opening-range breakout** — builds London and New York opening ranges, then looks for confirmed closes beyond the range. Requires all four M15 opening-range candles and takes at most one valid breakout per session per local date.
3. **VWAP mean reversion** — fades a statistically stretched move after a reversal candle and uses the signal-time daily VWAP as its target. MT5 tick volume is used as a proxy for volume; this is not exchange-consolidated VWAP.
4. **Momentum expansion** — looks for a close beyond a prior 20-bar range with ATR expansion, elevated tick volume, a strong candle body, RSI and EMA trend confirmation.
5. **Liquidity-sweep reversal** — looks for price to probe beyond a prior 20-bar swing extreme and close back inside with a rejection wick and RSI confirmation. This is an OHLC proxy; it cannot identify actual resting liquidity or prove institutional stop-hunting.

The four new/continued candidate concepts are opening-range breakout, VWAP mean reversion, momentum expansion and liquidity-sweep reversal. The EMA strategy remains in the report as a benchmark.

## Project layout

```text
FTMO_TradingBot/
├── main.py
├── config.py
├── compare_strategies.py
├── test_backtest.py
├── requirements.txt
├── data/
│   ├── market_data.py
│   └── inspect_symbol.py
├── strategy/
│   ├── indicators.py
│   ├── session_utils.py
│   └── strategies/
│       ├── ema_m15.py
│       ├── opening_range_breakout.py
│       ├── vwap_mean_reversion.py
│       ├── momentum_expansion.py
│       └── liquidity_sweep_reversal.py
├── backtesting/
│   └── backtest.py
├── risk/
│   └── risk_manager.py
├── execution/
│   └── mt5_connector.py
├── tests/
│   ├── test_opening_range_breakout.py
│   └── test_strategy_suite.py
└── logs/
```

## Requirements

- Windows (the official `MetaTrader5` Python package connects to a local Windows terminal).
- Python 3.10 or newer.
- MetaTrader 5 desktop terminal installed and logged into the FTMO demo account.
- Historical XAUUSD M15 data available in the terminal.
- `tzdata` is included to provide IANA time zones on Windows.

## Setup and run

1. Extract the ZIP and open the extracted `FTMO_TradingBot` folder in VS Code.
2. Open the integrated terminal at the project root.
3. Install dependencies:

   ```powershell
   py -m pip install -r requirements.txt
   ```

4. Open MT5, log into the FTMO demo account and leave the terminal running.
5. Optionally inspect current symbol specifications:

   ```powershell
   py -m data.inspect_symbol
   ```

6. Run all strategy comparisons against the same holdout:

   ```powershell
   py compare_strategies.py
   ```

   Or use:

   ```powershell
   py main.py
   ```

7. Run offline unit tests (no MT5 connection required):

   ```powershell
   py -m unittest discover -s tests -v
   ```

## Shared comparison methodology

- MT5 candles are requested with `start_pos=1` so the currently forming candle is excluded.
- Indicators and all strategy signals are computed chronologically on the same historical series. The first candle of the holdout is given one preceding candle as signal/entry context; the context candle itself is not included in the scored period.
- One shared cash-based backtester handles all strategies. Entry occurs at the next M15 candle open after a completed signal candle.
- The backtester assumes bid-based OHLC. Long entries use ask and short entries use bid; exits use the opposite side.
- Historical spread is interpreted in MT5 points and multiplied by the broker's `point` value.
- Position sizes are rounded down to the broker's volume step. Signals are skipped when minimum allowed volume would exceed the risk budget.
- Configured adverse slippage and round-trip commission are included. Check commission assumptions against actual demo deal history.
- Default stop is 1.5 ATR and default target is 2R. Strategies may supply a signal-time target; VWAP mean reversion uses its signal-time VWAP as the target, and the backtester validates that the target remains favourable after next-bar entry.
- Stop is assumed to be hit first when both stop and target are touched inside a single M15 candle. This is conservative but cannot reproduce the true intrabar sequence.
- A daily loss lock, trade-count cap and global UTC flat time apply to every strategy. Opening-range trades also have their own timezone-aware session deadline.
- No positions are intended to cross UTC calendar days.

The default strategy sessions are London 08:00–09:00 opening range followed by trading until 11:30 London time, and New York 08:00–09:00 opening range followed by trading until 11:00 New York time. Other three strategy concepts use configurable London/New York local-time windows. IANA time zones adjust automatically for daylight saving.

## Configuration

Change strategy thresholds and risk assumptions in `config.py`. Important starting assumptions include:

- Simulated starting equity: $10,000.
- Risk per trade: 0.5%.
- Daily loss lock: 2% of that UTC day's starting balance.
- Maximum trades per day: 5.
- Stop: 1.5 ATR.
- Default target: 2R.
- Commission: 0.000007 notional fraction per side (verify against the broker).
- Slippage: one tick per side.

These are research assumptions, not representations of FTMO's current challenge limits or a promise of achievable risk. The 13% in 14 days objective is reported only; the code does not increase risk to chase it.

## Reports

The comparison writes these main reports into `logs/`:

- `strategy_comparison.csv` and `strategy_comparison.json` — combined results for all five strategies.
- `{strategy}_trades_oos.csv` — trade ledger with entry/exit, size, reason, costs, P&L and R-multiple.
- `{strategy}_equity_oos.csv` — balance, unrealised P&L, equity and drawdown series.
- `{strategy}_rolling_14d.csv` — rolling 14-calendar-day returns.
- `{strategy}_session_breakdown.csv` — per-session performance where session labels are available.

Rolling 14-calendar-day windows overlap and are not independent observations. The best rolling window is not a reliable forecast of future performance.

## Important limitations

This is a candle-level research simulator, not tick-by-tick replay or a live trading bot. It does not model financing/swaps, latency, partial fills, broker rejections, market impact, every form of slippage, variable spread between candles, or every FTMO-specific risk calculation. It assumes the account currency matches the instrument's profit currency. Tick volume on XAUUSD CFD data is an activity proxy, not true exchange volume. A liquidity-sweep signal is inferred from OHLC candles, not order-book data.

A positive historical result does not prove a repeatable edge. Do not select a strategy from one holdout and immediately use it in a paid evaluation. Inspect trade counts, drawdowns, per-session results, cost sensitivity and multiple genuinely unseen periods, then forward-test on demo.

---

## NAS100 / Nasdaq New York liquidity-sweep experiment

The project also includes a separate NAS100 M15 strategy:

- Anchors the cash-session open to 09:30 `America/New_York`.
- Waits 60 minutes after the open.
- Looks for completed M15 sweep-and-reclaim candles during the next 3 hours (10:30–13:30 New York time).
- Uses the prior 20 completed candles to define swing highs/lows; the current candle is excluded from those levels.
- Enters at the next M15 candle open after the signal candle closes.
- Places the stop beyond the sweep candle's wick, with a 0.10 ATR buffer.
- Sets the target at 3R from the simulated entry and structural stop.
- Forces any open position flat at 16:00 New York time. No overnight positions.

The session uses the IANA `America/New_York` timezone, so the strategy follows US daylight-saving changes automatically. The 10:30–13:30 window is New York local time; its UK clock-time equivalent can differ during the short periods when US and UK daylight-saving transitions are out of sync.

### Run the NAS100 test

1. Open MT5 and log into the FTMO demo account.
2. In VS Code, run:

   ```powershell
   py backtest_nasdaq_sweep.py
   ```

3. The script searches Market Watch symbols for names containing `NAS100`, `US100`, `USTEC`, `NASDAQ`, or `USNAS`. If exactly one candidate exists, it selects it. If multiple candidates exist, edit `NASDAQ_SYMBOL` in `nasdaq_config.py` to the exact broker symbol (for example, `US100.cash`).
4. The script prints the broker's actual contract size, tick size/value, point, volume limits and chart mode. It refuses Last-based charts because the shared simulator assumes bid-based OHLC.

Outputs:

- `logs/nasdaq_ny_sweep_trades_oos.csv`
- `logs/nasdaq_ny_sweep_equity_oos.csv`
- `logs/nasdaq_ny_sweep_rolling_14d.csv`
- `logs/nasdaq_ny_sweep_summary.json`

### NAS100 research assumptions

`nasdaq_config.py` controls the symbol, history length, session, sweep lookback, wick filters, stop buffer, 3R target, risk fraction and transaction-cost assumptions. The default index-CFD commission assumption is zero; verify the actual FTMO commission schedule for the selected symbol. Spread is read from MT5 historical candles and one tick of adverse slippage is assumed on each side. These assumptions must be checked against actual demo deal history.

The strategy identifies candle-based sweeps of prior swing levels. It does not see the exchange order book and cannot prove that resting institutional liquidity was taken. The 3R target is a planned gross price-risk multiple; realised net R will be lower after spread, slippage and any commission. Candle-level execution is approximate. This is research only and sends no MT5 orders.
