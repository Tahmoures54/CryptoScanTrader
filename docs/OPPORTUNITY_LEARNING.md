# Opportunity-First Machine Learning

## Purpose

CryptoScanTrader records market opportunities, not only executed positions. The learning dataset includes:

- Directional scanner signals, including signals that are never converted into paper positions.
- Paper positions and their net realized outcomes from SignalTracker.
- Explicitly imported, vetted backtest samples.

Live exchange trade history is not imported into this dataset. The opportunity table has a SQLite CHECK constraint that permits only `signal`, `paper`, and `backtest` sources.

## Opportunity lifecycle

1. At signal time, the scanner stores the feature snapshot and entry reference price.
2. On subsequent scanner refreshes, the journal updates favorable/adverse excursion (MFE/MAE).
3. An unexecuted signal is evaluated against conservative simulated stop-loss/take-profit levels and a 24-hour horizon.
4. If SignalTracker opens a paper position, the signal is linked to that paper trade. The model waits for the paper trade's actual exit and uses its net PnL instead of the simulated outcome.
5. The journal stores why the paper engine did not open a position when a rejection reason is available (for example: disabled, halted, low volume, blocked risk, low quality, cooldown, or pending confirmation).

For ambiguous observations where both stop and target appear to have been crossed, stop-loss is assumed first. Unexecuted signal outcomes subtract a conservative 0.30% round-trip estimate for fees and slippage. These are simulation assumptions, not exchange fills.

## Model

The current lightweight NumPy logistic-regression model:

- Uses only features captured at the original signal time.
- Requires at least 40 labeled win/loss samples and adequate class balance.
- Trains on the earlier 80% of samples and evaluates on the chronologically later 20%.
- Reports holdout accuracy, precision, and majority-class baseline.
- Saves a versioned model in the user's application data folder.
- Produces shadow probabilities only. It does not alter scanner signals, filters, sizing, paper entries, or live execution.

A model that does not beat the majority baseline must not be treated as an improvement. Even a better holdout score is not evidence of profitability; walk-forward and paper-forward validation remain necessary.

## Data isolation

The opportunity model reads only its own SQLite opportunity ledger. It never reads TradingBot's exchange trade journal. The legacy heuristic learner now uses a fresh paper-only database/rules namespace. The old ambiguous `trades.db`, `rules.json`, and `win_patterns.json` files are left untouched and are not loaded, because their historical source may mix paper and live fills.

## Storage

- Opportunity ledger: application data folder, `learning/opportunities.sqlite3`
- Model: application data folder, `learning/opportunity_model.json`
- Paper heuristic learner: `learner_data/paper_trades.db`, `paper_rules.json`, and `paper_win_patterns.json`

## Current limitations

- The scanner currently observes point-in-time prices on refresh. Only explicitly scoped Observation High/Low values are used for intraperiod exits; generic daily High/Low values are ignored to avoid using pre-signal price history. Tick-by-tick or full candle replay is not implied.
- The initial default simulated risk levels are 3% stop-loss and 7% take-profit unless row-specific values are supplied.
- A missed signal's reason is only as precise as the paper engine's recorded decision. Pending confirmation and other deferred states may remain unresolved until linked or expired.
- Backtest samples must be imported with point-in-time features. Never pass future-derived features into the sample.
- The model is intentionally not connected to live order execution.


## Verified real exchange fills

Closed real trades may be imported through `OpportunityLearning.sync_real_trades()`.
The importer accepts only records that explicitly identify the exchange and a stable
unique ID for one completed round-trip position (not each individual partial fill), are marked `exchange_verified=True`, are closed, and provide
`pnl_is_net=True` with a finite `net_return_pct`, entry/exit prices and timestamps.
Open orders, partial/unconfirmed fills, gross PnL, and unverified/manual records are
rejected. Duplicate exchange fills are ignored using the exchange + trade ID key.

Real fills are stored in a separate ledger from scanner and Paper opportunities.
If a real fill is explicitly linked to an existing opportunity, its verified
exchange outcome replaces that opportunity's hypothetical label for training;
the two are never counted as separate samples. The model combines eligible
sources with inverse-square-root source balancing and reports holdout metrics by
source, so a large Paper or backtest history cannot dominate the model unchecked.

This is an ingestion capability only. The current trading bot's live execution
remains disabled; no live orders are enabled by importing real trade records.
The caller must obtain and verify fills from the exchange before invoking the API.


**Verification boundary:** `exchange_verified=True` is an explicit assertion by
the trusted importer, not cryptographic proof performed by this module. Only
trusted code that has reconciled the complete round-trip against the exchange's
order and trade history should call the importer. For a position closed through
multiple partial fills, aggregate the fills and fees into one completed-trade
record before import.
