# Exchange operations: Binance Spot Testnet

## Scope and current verification boundary

The repository includes Binance Spot Testnet-specific safety checks and a signed WebSocket User Data Stream smoke test. These scripts are intentionally read-only.

- `scripts/binance_spot_testnet_preflight.py` verifies that the resolved API host is exactly `testnet.binance.vision` and performs authenticated read operations.
- `scripts/binance_spot_testnet_stream_smoke.py` connects to the dedicated Spot Testnet WebSocket API and verifies the signed User Data Stream subscription acknowledgement.
- Neither script submits, cancels, or modifies an order.
- Automated CI uses mocks. A successful CI run or read-only smoke test does not verify order placement, OCO execution, partial fills, cancel/reprotect behavior, or restart recovery on the external exchange.

**Do not use production credentials. Real-money execution remains blocked.**

## 1. Prepare dedicated Testnet credentials

Create credentials only for Binance Spot Testnet. Store them in the current shell environment, not in source files, command history, screenshots, or repository configuration.

Windows PowerShell:

```powershell
$env:CRYPTOSCAN_BINANCE_TESTNET_API_KEY = "YOUR_TESTNET_KEY"
$env:CRYPTOSCAN_BINANCE_TESTNET_API_SECRET = "YOUR_TESTNET_SECRET"
```

Do not paste credentials into chat, GitHub issues, pull requests, or logs.

## 2. Run the REST preflight

```powershell
python scripts/binance_spot_testnet_preflight.py --acknowledge-testnet
```

The script must stop if either credential is absent or if the resolved host is not exactly the Binance Spot Testnet host. It performs read-only server-time and account-balance checks.

## 3. Run the WebSocket subscription smoke test

After the REST preflight succeeds:

```powershell
python scripts/binance_spot_testnet_stream_smoke.py --acknowledge-testnet
```

A successful result confirms connection and signed subscription acknowledgement only. It does not prove that account events will be received during a trade or that the trading engine can safely reconcile an order lifecycle.

## 4. Before any future end-to-end Testnet order test

A separately approved, controlled Testnet test plan must cover at least:

1. Entry intent persistence before submission.
2. Accepted, rejected, timed-out, and ambiguous submission outcomes.
3. Exchange-native OCO creation and confirmation.
4. Stop-loss and take-profit triggering.
5. Partial fills and multiple fill commissions.
6. Manual close while protective orders exist.
7. OCO cancellation, cancellation timeout, and replacement protection.
8. WebSocket disconnect, reconnect, stream termination, and REST reconciliation.
9. Application restart with open positions, open orders, and incomplete intents.
10. Duplicate events, delayed events, unknown orders, and mismatched client order IDs.
11. Fee reconciliation and realized PnL only from confirmed fills and reported commissions.
12. Safe halt behavior whenever state cannot be reconciled.

Use isolated Testnet funds and a bounded test plan. Do not improvise tests against a production account. Capture sanitized evidence, test conditions, and the exact commit SHA.

## 5. Recovery rules

- Never blindly resubmit an order after a timeout.
- Never infer bot ownership solely from a spot asset balance.
- Do not clear a recovery lock because an API request failed or returned incomplete data.
- A successful WebSocket reconnect does not close a stream gap, even when local positions and pending intents are empty; unknown/manual account activity may have occurred while disconnected.
- Treat missing order/fee information as unresolved; do not silently estimate exchange-reported fees.
- Reconcile local intents, exchange orders, order lists, trades, and commissions before resuming.
- If reconciliation is ambiguous, stop and investigate rather than guessing.

## 6. What remains unverified

Until the complete controlled Testnet lifecycle above has been run and reviewed, the following must remain marked unverified: external OCO lifecycle, partial-fill handling under real exchange event ordering, cancel/reprotect races, disconnect/restart recovery against the live Testnet API, and end-to-end realized-PnL reconciliation.


## 7. Static OCO and dynamic stop settings

Binance Spot Testnet positions use an exchange-native OCO installed at entry. Its stop and take-profit prices are static for the lifetime of that order list. The bot does not yet implement a verified atomic OCO cancel/replace lifecycle. Therefore local break-even and trailing-stop adjustments are deliberately disabled while a Binance OCO is active; the bot keeps its local stop/target values aligned with the exchange order list and emits a warning. This limitation does not apply to simulator positions.

Do not interpret the configured trailing-stop or break-even percentages as dynamically modifying a live Binance OCO. A future implementation must cover cancel/replace races, partial fills, disconnects, and residual-exposure protection before enabling those controls for Binance.
