# Exchange operations: Binance Spot Testnet

## Scope and current verification boundary

The repository includes Binance Spot Testnet safety checks and separate read-only Binance Spot Production account/user-stream diagnostics. These diagnostics never submit, cancel, or modify orders.

- `scripts/binance_spot_testnet_preflight.py` verifies that the resolved API host is exactly `testnet.binance.vision` and performs authenticated read operations.
- `scripts/binance_spot_testnet_stream_smoke.py` connects to the dedicated Spot Testnet WebSocket API and verifies the signed User Data Stream subscription acknowledgement.
- `scripts/binance_spot_production_readonly_preflight.py` verifies the official Spot Production REST host, account read access, Spot trading permission, and disabled withdrawals.
- `scripts/binance_spot_production_user_stream_smoke.py` performs the same read-only account checks and verifies a signed Production User Data Stream subscription for a bounded observation window.
- Automated CI uses mocks. A successful CI run or read-only smoke test does not verify order placement, OCO execution, partial fills, cancel/reprotect behavior, or restart recovery on the external exchange.

**Production order execution remains blocked.** Production diagnostics are optional, read-only connectivity checks only.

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


## 3.1 Optional: verify the Production account and private event stream (read-only)

Only run this after you deliberately create a Binance API key with Spot trading
permission enabled and withdrawals disabled. Restrict the key by IP where
possible. Do not paste the key into chat, GitHub, source files, screenshots, or
logs. Set it only in the local PowerShell session:

```powershell
$env:CRYPTOSCAN_BINANCE_PRODUCTION_API_KEY = "YOUR_PRODUCTION_KEY"
$env:CRYPTOSCAN_BINANCE_PRODUCTION_API_SECRET = "YOUR_PRODUCTION_SECRET"
```

Run the REST-only permission check:

```powershell
python scripts/binance_spot_production_readonly_preflight.py --acknowledge-production-read-only
```

Then verify the signed Production User Data Stream subscription for 60 seconds:

```powershell
python scripts/binance_spot_production_user_stream_smoke.py --acknowledge-production-user-stream --duration-seconds 60
```

The duration can be set from 10 to 3600 seconds. The command prints only
sanitized event summaries; it does not print balances, order prices, quantities,
API keys, or signatures. It performs no trading action. An idle account may
produce zero events; a successful subscription acknowledgement still verifies
the authenticated stream handshake.

A disconnect followed by reconnect is **not** proof that missed account events
were recovered. The smoke test is a connectivity diagnostic only. It does not
unlock the bot's Production mode and must not be interpreted as approval to
trade real funds. Stop the bot and inspect the exchange manually if account
state is uncertain.

## 3A. Run the existing bot in Binance Spot Testnet

The desktop GUI now permits the bot controls when the selected exchange is
Binance and the **Testnet** setting is explicitly enabled. Simulator remains
available. Binance production mode and every other live exchange remain
blocked.

Before starting the bot:

1. Select Binance, enable **Testnet**, and enter dedicated Spot Testnet API
   credentials in the local settings.
2. Confirm that the credentials are from Binance Spot Testnet, not a production
   account. Never enable withdrawals on exchange API credentials.
3. Confirm the Binance user stream reports connected and no REST reconciliation
   warning is present. The bot rejects new entries while the stream is not
   authenticated or reconciliation is required.
4. Start with isolated Testnet funds and a small, bounded symbol list. The bot
   uses market entries and attempts to install an exchange-native OCO after a
   confirmed fill. If protection cannot be confirmed, it enters recovery lock.

This GUI path is for Testnet validation only. It does not enable production
trading and does not replace the full external lifecycle test plan below.


## 3B. One-shot bounded order + OCO smoke test

After the read-only REST and User Data Stream checks pass, an operator may
choose to run the one-shot order smoke test against dedicated Spot Testnet
credentials. This is an actual Testnet transaction, not a mock test.

The script:

- refuses any resolved API host other than `testnet.binance.vision`;
- refuses Futures and caps the quote budget at **10 USDT** (default 5 USDT);
- submits one limit/IOC buy, so the entry price is capped and any unfilled
  remainder is canceled and checked;
- derives the protective OCO quantity from the confirmed fill and currently
  free base-asset balance;
- submits one native OCO and verifies the list plus both child orders;
- never retries an ambiguous entry or OCO submission.

Windows PowerShell:

```powershell
python scripts/binance_spot_testnet_order_smoke.py --acknowledge-testnet-order
```

Optional arguments include `--symbol BTC/USDT`, `--quote-budget 5`,
`--stop-loss-pct 2`, and `--take-profit-pct 3`. The hard quote-budget cap
cannot be raised by command-line input.

**This test intentionally leaves the small Testnet position open under its
verified OCO.** It does not use production funds. Check the printed order and
OCO IDs in the Binance Spot Testnet UI. Allow one protective child to trigger,
or close the Testnet position manually after carefully canceling/reconciling
the OCO. If the script reports an ambiguous submission or an unverified OCO,
do not rerun it: inspect order history and open OCO lists first.

The smoke test verifies one accepted entry and active protective list/children.
It does not by itself validate stop/target triggering, partial-fill races,
restart recovery, or production readiness.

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


## 7. Static OCO stop management

Binance Spot Testnet OCO child orders retain the stop and take-profit prices submitted when the OCO is created. Until a verified exchange-side cancel/replace lifecycle exists, the desktop bot deliberately disables local break-even and trailing-stop mutations while a confirmed Binance OCO is active. Local stop/target values therefore remain aligned with the submitted exchange orders. Simulator positions retain local dynamic stop behavior.

This is a documented limitation, not a claim that dynamic stops are updated at Binance. Do not treat configured break-even or trailing percentages as active dynamic protection on Binance. Any future implementation must prove cancel/replace race handling, partial-fill coverage, disconnect/restart recovery, and residual-exposure protection on Testnet before enabling dynamic OCO updates.


## 4. Real-account credential preflight (read-only; no trading)

A separate Production **read-only** preflight is available for verifying that a
real Binance Spot API key reaches the official Spot REST API, has Spot trading
permission, and has withdrawals disabled. This is not a trading feature and
does not unlock Production orders.

Create a dedicated API key with **Read** and **Spot & Margin Trading** only;
leave **Enable Withdrawals** disabled and use an IP allowlist where practical.
Do not reuse Testnet credentials. Never paste credentials into chat, GitHub,
screenshots, or repository files.

Windows PowerShell:

```powershell
$env:CRYPTOSCAN_BINANCE_PRODUCTION_API_KEY = "YOUR_PRODUCTION_KEY"
$env:CRYPTOSCAN_BINANCE_PRODUCTION_API_SECRET = "YOUR_PRODUCTION_SECRET"
python scripts/binance_spot_production_readonly_preflight.py --acknowledge-production-read-only
```

The script verifies the resolved API hostname before authenticated calls and
uses only Binance Spot `GET /api/v3/account` plus server-time retrieval. It
fails closed if the account type, Spot trading permission, withdrawal-disabled
state, or response shape cannot be verified. It never submits, cancels, or
modifies an order. Clear the environment variables after the check:

```powershell
Remove-Item Env:CRYPTOSCAN_BINANCE_PRODUCTION_API_KEY
Remove-Item Env:CRYPTOSCAN_BINANCE_PRODUCTION_API_SECRET
```

A successful preflight proves only read access and the reported account
permissions. Production order placement remains blocked pending external Testnet lifecycle
evidence and independent safety review. The code now contains separate,
exact-host-guarded Production Spot OCO create/cancel adapter methods and the
Trader selects Production-specific OCO methods when configured for Production.
This adapter work is not evidence of live-order safety: the normal configuration
validator and GUI still refuse Production trading, and no Production order has
been submitted or validated by this project.


## Operator recovery workflow in the desktop app

When a Binance Spot stream disconnects, an account order/list event arrives, or
the application restarts with a journal newer than its last acknowledged
checkpoint, the bot enters a recovery lock. New entries remain disabled.

1. Open the Trading Bot panel and select **Connect Recovery Monitor**. This
   starts only the authenticated User Data Stream; it does not start the trading
   loop or submit/cancel/modify orders.
2. Wait until the status shows the stream connected.
3. Select **Inspect Exchange Recovery**. The report queries balances, open
   orders, recent order history and native OCO list/child states.
4. If the report contains any error, unknown order, missing OCO, identity
   mismatch, partial fill, filled child with a live sibling, or unavailable
   snapshot, do not acknowledge it. Investigate directly in the Binance account.
5. Only when the report is complete and error-free, personally compare the
   exchange account and report. The operator acknowledgement requires an
   identity, written notes and the exact confirmation phrase shown in the app.
   The report hash and journal checkpoint are saved to the local recovery audit.
6. A later event or application restart creates a new reconciliation requirement.
   Reconnecting alone never clears the lock.

The journal is append-only and hash chained. Acknowledgement checkpoints only
the exact verified prefix; a later journal event cannot be hidden by an earlier
review. The recovery action is an explicit operator decision, not an automatic
claim that balances belong to this bot.

## Binance Spot quote exposure limits

The Bot Settings panel exposes two additional ceilings:

- max_order_quote: maximum estimated quote value for one new Binance Spot entry
  (default 50 quote units).
- max_total_exposure_quote: maximum combined estimated quote exposure across
  tracked positions, pending entries and the new entry (default 150 quote units).

Every Binance entry also checks the configured symbol allowlist and current
free quote-currency balance, including the configured fee reserve. If price,
balance, position or pending exposure cannot be valued safely, the entry is
refused. These are conservative client-side controls, not a guarantee against
market gaps, exchange outages or losses beyond the configured estimates.


## Five-gate operator validation record

Use [OPERATOR_VALIDATION_6_1_0.md](OPERATOR_VALIDATION_6_1_0.md) for the
controlled external Testnet lifecycle matrix, exposure/commission comparison,
emergency-stop checks, clean Windows-machine checklist, and secrets/history
review. The guide deliberately separates automated mock coverage from actions
that require the operator's own Testnet account and clean Windows environment.
