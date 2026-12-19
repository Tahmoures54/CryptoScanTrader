# CryptoScanTrader 6.1.0 — Operator validation gates

This document is the execution record for the five release-hardening gates. It
separates automated evidence from actions that must be performed by an operator
against their own Binance Spot Testnet account or a clean Windows machine.

**Safety boundary:** Binance Production order placement is disabled. Do not
attempt to bypass configuration or GUI guards. Never send API credentials,
screenshots containing credentials, or unredacted account information to
ChatGPT, GitHub, issue trackers, or logs.

## Gate 1 — External Binance Spot Testnet lifecycle

### Local preparation

Use a dedicated Binance Spot Testnet account and API key. Enable only the
permissions needed for Spot Testnet; do not reuse a Production key. In a local
PowerShell session, set:

```powershell
$env:CRYPTOSCAN_BINANCE_TESTNET_API_KEY = "YOUR_TESTNET_KEY"
$env:CRYPTOSCAN_BINANCE_TESTNET_API_SECRET = "YOUR_TESTNET_SECRET"
```

From the repository root, run the read-only checks first:

```powershell
python scripts/binance_spot_testnet_preflight.py --acknowledge-testnet
python scripts/binance_spot_testnet_stream_smoke.py --acknowledge-testnet
```

Only after both pass, and after confirming the resolved endpoint is
`testnet.binance.vision`, the operator may deliberately authorize the bounded
one-shot order:

```powershell
python scripts/binance_spot_testnet_order_smoke.py --acknowledge-testnet-order --symbol BTC/USDT --quote-budget 5
```

The smoke script has a hard 10 USDT maximum, defaults to 5 USDT, uses a
LIMIT/IOC entry, does not retry an ambiguous submission, verifies the final
entry state, and verifies both native OCO children. It deliberately leaves
any confirmed filled quantity protected by its OCO. The operator must inspect
the exchange UI and safely close or allow the Testnet protection to execute.
Never run it again after an ambiguous response until the exchange order and
OCO history have been reconciled.

### Required external scenarios

Record each scenario independently. Do not mark a scenario passed from mocked
CI alone.

| Scenario | Required evidence | Pass condition |
| --- | --- | --- |
| Entry accepted | Exchange order ID, client ID, final status, executed quantity/price | Local intent matches the exchange order exactly |
| Entry rejected | Exchange rejection and local state | No phantom position; no retry loop |
| Timeout/ambiguous entry | Local intent and exchange order-history inspection | Recovery lock remains; no blind resubmission |
| Partial entry fill | Exchange fills/commission rows and local state | Filled quantity is protected or remains locked for operator reconciliation |
| OCO installation | List ID and both child IDs/statuses | Exactly two matching, unfilled NEW children before protection is declared active |
| Stop or target execution | Triggered child, sibling status, trade fills and commissions | No duplicate sell; residual exposure is reconciled |
| Manual close / cancel race | Cancel response plus fresh list and child status | No market close until cancellation is confirmed; uncertainty locks trading |
| Cancel/replace | Old list terminal, replacement list and child IDs | No unprotected interval is treated as safe |
| WebSocket disconnect/reconnect | Sanitized timestamps and REST snapshot | Reconnect alone does not clear the recovery lock |
| Process restart | State file/journal checkpoint and fresh exchange snapshot | No auto-start; unknown orders and journal gaps remain locked |
| External/manual order | Exchange UI order and stream/recovery report | Unknown order is surfaced and blocks entries |
| Commission accounting | Exchange trade/fill commission records | Missing or unconvertible fees block final PnL reconciliation |

The existing one-shot smoke test does not deterministically create a partial fill,
stop/target trigger, cancel/replace race, or restart gap. These require a
deliberately controlled operator-run Testnet session. Do not improvise by
placing multiple orders if you cannot account for every resulting exposure.

### Evidence record

For each run, save locally (not in a public issue) the UTC timestamp, exact
application commit SHA, app version, symbol, quote budget, order/list IDs,
sanitized final statuses, and screenshots with account identifiers and balances
redacted. Do not include API keys, signatures, or secrets.

## Gate 2 — Exposure, locked balances, partial fills and commissions

### Code-level controls present

- Per-order quote ceiling and aggregate quote exposure ceiling.
- Conservative current market reference for new entries and tracked positions.
- Pending buy intent exposure included in the aggregate calculation.
- Quote-asset match and configured symbol allowlist.
- Free quote balance check with configured fee reserve.
- Fail-closed behavior when required prices, balances, or tracked exposure cannot
  be valued.

These are client-side estimates. The local position ledger cannot independently
prove that every exchange-locked balance belongs to the bot. Startup recovery
must reconcile all open orders and OCO lists before entries can resume.

### Required Testnet comparison

Compare local requested quote, executed quantity, exchange fill prices, free
and locked balances, commissions in base/quote/third-asset currencies, and
remaining open-order exposure. Any fee in a currency that cannot be safely
converted must remain unresolved; do not invent an estimated realized PnL.
Include at least two symbols and a partial fill. Preserve sanitized exchange
trade records locally.

## Gate 3 — Emergency stop and close-only behavior

The emergency stop is intended to block new entries while allowing deliberate
management of existing positions. Its flag and reason are persisted in the
local trading state. A reset is refused while exchange recovery is required.

On an isolated Testnet account, verify:

1. Activate the emergency stop and confirm the GUI/status reports it active.
2. Attempt a new entry and confirm it is refused before any exchange order is
   submitted.
3. Confirm an existing position remains visible and is not silently discarded.
4. Stop and restart the app; confirm the emergency-stop state remains active.
5. Attempt reset while recovery is required; it must be refused.
6. Simulate a local persistence failure in automated tests. A failed reset must
   roll back to the active stop and require recovery. If activation itself cannot
   be persisted, the trading loop must halt and the operator must inspect all
   exchange orders manually before any restart.
7. Only after an independently verified, error-free recovery report, perform
   the explicit operator reset and confirm the persisted state is cleared.

Do not test this against Production. Do not use emergency stop as a substitute
for manually inspecting open exchange orders and protective OCO lists.

## Gate 4 — Clean Windows machine, configuration migration and package

The GitHub Actions Windows build and frozen self-check completed successfully
on the audited `main` code commit
`3bcf877040ec67832d687bacdcce1e12fa2e0a55` (workflow run `50525859432`).

- Artifact: `CryptoScanTrader-6.1.0-Windows-x64`
- Artifact ID: `17324639030`
- Size: 86,290,504 bytes
- SHA-256: `df33f77d0b3e383b0b7e1349a5bc0d899488cca847f107795ea2ac6d8c0f69ef`
- Python CI: workflow run `50525859415`; Python 3.10, Python 3.11 and full-suite jobs all passed.
- Artifact expiry: 2027-01-18.

This is CI build evidence only. The artifact has not yet passed clean-machine
installation, GUI, migration, or operator acceptance checks. It is a portable
ZIP, not a signed installer.

This confirms the CI build and frozen self-check for the exact audited code
commit; it does not replace the separate clean Windows 10/11 machine, GUI,
config migration, credential-handling and data-path checks below. Preserve the
artifact locally if it is needed for later review because the GitHub artifact
expires on 2027-01-18.

[Open the exact GitHub Actions run and artifact](https://github.com/Tahmoures54/CryptoScanTrader/actions/runs/50525859432).

On a separate clean Windows 10/11 x64 machine or clean VM:

1. Download the package from the GitHub Actions artifact or final GitHub
   Release; do not use a developer working directory.
2. Verify the SHA-256 against the checksum distributed with the exact same ZIP.
3. Extract to a normal user-writable directory and launch the executable.
4. Verify `--version` and `--self-check` where supported by the packaged
   executable.
5. Open the GUI and verify Simulator and Binance Spot Testnet labels are
   unambiguous. Production must remain blocked.
6. Start with a fresh profile and confirm the configuration directory and state
   files are created under the expected per-user application-data location.
7. Test migration from a copy of an older config. Confirm legacy values remain
   intact and new quote/exposure/open-order limits receive safe defaults. Never use a real API key
   in this test.
8. Verify logs do not reveal API keys, API secrets, signatures, or full
   credential-bearing request URLs.
9. Verify graceful shutdown preserves positions, pending intents, recovery
   locks, and emergency-stop state.
10. Record Windows version, package filename, ZIP SHA-256, app version, and
    pass/fail for each item.

A successful PyInstaller self-check is not equivalent to a clean-machine GUI
and account-migration test.

## Gate 5 — Secrets, history and security review

Run a secret scanner locally across all reachable Git refs and history. For
example, with Gitleaks installed:

```powershell
gitleaks detect --source . --redact --report-format json --report-path gitleaks-redacted.json
```

Also inspect all branches and tags, not only the current checkout. Review
configuration samples, logs, test fixtures, CI output, release assets, and
documentation for credentials. Do not upload raw scanner reports if they may
contain secret values.

If a credential was ever committed, deleting it from the latest tree is not
enough: revoke/rotate it at the provider, identify affected refs, and follow a
history-remediation plan. Do not rewrite shared history without a coordinated
approval. Verify GitHub secret-scanning/ push-protection alerts in the repository
settings if the feature is available.

Review that:
- API keys are never hard-coded or written to logs.
- Production credentials are never accepted by Testnet scripts.
- Withdrawals remain disabled and IP restrictions are used where available.
- Production order execution remains blocked in both config validation and GUI.
- The package contains no local config, state, logs, API keys, or developer
  environment files.
- Dependencies and licenses are reviewed before public distribution.

## Release decision

The five gates are not all complete until the external Testnet record, clean
Windows-machine record, and local secret-history scan have been reviewed. CI
success and a package artifact are necessary but insufficient. Keep the
Production trading lock in place until every P0 item has independently verified
evidence and a separate explicit release decision is recorded.

## Open-order capacity with the default cap

`max_open_orders` defaults to 3. Each new entry reserves two slots for the native OCO
children (`trading/trader.py`, `_validate_open_order_limit`). The check is
`observed + 2 <= max_open_orders`, where `observed` counts exchange open orders and
unresolved local buy intents.

With the default cap:

- With no open orders, one entry is accepted.
- With one protected position (two open OCO children), the next entry is refused,
  because `2 + 2 = 4 > 3`.

So the default allows one protected position at a time. To hold more, the operator must
raise `max_open_orders` deliberately and accept the added exposure. Each additional
position needs two more slots, so the cap must be at least `2 × positions + 2` during an
entry.
