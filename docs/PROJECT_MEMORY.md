# Project notes

This file replaces the broken root-level memory index. It is a maintenance map, not a source of runtime secrets or user data.

## Application shape

- Python desktop application; `main.py` starts the Tkinter GUI.
- `core/`: configuration, encryption, user management, status, and shared utilities.
- `analysis/`: indicators, strategy signals, market context, and risk-related analysis.
- `trading/`: exchange adapters, simulator, user stream transport, bot configuration, and order lifecycle.
- `backtesting/`: historical simulation and strategy research.
- `learning/`: heuristic learning and opportunity-based model.
- `gui/`: main window, tabs, dialogs, and research UI.
- `api/`: external market/data provider adapters.
- `scripts/`: operator-only preflight and read-only Testnet smoke checks.
- `tests/`: unit, integration, safety, and simulator regression coverage.

## Key safety invariants

1. Real-money execution remains blocked.
2. Binance Spot Testnet operations must use the dedicated Testnet host and dedicated credentials.
3. Ambiguous submissions or incomplete reconciliation must fail closed; never blindly resubmit.
4. Local balances do not prove ownership of a bot-managed position.
5. Actual PnL and commissions must be derived from confirmed execution records; do not silently estimate missing fees.
6. Paper, backtest, scanner-opportunity, and exchange-verified records must retain explicit source provenance.
7. ML outputs are advisory research signals only and must not bypass risk controls or place orders.
8. Tests using mocks must be described as mocked tests, not external exchange verification.

## Main references

- [User guide](USER_GUIDE.md)
- [Exchange operations](EXCHANGE_OPERATIONS.md)
- [Security](SECURITY.md)
- [Release readiness](RELEASE_READINESS.md)
- [Opportunity learning](OPPORTUNITY_LEARNING.md)
- [Analysis validation](ANALYSIS_VALIDATION.md)

## Maintenance

Update this file when package boundaries or safety invariants change. Never store API credentials, private account information, access tokens, or real user trade data in this file.
