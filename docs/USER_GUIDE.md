# User guide

## 1. What this application is

CryptoScanTrader is a Python desktop application for market scanning, technical analysis, strategy research, paper trading, and limited exchange-testnet integration. It is an experimental tool. It is not a managed trading service and does not guarantee returns.

The current supported application entry point is `main.py`. The app launches a Tkinter graphical interface. A headless trading process is not a supported operating mode.

## 2. Install

### Requirements

- Python 3.10 or newer (Python 3.11 is used by the full CI suite).
- Tkinter available in the Python installation.
- Network access for public market-data and optional exchange-testnet checks.
- Packages listed in the repository's `requirements.txt`.

### Windows PowerShell

From the repository directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If the Python launcher does not provide 3.11, use another supported Python 3.10+ installation.

## 3. Launch

```powershell
python main.py
```

The application opens its desktop GUI. The current CLI options are `--version`, `--debug`, and `--log FILE`. These options do not enable headless trading.

## 4. Recommended workflow

1. Start with market scanning and inspect the underlying signal context.
2. Treat indicators, scores, market context, and model probabilities as analytical inputs, not guarantees or standalone trade instructions.
3. Use the paper-trading simulator to understand entries, exits, fees, and recorded outcomes.
4. Use the Historical Backtest / Strategy Research Lab for controlled historical research. Review the fee, slippage, sample size, and date-range assumptions before interpreting a result.
5. Keep a record of the exact strategy configuration and software revision used for each experiment.
6. Do not enable or attempt real-money execution. It is blocked in the current code.

## 5. Paper trading, backtesting, and exchange Testnet are different

| Mode | What it represents | What it does not prove |
| --- | --- | --- |
| Paper trading | Local simulated orders, balances, fills, and PnL | Exchange acceptance, liquidity, or real fills |
| Backtesting | A historical simulation over supplied market candles | Future profitability or live execution quality |
| Binance Spot Testnet | Exchange sandbox behavior when an operator explicitly runs the checks | Production exchange behavior or a fully verified live order lifecycle |
| Real-money trading | Disabled by the current safety implementation | It must not be enabled by bypassing safeguards |

## 6. Strategy research

The Strategy Research Lab compares built-in or configured rules against a common historical data set. Read [Strategy Research Lab](STRATEGY_RESEARCH_LAB.md) and [Analysis validation](ANALYSIS_VALIDATION.md) before relying on any report.

A leaderboard threshold is only a display filter. Small samples, overlapping market regimes, OHLC intrabar ambiguity, omitted market impact, and parameter selection can all make results misleading. A strategy must not be called profitable based on a single backtest or paper-trading run.

## 7. Machine-learning outputs

The opportunity-learning subsystem distinguishes source types and records provenance. Depending on the eligible data available, research inputs can include scanner opportunities, paper-trade outcomes, explicitly imported backtest samples, and verified completed exchange trades. These are not interchangeable:

- A scanner signal that was never executed is a hypothetical opportunity label.
- A paper trade is a simulator outcome.
- A backtest sample is a historical simulation.
- An exchange trade must be reconciled against exchange order/trade history before it is treated as a verified fill.

The importer’s `exchange_verified=True` flag is a trust assertion made by the caller; it is not cryptographic proof. See [Opportunity learning](OPPORTUNITY_LEARNING.md). Model scores are research outputs and do not authorize or trigger orders.

## 8. Data and settings

Runtime state, local databases, logs, and credentials are user-specific data. Keep them outside version control. The repository intentionally excludes private runtime data and secrets. Back up important local data before changing machines or reinstalling the application; do not upload private databases or credentials to public issue trackers.

## 9. Troubleshooting

- If dependencies fail to install, confirm the active virtual environment and Python version.
- If the GUI does not start, verify that Tkinter is included in the Python installation.
- If public market data is unavailable, check network access and the configured data provider.
- If Testnet credentials are missing or the endpoint is not the exact Spot Testnet host, the preflight should stop without making authenticated requests.
- If an exchange action is ambiguous or recovery is required, do not retry blindly or clear local state. Follow the operator guidance and reconcile with the exchange.

## 10. Safety

Never use production API credentials for Testnet checks. Never commit secrets. Do not interpret a green CI run as proof of exchange integration or production readiness. See [Security](SECURITY.md), [Exchange operations](EXCHANGE_OPERATIONS.md), and [Release readiness](RELEASE_READINESS.md).
