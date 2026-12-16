# Multi-strategy trading

CryptoScanTrader keeps `advanced` as the default strategy. The bot settings
also expose the existing built-in strategies and four indicator strategies:

- `indicator_rsi`: buy when RSI re-enters above 30; sell when it re-enters
  below 70.
- `indicator_macd`: buy/sell on a MACD line crossover of its signal line.
- `indicator_bollinger`: buy/sell when price re-enters the Bollinger Bands
  after closing outside the lower/upper band.
- `indicator_combo`: requires at least two of RSI, MACD and Bollinger signals
  to agree.

All strategies produce the shared signal contract. They do not submit orders.
The existing risk assessment, position sizing, exchange safety and order
execution layers remain downstream and authoritative.

Indicator periods can be set with the existing bot settings fields. Optional
advanced overrides can be persisted in `BotConfig.indicator_config` and are
passed to the common indicator calculation pipeline.

## Important limitations

These are initial rule-based implementations, not claims of profitability.
They must be backtested with fees and slippage, then exercised in simulation
and Binance Spot Testnet before any live use. The bot's existing live-trading
safety restrictions remain unchanged. The quick-backtest panel is not evidence
of strategy performance; use the validated backtesting workflow.
