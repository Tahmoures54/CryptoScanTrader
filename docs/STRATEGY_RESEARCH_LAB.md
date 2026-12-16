# Strategy Research Lab

## What it does

The Strategy Research Lab fetches completed public OHLCV candles from Binance through CCXT. Public market data does not require exchange API credentials. It runs each selected strategy against the same candle set and exports a JSON report.

Open it from **Smart Trading Center → Historical Backtest → Strategy Research Lab**.

## Execution assumptions

- Spot-long only. The research engine does not simulate margin, leverage, short sales, funding, borrow costs, or liquidation.
- A signal is evaluated after a candle is complete. An entry is filled at the next candle open, not at the signal candle close.
- Configured commission and slippage are charged on both entry and exit. Slippage is adverse to the simulated position.
- Stop loss and take profit are checked against candle high/low. If both are touched in one candle, stop loss is assumed first to avoid optimistic ordering.
- One open position per symbol is supported in this initial engine.
- An unfinished latest candle is excluded.
- Regime labels are a transparent EMA-50 / EMA-200 trend heuristic: Bullish, Bearish, or Sideways. They are descriptive buckets, not a predictive regime model.

## Built-in comparisons

The selector supports the existing Advanced, Composite, Momentum, Mean Reversion, Trend Pullback and Breakout strategies, as well as RSI re-entry, MACD crossover, Bollinger re-entry and two-of-three indicator confluence.

Every selected strategy is evaluated over the same symbol, timeframe, date range, initial capital and cost assumptions. Reports include net return, trade count, win rate, profit factor, maximum drawdown, Sharpe ratio, fees and a per-regime breakdown.

## Custom strategy rules

The UI provides entry and exit rule groups. Each group supports AND or OR and up to three editable conditions in the first version. Conditions can compare an indicator with a numeric threshold, compare two indicators, or detect a crossover.

Example entry:
- RSI < 30
- MACD above MACD Signal
- EMA-20 above EMA-50

With AND, all conditions must be true. With OR, any condition is sufficient. The exit group is evaluated similarly. The rule engine uses an allowlist of indicator names and operators; it does not execute Python or user-supplied code.

The underlying JSON rule schema is validated by \`validate_custom_strategy\` and can be extended independently of the UI.

## Important limits before live use

This is a research simulator, not proof of profitability. It does not yet model order-book depth, spread by symbol, partial fills, market impact, exchange outages, dynamic maker/taker tiers, or intrabar price paths. The current regime classifier is intentionally simple. The UI comparison is not yet a walk-forward or out-of-sample validation harness.

Before any real-money deployment:
1. Test multiple market cycles and several liquid symbols.
2. Reserve a chronological out-of-sample period that is not used to tune rules.
3. Run walk-forward and parameter-sensitivity tests.
4. Compare against buy-and-hold and a no-trade baseline.
5. Verify behavior on Binance Spot Testnet with small simulated orders and protective-order recovery.
6. Keep live execution disabled until independent review confirms risk limits, order state recovery and exchange filters.

No order placement or live-trading safety restriction is changed by this module.

## Report reproducibility

Each JSON report records the symbol, timeframe, tested period, configured fee and slippage assumptions, per-strategy trade ledger, and market-regime aggregates. Preserve the report alongside the exact rule definition and software revision when comparing later experiments.
