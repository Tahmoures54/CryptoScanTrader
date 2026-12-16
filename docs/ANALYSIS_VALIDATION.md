# Analysis and Strategy Research Validation

The Binance Spot research backtester is research-only. It does not submit orders.

## Input integrity

Every candle frame is validated before indicators or simulation:
- timestamps must parse, be unique, and be strictly chronological;
- OHLC prices must be finite and positive;
- volume must be finite and non-negative;
- each candle's high/low must contain its open and close.

The loader rejects malformed or duplicated data instead of silently sorting, dropping, or deduplicating it. The unfinished current candle is excluded.

## Execution assumptions

Signals are evaluated on completed candles and acted on at the next candle open. Fees and adverse slippage are charged on entry and exit. If stop and target are both touched within one candle, stop-loss is assumed first. These assumptions are conservative but cannot reproduce intrabar order sequencing.

## Walk-forward validation

`walk_forward_validate` evaluates sequential, non-overlapping holdout windows. Each window receives only the preceding warm-up candles for indicator initialization; simulated trades begin at the holdout boundary. The strategy rules are fixed across folds; this is evaluation, not parameter optimization.

Report fold returns, trade counts, drawdown and profit factor. A fold with no trades is still reported and must not be interpreted as evidence of success.

## Execution-cost sensitivity

`cost_sensitivity_analysis` reruns an identical strategy under higher commission and slippage assumptions. Scenarios that exceed configured safety bounds are rejected rather than silently capped.

## Ranking safeguards

The comparison leaderboard includes only strategies with at least 10 completed trades. All strategies remain in the detailed results; excluded strategies are listed with their sample sizes. Ten trades is only a minimum display guard, not a statistically sufficient sample or proof of edge.

## Limitations

- Historical results do not guarantee future performance.
- Walk-forward folds are not independent if market regimes overlap across time.
- The current engine is spot-long and single-position per symbol.
- OHLC bars cannot determine exact intrabar ordering; stop-first handling is conservative.
- Multi-timeframe alignment, point-in-time order-book liquidity, and a separately held final untouched test set remain future validation work.
- No live execution is enabled by this research module.
