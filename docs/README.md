# Documentation

> Last reviewed: 2026-12-17. Verify implementation and external integration status before treating any operational procedure as current.

This directory contains the maintained technical and operator documentation for CryptoScanTrader.

## Start here

| Document | Purpose |
| --- | --- |
| [Interactive HTML user guide](user-guide.html) | Step-by-step workflows for scanning, signals, research, paper trading, learning, and safe operation |\n| [Text user guide](USER_GUIDE.md) | Compact reference for installation, application modes, and operational limits |
| [Exchange operations](EXCHANGE_OPERATIONS.md) | Binance Spot Testnet preflight, WebSocket smoke test, safety boundaries |
| [Security](SECURITY.md) | Credentials, local data, encryption, and incident response |
| [Release readiness](RELEASE_READINESS.md) | Current limitations, release gates, and production-readiness decision |
| [Project notes](PROJECT_MEMORY.md) | Architecture map and maintenance conventions |

## Feature and research references

- [Strategy Research Lab](STRATEGY_RESEARCH_LAB.md)
- [Analysis validation](ANALYSIS_VALIDATION.md)
- [Opportunity learning](OPPORTUNITY_LEARNING.md)
- [Multi-timeframe analysis](MULTI_TIMEFRAME_ANALYSIS.md)
- [Multi-strategy guide](MULTI_STRATEGY_GUIDE.md)

## Historical material

The files under [archive/](archive/) are retained for traceability only. The former guide URL is kept as a redirect to [the current HTML guide](user-guide.html); other archived material is not authoritative and may contain superseded claims.

## Documentation policy

- Describe implemented behavior separately from planned or unverified behavior.
- Never describe paper fills, simulated signal outcomes, or backtest results as exchange executions.
- State when a test uses mocks and when an external Testnet check has not been run.
- Do not claim profitability, production readiness, security certification, or a license unless independently supported.
- Update the relevant page and this index when a user-visible workflow or safety boundary changes.
