# Release preflight — CryptoScanTrader 6.1.0

## Scope and safety

This procedure validates the **Binance Spot Testnet** and the Windows portable package. It does not authorize real-money trading. Production order submission is intentionally blocked in configuration validation and GUI policy. Do not patch, monkey-patch, or bypass those guards.

Use a dedicated Testnet account and Testnet-only API credentials. Never paste credentials into chat, GitHub, screenshots, command history, or logs. Do not enable withdrawals. The Testnet smoke order is a real Testnet order and may leave a simulated position protected by an OCO list.

Run from the repository root in PowerShell. Use Python 3.11 for the supported Windows package path.

## 1. Prepare Testnet credentials

```powershell
$env:CRYPTOSCAN_BINANCE_TESTNET_API_KEY = "YOUR_TESTNET_KEY"
$env:CRYPTOSCAN_BINANCE_TESTNET_API_SECRET = "YOUR_TESTNET_SECRET"
```

Acceptance:
- Both variables are set in the current PowerShell process only.
- They belong to Binance Spot Testnet, not the Production account.
- The API key has only the permissions needed for Testnet trading and user-data reads; withdrawals are not enabled.

## 2. Read-only Testnet preflight

```powershell
python scripts/binance_spot_testnet_preflight.py --acknowledge-testnet
```

Acceptance:
- Exit code is 0.
- The resolved REST endpoint is the Binance Spot Testnet host `testnet.binance.vision`.
- Account/balance and symbol metadata checks complete without authentication or filter errors.
- Any endpoint mismatch, missing permission, or uncertain response is a failure. Do not continue.

## 3. Signed WebSocket smoke

```powershell
python scripts/binance_spot_testnet_stream_smoke.py --acknowledge-testnet
```

Acceptance:
- Exit code is 0.
- Authenticated stream connection is established and a valid connection/event observation is reported.
- Disconnect, timeout, invalid signature, or an unverified stream state is a failure. A successful connection alone does not prove restart recovery.

## 4. One-shot bounded order and native OCO smoke

Only proceed after steps 2 and 3 pass and you have verified the active endpoint is Testnet.

```powershell
python scripts/binance_spot_testnet_order_smoke.py --acknowledge-testnet-order --symbol BTC/USDT --quote-budget 5
```

The script enforces a hard maximum quote budget of 10 USDT. The command above requests 5 USDT. It submits a bounded LIMIT/IOC entry once, does not blindly retry an ambiguous submission, reconciles the final entry status, and submits native OCO protection for confirmed filled quantity.

Acceptance:
- Exit code is 0 and the report identifies the Testnet endpoint.
- The entry order has a known terminal status and executed quantity.
- The OCO list ID is present for every confirmed filled quantity.
- Both OCO child orders are present and in the expected active state; the report must not label protection active from a list-level status alone.
- No unresolved/ambiguous order, residual unprotected quantity, or unexplained balance discrepancy remains.

If the command times out or returns an ambiguous result, **do not run it again**. Inspect the Testnet account order history and OCO list first, then reconcile manually. Do not assume a timeout means the exchange rejected the order.

## 5. Independent OCO inspection

In the Binance Spot Testnet web interface, open the BTC/USDT order history and order-list/OCO history. Compare the order/list IDs and quantities with the smoke report.

Acceptance:
- One OCO list corresponds to the confirmed entry fill.
- Both child order IDs and their side, quantity, stop/limit prices, and statuses match the report.
- The protected quantity is not greater than the confirmed filled quantity and no filled residual remains unprotected.
- If the OCO is no longer active because a child executed or was canceled, verify the sibling's terminal state and reconcile the remaining base-asset balance before considering the test closed.

After recording sanitized evidence, either allow the Testnet protection to execute or deliberately close the Testnet position using the exchange UI after confirming the OCO cancellation/child states. Never improvise a second order while the first outcome is unknown.

## 6. Additional operator lifecycle scenarios

The one-shot script does **not** deterministically prove partial fills, stop/target triggering, cancel/replace races, WebSocket interruption during OCO, process restart, emergency-stop persistence, or fee conversion. These remain mandatory operator-run Testnet scenarios. Use the detailed matrix in [OPERATOR_VALIDATION_6_1_0.md](OPERATOR_VALIDATION_6_1_0.md) and retain sanitized evidence for each scenario.

Acceptance requires:
- Partial entry fill is either protected for the exact filled amount or remains blocked for operator reconciliation.
- Disconnect/reconnect and process restart never clear the recovery lock automatically.
- Cancel/replace never creates an unprotected interval treated as safe.
- Both OCO children and sibling state are reconciled after a trigger or manual close.
- Fees in base, quote, and third-asset currencies reconcile; unknown fee conversion blocks final PnL reconciliation.

## 7. Build the Windows portable package locally

On a clean Windows 10/11 x64 machine with Python 3.11 and Git installed:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1
```

The script installs pinned PyInstaller plus project requirements, checks GUI imports, builds the onedir executable, runs frozen `--self-check` and `--version`, copies operator docs/license/build manifest, creates a ZIP, and writes a SHA-256 sidecar.

Acceptance:
- Script exits successfully.
- `dist/CryptoScanTrader-6.1.0-Windows-x64.zip` and its `.sha256` file exist.
- SHA-256 is recorded and independently verified after copying the ZIP.
- On a separate clean Windows profile/VM, extract and launch the app; verify GUI, data paths, configuration migration, logs, shutdown persistence, and explicit Simulator/Testnet labels.
- Production remains unavailable in the GUI.

GitHub Actions build evidence is not a substitute for clean-machine acceptance.

## 8. Evidence record

Keep evidence locally and sanitize it before sharing:
- UTC date/time, exact commit SHA, app version, Windows version, Python version.
- Testnet script command, exit code, endpoint host, and sanitized summary.
- Entry order ID, OCO list ID, child order IDs and final statuses.
- Package filename, byte size, SHA-256, and clean-machine checklist result.

Never share API keys/secrets, signatures, account identifiers, unredacted balances, or raw local state databases.

## Release decision

A green CI run, successful Testnet preflight, or successful one-shot OCO smoke is not sufficient to enable Production. Keep the Production Gate closed until all external lifecycle, recovery, exposure-accounting, security, and clean-Windows gates are independently reviewed. Production activation requires a separate explicit decision and is outside this preflight.
