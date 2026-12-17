# Opportunity-First Machine Learning

## Purpose and source separation

The learning subsystem records market opportunities and outcomes with explicit provenance. The current documented source categories are:

- Scanner signals, including opportunities that were never converted into positions.
- Paper positions and their simulator outcomes.
- Explicitly imported, vetted backtest samples.
- Completed exchange trades only when the importer receives a reconciled, explicitly verified round-trip record.

These sources are not equivalent observations. A signal that was never traded is a hypothetical label, a paper position is a simulated execution, a backtest is a historical model output, and an exchange fill is an execution record. Keep source identity and outcome semantics visible in analysis.

The opportunity table's source constraint permits only `signal`, `paper`, and `backtest`. Verified real exchange fills are maintained separately and can replace a linked hypothetical opportunity label; they are not silently inserted as another signal or paper sample. Live exchange trade history is not automatically scraped from an account by the model.

## Opportunity lifecycle

1. At signal time, the scanner stores a feature snapshot and entry reference price.
2. Subsequent refreshes update favorable/adverse excursion (MFE/MAE).
3. An unexecuted signal may be evaluated against conservative simulated stop-loss/take-profit levels and a finite horizon.
4. If SignalTracker opens a paper position, the signal is linked to that paper trade. The model waits for the paper trade's exit and uses the paper outcome instead of counting a second simulated label.
5. The journal stores a rejection reason when the paper engine provides one.
6. Verified exchange outcomes may be imported through the explicit importer described below.

For ambiguous observations where both stop and target appear to have been crossed, stop-loss is assumed first. Unexecuted-signal outcomes subtract a conservative round-trip cost estimate; this remains a simulation assumption, not an exchange commission.

## Model behavior

The current lightweight NumPy logistic-regression model:

- Uses features captured at the original signal time.
- Requires a minimum labeled sample count and adequate class balance.
- Trains chronologically and evaluates on later observations.
- Reports holdout metrics against a majority-class baseline.
- Saves a versioned model in the user's application-data folder.
- Produces shadow probabilities only. It does not alter scanner signals, filters, sizing, paper entries, or exchange execution.

A score that does not beat the baseline must not be treated as an improvement. Even a better holdout score is not evidence of profitability; walk-forward and paper-forward validation remain necessary.

## Data isolation and legacy files

The opportunity model reads its own SQLite opportunity ledger. The legacy heuristic learner uses a separate paper-only database/rules namespace. Ambiguous legacy files whose historical source may mix paper and live fills are not loaded by that paper-only learner.

## Storage

- Opportunity ledger: application data folder, `learning/opportunities.sqlite3`
- Model: application data folder, `learning/opportunity_model.json`
- Paper heuristic learner: `learner_data/paper_trades.db`, `paper_rules.json`, and `paper_win_patterns.json`

## Verified real exchange fills

Closed real trades may be imported through `OpportunityLearning.sync_real_trades()`. The importer accepts only records that explicitly identify the exchange and a stable unique ID for one completed round-trip position, are marked `exchange_verified=True`, are closed, and provide `pnl_is_net=True` with a finite `net_return_pct`, entry/exit prices, and timestamps.

Open orders, partial/unconfirmed fills, gross PnL, and unverified/manual records are rejected. Duplicate exchange fills are ignored using the exchange + trade ID key.

Real fills remain distinct from scanner and Paper opportunities. If a real fill is explicitly linked to an existing opportunity, its verified exchange outcome replaces that opportunity's hypothetical label; the two are not counted as separate samples. The model applies source balancing and reports holdout metrics by source.

**Important trust boundary:** `exchange_verified=True` is an explicit assertion by trusted caller code, not cryptographic proof performed by this module. Only trusted code that has reconciled the complete round-trip against exchange order and trade history should call the importer. Aggregate multiple partial fills and their fees into one completed-trade record before import.

## Current limitations

- Scanner observations are point-in-time refreshes, not tick-by-tick market replay.
- The initial default simulated risk levels are assumptions unless row-specific values are supplied.
- A missed signal's reason is only as precise as the paper engine's recorded decision.
- Backtest samples must contain point-in-time features; future-derived features would leak information.
- The model is not connected to live order execution.
- Real-money execution remains blocked in the current trading bot.

For model implementation details and source checks, consult `learning/opportunity_learning.py` and the associated tests. Do not interpret a model score as a trade recommendation or a verified probability of profit.
