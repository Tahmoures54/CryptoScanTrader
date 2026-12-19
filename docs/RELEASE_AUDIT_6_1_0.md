# CryptoScanTrader 6.1.0 — final release audit

**Audit baseline:** `634ac7e5c81e2c895d8d0e1a0d9d074a660e4d0d`  
**Code commit audited:** `3bcf877040ec67832d687bacdcce1e12fa2e0a55`  
**Decision:** Release-candidate package only. Production trading remains blocked.

This report separates automated code evidence from exchange/account and clean-machine evidence that cannot be established by GitHub CI.

## 1. Merged changes

| PR | Result | Scope |
| --- | --- | --- |
| [#93](https://github.com/Tahmoures54/CryptoScanTrader/pull/93) | Merged; cancellation hardening later restored and expanded in #102 | Initial single-shot cancellation fix |
| [#94](https://github.com/Tahmoures54/CryptoScanTrader/pull/94) | Merged | Testnet/Windows preflight, security notes, initial release evidence |
| [#97](https://github.com/Tahmoures54/CryptoScanTrader/pull/97) | Merged | `max_open_orders`, Binance `stepSize` validation, risk-cap tests |
| [#100](https://github.com/Tahmoures54/CryptoScanTrader/pull/100) | Merged | Reserve two open-order slots for the native OCO child orders before a new entry |
| [#102](https://github.com/Tahmoures54/CryptoScanTrader/pull/102) | Merged | Restore single-shot cancellation, ambiguous-outcome handling, HTTP 429/5xx tests, direct Binance Production generic order/cancel guards |
| [#104](https://github.com/Tahmoures54/CryptoScanTrader/pull/104) | Merged | WebSocket disconnect during in-flight OCO regression test |
| [#105](https://github.com/Tahmoures54/CryptoScanTrader/pull/105) | Merged | Disable raw CCXT verbose output and redact exchange exception text from logs and local recovery state |

The authoritative current cancellation behavior is the implementation in PR #102. During branch porting, an older adapter-file snapshot reintroduced the earlier retry behavior; the current-main audit detected it and PR #102 restored the fix with additional tests. Always verify the current `main` tree, not only historical PR state.

## 2. Order/OCO/recovery path

| Point / code path | Failure mode | Current behavior | Desired behavior | Remaining gap |
| --- | --- | --- | --- | --- |
| Configuration and entry gate — `trading/bot_config.py:validate_config`, `trading/trader.py:TradingBot._init_exchange`, `gui_safety_policy.py:live_trading_block_reason` | Production selected, invalid mode or GUI bypass attempt | Config validation rejects Production; GUI blocks live mode; generic direct Binance Production `place_order`/`cancel_order` are rejected unless sandbox is enabled | Every normal and direct generic entry/cancel path remains Testnet-only | Clean Windows UI-label and operator-mode verification |
| Entry preflight — `_submit_order_with_intent_serialized`, `_validate_entry_quote_risk`, `_validate_open_order_limit` | Recovery lock, emergency stop, missing balance/order snapshot, exposure or open-order cap exceeded, intent persistence failure | Entry is refused; malformed/unavailable exchange open-order snapshot fails closed; intent is persisted before mutation; two OCO child slots are reserved | No exchange mutation until all local and exchange preconditions are verified | Compare locked balances and all manual/external orders on Testnet |
| Order request/response — `CCXTClient.place_order` | Timeout, ambiguous response, HTTP 429/500/503 | One `create_order` call; no blind retry; pending intent remains unknown/recovery-locked; direct Production call blocked | Reconcile by exchange order/client ID before any deliberate resubmission | Exercise accepted, rejected, timeout and ambiguous outcomes on Testnet |
| Partial fill/remainder cancel — `_cancel_unfilled_entry_remainder`, `CCXTClient.cancel_order` | Partial fill, cancel timeout, cancel response lost, residual order still open | One cancel attempt, fresh order-status read; only confirmed fill quantity proceeds to protection; unknown state remains locked | Confirm terminal remainder state and protect the exact executed quantity | Controlled partial-fill/cancel race and fee reconciliation on Testnet |
| Protective OCO — `_install_exchange_protection`, OCO create/status readers | OCO rejected/times out, list response missing, child missing/partial/unknown | OCO intent persisted first; one native request; requires `EXECUTING` list and exactly two matching unfilled `NEW` children; otherwise protection is unknown and recovery lock stays active | Never declare a position protected without both verified children for the confirmed fill | Trigger stop and target, inspect sibling state, fees and residual balances on Testnet |
| OCO cancellation — native OCO cancel adapters and status readers | Cancel timeout, stale list status, manual-close/cancel race | Single native request without retry; status must be re-read; generic cancellation reports unknown rather than assuming success | Do not close/reprotect until old list and both child states are reconciled | Manual-close and cancel/reprotect race on Testnet |
| WebSocket events — `mark_binance_user_stream_disconnected`, `handle_binance_user_stream_event`, durable journal | Disconnect during OCO, duplicate/out-of-order event, journal append/integrity failure | Disconnect/journal failure sets recovery lock; reducer tests cover duplicate/out-of-order events; PR #104 covers disconnect during OCO; reconnect alone does not clear lock | Reconcile missed account events against REST before resuming | Real disconnect/reconnect with fills during an active Testnet OCO |
| Restart/recovery — `_load_persistent_state`, `inspect_recovery`, `acknowledge_recovery` | Restart with open orders/OCO, unresolved intent or journal gap | Persisted unresolved state remains locked; recovery inspection reads exchange orders/OCO/fills/balances; explicit operator acknowledgement required | Never auto-start or clear recovery from reconnect alone | Restart with real open orders/OCO and compare REST snapshot to local state |
| Exchange error logging — `CCXTClient._call`, trader recovery/logging | Error body contains signed URL, signature or API-key header | Raw CCXT verbose is forced off; exception text is reduced to class labels in logs and persisted recovery diagnostics | No credential-bearing request data in logs, state files or UI diagnostics | Run local log review on a clean Windows profile and full Gitleaks history scan |


### Important protection limitation

If an entry is confirmed but OCO creation is rejected, times out, or cannot be verified, the application marks protection unknown and blocks new entries. That lock does **not** magically protect the existing asset. The operator must inspect the Testnet account and reconcile or protect/close the residual exposure manually. No automatic market-close fallback is claimed as proven.

## 3. Risk and volume controls

- Existing `max_order_quote` is the per-order quote-notional ceiling.
- Existing `max_total_exposure_quote` is the aggregate tracked quote-exposure ceiling.
- Existing `max_open_positions` remains a separate position-count limit.
- New `max_open_orders` defaults to 3 and is validated in the range 2–20.
- A new Binance Spot entry reserves two additional open-order slots for its protective OCO children. If the exchange open-order snapshot is missing or malformed, the entry is refused.
- Binance quantity is checked against minimum/maximum quantity, applicable `LOT_SIZE`/`MARKET_LOT_SIZE` step increments, and minimum/maximum notional filters after precision conversion.
- Limits are client-side controls. They do not prove that the local ledger includes every external/manual order or exchange-locked balance.

## 4. Automated failure coverage

Mock-only CI coverage includes:

- ambiguous order-create timeout and persisted unknown intent;
- single-shot generic cancellation, including timeout and malformed response;
- HTTP 429, 500 and 503 on generic create/cancel and native OCO create/cancel, with no blind mutation retry;
- partial fill, remainder cancellation and OCO protection for confirmed quantity;
- OCO list/child verification and refusal to mark incomplete or partially filled children fully protected;
- WebSocket disconnect during OCO submission while the recovery lock remains active;
- duplicate/out-of-order stream events, journal integrity and restart/reconciliation behavior;
- direct Binance Production generic order and cancellation refusal;
- per-order/aggregate exposure, open-order cap, OCO slot reservation, precision, step size, min quantity and min notional.

These tests do not simulate Binance's actual matching engine and are not evidence of live exchange execution.

## 5. Security findings and boundaries

- The current repository tree filename scan found no `.env`, PEM/private-key file, or `secrets/` directory; the only credential-related path found was a test fixture file. A limited source search for obvious `api_secret`, `private_key` and `withdraw` identifiers returned no application withdrawal implementation. This is not a full secret scan.
- No application-level withdrawal operation was identified in the reviewed trading path. Withdrawal permission is controlled in the exchange account/API-key settings; the operator must verify it is disabled.
- A previously exposed credential was revoked/rotated and the `secrets/` path was removed from branches/tags. GitHub cached pull-request refs/forks and the complete local history still require independent verification.
- The current source tree search did not identify a committed `.env`, PEM/private-key file, or secrets directory. A previous exposed credential was revoked/rotated and the `secrets/` path was removed from branches/tags; GitHub cached pull-request refs/forks still require confirmation/purge.
- The full Gitleaks scan across the complete local clone, every reachable ref and Git history remains an operator task. Current-tree search is not a substitute.
- Raw CCXT verbose request logging is forced off even if `CCXT_VERBOSE` or caller options request it.
- Exchange/trader error logs and recovery state store exception-class labels instead of raw signed URLs, query strings or exception bodies.
- GUI-entered credentials are encrypted locally, but the encryption key is stored beside the config file in the same user-data directory. This is not a secure vault against another process running as the same user.
- Local trading state/journals are user-controlled files, not a tamper-resistant central ledger.
- Low-level Production protective-OCO adapter methods remain separate and exact-host guarded. They do not enable generic entry submission; the trader configuration and GUI Production gate remain closed, and generic direct Binance Production `place_order`/`cancel_order` calls are blocked.

## 6. Windows package

The repository builds a portable ZIP with `scripts/build_windows.ps1` and GitHub Actions. It is not a signed installer.

- Python CI: run `50525859415`, all Python 3.10, Python 3.11 and full-suite jobs passed.
- Windows Portable Package: run `50525859432`, build and frozen self-check passed.
- Artifact: `CryptoScanTrader-6.1.0-Windows-x64`, 86,290,504 bytes.
- Artifact ID: `17324639030`.
- SHA-256: `df33f77d0b3e383b0b7e1349a5bc0d899488cca847f107795ea2ac6d8c0f69ef`.
- Expiry: 2027-01-18.

CI build and frozen self-check do not replace a clean Windows 10/11 machine test.

## 7. Remaining operator tasks — release blockers

1. Run the exact Testnet commands in [PREFLIGHT.md](PREFLIGHT.md): read-only preflight, signed WebSocket smoke, and the bounded 5 USDT order/OCO smoke.
2. Independently inspect the entry order, OCO list and both child orders in the Binance Spot Testnet UI. Do not rerun an ambiguous smoke command before reconciling exchange history.
3. On Testnet, execute partial fill, stop-loss trigger, take-profit trigger, manual close, cancel/reprotect race, WebSocket disconnect/reconnect, restart with open order/OCO, external/manual order and fee-reconciliation scenarios. Retain sanitized evidence.
4. On a clean Windows 10/11 x64 VM/profile, verify the ZIP checksum, launch, GUI environment labels, config migration, data paths, logs and restart persistence.
5. Run `gitleaks detect --source . --redact --report-format json --report-path gitleaks-redacted.json` across the full local repository history and all refs. Do not publish an unredacted report.
6. Confirm the old exposed credential is revoked, GitHub cached PR refs/forks are handled, and the Binance API key has withdrawals disabled.
7. Complete independent threat-model/security review, dependency/license notices, and research holdout/walk-forward validation before any production-trading claim.

## 8. Production Gate decision

**Production Gate remains closed.** No real-money order submission is authorized by this audit. A small balance or a warning message is not a substitute for Testnet lifecycle evidence, clean-machine acceptance, security review and a separate explicit release decision.

## 9. Verification against the 2026-12-19 execution brief (base `bda26f0`)

This section records what was checked in the repository at `bda26f0` against the
brief's Phase 0 and Phase 1 requirements. Statuses describe code on `main`. Nothing
here is evidence of exchange behaviour; that requires the Testnet gates in
[OPERATOR_VALIDATION_6_1_0.md](OPERATOR_VALIDATION_6_1_0.md).

### 9.1 Phase 0 — state of main and earlier PRs

| Item | Result |
| --- | --- |
| `main` | `bda26f0` (`docs: finalize 6.1.0 release audit and operator evidence (#106)`). `Python CI` and `Windows Portable Package` both completed successfully on this commit. |
| PR #95 | Closed without merge. Its open-order cap landed through #97 (merged). |
| PR #96 | Closed without merge. Direct Binance Production order and cancel guards landed through #102 (merged). |
| PR #98, #99 | Closed without merge. Their HTTP 429/5xx coverage is on `main` through #102. |
| PR #101, #103 | Closed without merge. Superseded by #102 and #104 (both merged). |
| cancel_order regression (no blind retry) | `tests/test_exchange_safety.py`: `test_generic_order_cancel_is_not_retried_after_ambiguous_timeout`, `test_order_cancellation_is_not_retried_after_http_error` (429/500/503), `test_binance_oco_cancellation_is_not_retried_after_http_error` (429/500/503). Job: `Python CI`, which runs `python -m pytest -q` on Python 3.10 and 3.11. |
| Production gate tests | `tests/test_production_execution_stays_gated.py` (blocked config, truthy `testnet` value, exact host and single-shot OCO create/cancel, no retry after an ambiguous response); `tests/test_gui_safety_policy.py`; `tests/test_exchange_safety.py::test_generic_binance_order_cancellation_refuses_direct_production_adapter_use`. Job: `Python CI`. |

### 9.2 Phase 1 — gap register

| Brief item | Status on `bda26f0` | Evidence | Remaining gap |
| --- | --- | --- | --- |
| 1.1 Window between entry fill and OCO | Implemented as a persisted intent plus recovery lock. The entry and OCO intents are persisted before any exchange mutation. An unverified OCO leaves protection unknown and blocks new entries. Atomic OCO cannot serve as the entry order, so the entry remains a separate order. | `trading/trader.py` (protection path and recovery); `tests/test_binance_lifecycle_integration.py::test_binance_entry_oco_persistence_and_restart_reconciliation`; `tests/test_trading_entry_protection.py`; `tests/test_safety_guards.py::test_restart_recovery_does_not_treat_inactive_oco_as_protected` | No automatic emergency market close. The brief allows manual operator action; see section 2. Crash at each step has not been exercised on Testnet. |
| 1.2 HTTP policy for reads and writes | Writes (order placement, cancel, OCO create and cancel) make one attempt. Tests cover 429, 500 and 503. Reads go through `CCXTClient._call`, which retries with linear backoff (`backoff × attempt`, default 1.0 s) and excludes fatal errors. | `trading/exchange_ccxt.py` (`_call`, `place_order`, `cancel_order`); `tests/test_exchange_safety.py` (HTTP error tests). | (a) 503 "Unknown error" is not distinguished from 503 "Service Unavailable". Every write failure is treated as unknown and locks the system. This is stricter than the brief and safe, but no automatic path exists for a definite failure. (b) Binance codes -2010, -2011 and -2022 are not mapped. The outcome is still treated as unknown. (c) Read backoff is linear with a 1 s base, not 200/400/800 ms. (d) No `Retry-After` handling was found in `trading/`. |
| 1.3 Non-atomic OCO outcomes | Partial child fills and missing or partial children are detected. The position is not marked protected, and the recovery lock stays active. | `tests/test_trading_entry_protection.py::test_oco_partial_child_fill_is_not_marked_fully_protected`; `tests/test_safety_guards.py::test_recovery_marks_partial_oco_child_fill_as_ambiguous_exposure` | No state named `PARTIAL_PROTECTION` exists. The behaviour is an unknown-protection lock. The three outcomes (full success, full failure, partial) are not in a single parametrized test. |

### 9.3 Open items carried into the protocol

- Gitleaks was not run for this section. It is not installed in the verification environment.
- Items (a) to (d) in 9.2 are not required for safety under the current conservative policy. They are required only if the operator wants automatic recovery from definite failures.
