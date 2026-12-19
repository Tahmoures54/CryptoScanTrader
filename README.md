# CryptoScanTrader

CryptoScanTrader is a Python desktop application for cryptocurrency market scanning, technical analysis, strategy research, paper trading, and controlled exchange-testnet integration.

> **Experimental software.** This project is not production-ready for real-money trading. Live execution is blocked in the current code. Cryptocurrency trading can result in substantial or total loss; no feature or historical result guarantees profit.

## Current status

- **Version:** 6.1.0 release candidate (not yet published).

- **Application:** Python desktop GUI (Tkinter), with Windows as the primary target.
- **Market scope:** Spot-oriented workflows.
- **Recommended mode:** Local paper-trading simulator.
- **Exchange integration:** Binance Spot Testnet adapters and read-only operator smoke checks exist. A complete live Binance Testnet order/OCO/restart cycle has not yet been independently verified.
- **Real-money execution:** Intentionally blocked. Do not attempt to bypass the safety guards.
- **Premium checkout:** Disabled in this release. Do not send USDT; payment activation will be restored only after independent verification.
- **Research:** Backtesting and machine-learning outputs are experimental research aids, not proof of an edge.
- **CI:** Python 3.10/3.11 regression matrix plus the full test suite. Passing CI does not validate external exchange behavior.
- **License:** MIT. See [LICENSE](LICENSE). The software is provided without warranty, and the trading disclaimers above still apply.

## Documentation

Start with the [documentation index](docs/README.md).

- [User guide](docs/USER_GUIDE.md)
- [Exchange Testnet operations](docs/EXCHANGE_OPERATIONS.md)
- [Security and credential handling](docs/SECURITY.md)
- [Production and release readiness](docs/RELEASE_READINESS.md)
- [Changelog](CHANGELOG.md)
- [Strategy Research Lab](docs/STRATEGY_RESEARCH_LAB.md)
- [Backtest validation assumptions](docs/ANALYSIS_VALIDATION.md)
- [Opportunity learning and data provenance](docs/OPPORTUNITY_LEARNING.md)
- [Multi-timeframe analysis](docs/MULTI_TIMEFRAME_ANALYSIS.md)
- [Built-in strategies](docs/MULTI_STRATEGY_GUIDE.md)

## Requirements

- Python 3.10 or 3.11 (the versions covered by CI; other versions are untested)
- Tkinter (normally included with standard Python installations)
- Dependencies from `requirements.txt`

Create and activate a virtual environment:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Run

```powershell
python main.py
```

The supported entry point launches the desktop GUI. The documented command-line options are `--version`, `--debug`, and `--log FILE`; there is no supported headless trading command.

## Tests

```powershell
python -m pip install pytest
python -m pytest -q
```

The GitHub Actions workflow runs supported tests on Python 3.10 and 3.11 and a full-suite job. Tests use controlled fixtures and mocks for exchange behavior. They do not prove that Binance Testnet will accept or correctly execute every order lifecycle.

## Safety summary

Use the simulator by default. If performing operator-level Testnet checks, use dedicated Testnet credentials only and follow [Exchange Testnet operations](docs/EXCHANGE_OPERATIONS.md). The preflight and WebSocket smoke scripts are read-only: they do not place, cancel, or modify orders.

Never commit API keys, secrets, account configuration, local databases, trade history, or market snapshots. If a credential was ever committed, revoke or rotate it at the provider; deleting it from the latest tree does not erase Git history.

## Project memory and historical notes

Current architecture and maintenance pointers are kept in [Project notes](docs/PROJECT_MEMORY.md). The former root-level marketing guide and profit patch note were moved to `docs/archive/` and clearly marked as historical; do not use them as current feature or performance claims.
