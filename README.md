# CryptoScanner

A Python desktop application for cryptocurrency market scanning, technical analysis, paper trading, backtesting, and optional exchange connectivity.

> **Risk notice:** This software is experimental. It does not guarantee returns and must not be treated as financial advice. Cryptocurrency trading can result in total loss. Use the simulator or an exchange testnet first. Live trading is disabled by default in this branch.

## Project status

The repository is undergoing a safety and reliability remediation. Features described in older documentation may be incomplete or unverified. In particular:
- The current bot is spot-only.
- Binance Spot Testnet entries now require a confirmed exchange-native OCO list (LIMIT_MAKER take-profit plus STOP_LOSS market leg). Other exchange testnets are blocked until their own native protection adapters are implemented and verified.
- The running application still monitors prices and can request an orderly close, but the Binance OCO is the exchange-side protection. If OCO submission or cancellation is ambiguous, the bot halts and requires reconciliation.
- Open positions and pending execution intents are persisted atomically under the user's application-data directory. Startup now performs a read-only reconciliation snapshot (balances, open orders, and closed-order history) and matches pending intents by exchange order ID/client order ID where available. Any unavailable query or ambiguous match remains unresolved. Spot balances are never treated as proof that an asset belongs to this bot.
- Binance Spot Testnet now has a signed WebSocket API User Data Stream transport using the dedicated Testnet endpoint and HMAC-SHA256 `userDataStream.subscribe.signature` subscription. It reconnects with bounded exponential backoff, handles server shutdown/stream termination, and forwards decoded events to the deterministic reducer. New Binance Testnet entries are blocked until the authenticated stream subscription is confirmed; disconnects with tracked exposure require REST reconciliation. The transport does not submit/cancel orders, mutate position quantity/PnL, or clear the recovery lock. CI uses mocked sockets; a live Testnet connection has not yet been verified.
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

Real-money trading is **blocked in this branch**, including when an opt-in environment variable is present. Local state persistence and pre-submit idempotent order intents are implemented. Startup reconciliation is read-only and never clears state or unlocks trading. The generic CCXT adapter now fails closed if requested sandbox mode cannot be activated and rejects unverified generic stop/take-profit order types. Binance Spot has a native OCO adapter restricted to explicitly enabled Testnet mode; OCO submissions are not automatically retried, order-list IDs are persisted, manual closes cancel OCO first, and startup recovery inspects open OCO lists. The automated suite uses mocked exchange responses and does not prove external Testnet behavior. All Binance OCO submit, cancel, status, and open-list endpoints now fail closed unless CCXT sandbox mode is explicitly enabled. A live Binance Spot Testnet cycle has not been run from CI because no Testnet credentials are provisioned; use the simulator until an operator runs the documented external smoke test with dedicated Testnet keys. Never commit API keys, secrets, account configuration, trade history, or market snapshots.

CI runs the supported regression matrix on Python 3.10 and 3.11 and the complete test suite as a required blocking job on Python 3.11. The exchange-safety regression tests verify sandbox activation failures stop startup and unverified generic stop-order types are rejected.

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


## Read-only Binance Spot Testnet preflight

The operator preflight verifies the resolved CCXT API host is exactly `testnet.binance.vision`, then performs authenticated server-time and balance reads. It never submits, cancels, or modifies an order.

Set dedicated Binance Spot Testnet credentials in the environment (do not put them in source control):

```powershell
$env:CRYPTOSCAN_BINANCE_TESTNET_API_KEY = "..."
$env:CRYPTOSCAN_BINANCE_TESTNET_API_SECRET = "..."
python scripts/binance_spot_testnet_preflight.py --acknowledge-testnet
```

The check exits without making authenticated requests if credentials are missing or if the configured API host is not the exact Binance Spot Testnet host. It does not prove order placement, OCO lifecycle, partial fills, or restart recovery; those require a separately controlled order-cycle test on a funded Testnet account. Never use production credentials.

### Read-only WebSocket User Data Stream smoke test

After the REST preflight succeeds, verify the authenticated WebSocket subscription without placing an order:

```powershell
python scripts/binance_spot_testnet_stream_smoke.py --acknowledge-testnet
```

The command uses the same dedicated Testnet environment variables, connects only to the Spot Testnet WebSocket API, and exits after Binance acknowledges the signed User Data Stream subscription. It does not require an account event to occur and does not submit, cancel, or modify orders. A successful subscription acknowledgement verifies connectivity/authentication only; it does not prove order lifecycle or recovery behavior. Never use production credentials.
