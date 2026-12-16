# CryptoScanner

A Python desktop application for cryptocurrency market scanning, technical analysis, paper trading, backtesting, and optional exchange connectivity.

> **Risk notice:** This software is experimental. It does not guarantee returns and must not be treated as financial advice. Cryptocurrency trading can result in total loss. Use the simulator or an exchange testnet first. Live trading is disabled by default in this branch.

## Project status

The repository is undergoing a safety and reliability remediation. Features described in older documentation may be incomplete or unverified. In particular:
- The current bot is spot-only.
- Stop-loss and take-profit monitoring is performed by the running application; do not assume exchange-native protective orders are installed.
- Position state is currently held in process memory. A process crash or forced termination can still require manual exchange reconciliation.
- Backtest and learner results are historical research outputs, not evidence of future profitability.

## Requirements

- Python 3.10+
- Windows is the primary desktop target.
- Tkinter is included with most standard Python distributions.
- Install dependencies in a virtual environment:

```bash
python -m venv .venv
# Windows PowerShell:
.venv\\Scripts\\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Run

```bash
python main.py
```

The application loads its GUI. The command-line flags currently supported are `--version`, `--debug`, and `--log FILE`. There is no supported headless-bot command at this time.

## Exchange safety

The simulator is the recommended default. Exchange testnet mode can be used for integration testing when supported by the selected exchange.

Real-money trading is **blocked in this branch**, including when an opt-in environment variable is present. Durable position recovery, exchange-native protective orders, and startup reconciliation are not yet implemented and tested together. Use the simulator or exchange testnet only. Never commit API keys, secrets, account configuration, trade history, or market snapshots.

The legacy signal-tracker test files currently contain known stale fixtures and behavior expectations. The supported regression suite runs as a blocking CI job; the complete legacy suite remains visible in a separate non-blocking job until those tests are repaired. A non-blocking job failure is not a passing test result.

## Tests

```bash
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

## Data and credentials

Private configuration and runtime data belong outside version control. The application stores user-specific data under the platform's application-data directory where supported. The `secrets/` directory and generated `data/` files are intentionally ignored by Git.

If a credential was ever committed, deleting it from the latest source tree does **not** remove it from Git history. Revoke or rotate it at its provider, then configure the replacement locally. Do not reuse a previously committed key.

## License

No license grant is currently included. All rights remain with the copyright holder unless a separate written license is provided.
