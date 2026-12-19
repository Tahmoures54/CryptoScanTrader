# Release and production readiness

## Current decision

**Suitable only as an experimental desktop scanner/research tool with local paper trading. Not ready for production real-money trading or exchange order execution.**

The project has a working desktop application structure, a growing regression suite, a paper-trading simulator, historical research tools, and Binance Spot Testnet-specific integration code. Those are meaningful engineering foundations, but they do not establish production readiness.

## Current status by area

| Area | Current assessment | Evidence / remaining boundary |
| --- | --- | --- |
| Desktop application | Implemented | Tkinter entry point is `main.py`; Windows is the primary target |
| CI and regression tests | Automated | Python 3.10/3.11 matrix and full suite; exchange behavior is mocked; latest main CI evidence is recorded below |
| Paper trading | Implemented | Local simulator supports persisted state and fee-aware accounting; local files remain user-controlled |
| Backtesting | Research capability | Fees/slippage and walk-forward utilities exist; market impact, order-book depth, and intrabar paths remain limited |
| Machine learning | Experimental | Source-aware opportunity learning and shadow outputs; data quality and out-of-sample performance still require ongoing validation |
| Binance Spot Testnet | Partially implemented | Read-only REST, signed WebSocket, bounded order/OCO smoke scripts and mock lifecycle tests; full external order/OCO/restart lifecycle not verified |
| Real-money execution | Blocked | Must remain disabled |
| Security | Incomplete for production | No independent security audit or complete secret-history remediation evidence |
| Premium/payment | Disabled in this source release | Payment UI and activation are disabled pending independent verification of wallet, contract, transaction parsing, and user-facing activation |
| Licensing and release packaging | MIT license and CI portable ZIP build implemented | No signed installer; clean-machine validation and third-party notices remain open |

## Blocking gates before a production-trading claim

### P0: Exchange lifecycle verification

Run and independently review a controlled Binance Spot Testnet end-to-end test covering entry, native OCO, stop/target exits, partial fills, cancellation races, reconnects, restart recovery, order reconciliation, and actual commission accounting. Record the exact commit, sanitized evidence, and test outcome. Mock tests and read-only smoke checks are not substitutes.

### P0: Security and secrets

Confirm that all previously exposed credentials have been revoked or rotated. Review Git history and all active branches/tags for secrets. Complete a threat model and independent review of authentication, encryption, local state integrity, update distribution, and exchange permissions.


### P0: Premium subscription integrity (deferred)

Premium checkout remains disabled in this source release. Do not accept funds until the complete transaction-verification and activation path has been independently reviewed.

- Validate a confirmed successful USDT TRC20 Transfer event, configured token contract, recipient, exact six-decimal plan amount, transaction hash, and payment age.
- Persist the transaction hash and entitlement together under a cross-process lock; reject replay on the same installation.
- Keep the limitation explicit: local encryption and replay protection deter casual misuse but can be bypassed by modifying or resetting the client.
- No paid server or central ledger is required for the current low-cost operating model. Revisit central verification only if fraud or revenue exposure justifies recurring costs.

### P1: Trading correctness and observability

- Verify all order-state transitions and recovery paths against external Testnet behavior.
- Ensure all unresolved states fail closed and are visible to the operator.
- Validate fees, partial fills, precision, minimum notional, and exchange filters.
- Add sanitized, structured audit events sufficient to reconstruct decisions and order state.

### P1: Research validity

- Preserve a final chronological holdout set that is never used for tuning.
- Run walk-forward and parameter-sensitivity analysis across multiple symbols and market regimes.
- Compare with buy-and-hold and no-trade baselines.
- Include spread, liquidity, adverse slippage, fees, and realistic fill assumptions.
- Report sample size and uncertainty; do not market historical results as expected returns.

### P1: Product and release operations

- Define a supported Python/Windows matrix and reproducible dependency lock strategy.
- Build and test a distributable package/installer, including clean-machine installation and upgrade/uninstall paths.
- Define versioning, changelog, rollback, crash-log handling, and user-data migration policies.
- Complete user-facing documentation and remove unsupported marketing or performance claims.

## License and distribution

The repository is licensed under the MIT License (see `LICENSE`). The owner selected this license. Review the copyright holder line before distribution.

## Release checklist

- [x] Premium checkout disabled in this source release; no funds should be sent.
- [ ] P0 Testnet order/OCO lifecycle completed and reviewed.
- [x] Previously exposed credential revoked/rotated and `secrets/` path removed from branches/tags; GitHub cached pull-request refs/forks purge still pending.
- [ ] Full Gitleaks scan across the complete local clone, every reachable branch/tag and Git history.
- [ ] P1 Independent security review and threat model completed.
- [ ] P1 Research validation and untouched holdout completed.
- [ ] P1 Portable ZIP tested on a clean Windows environment; no signed installer is produced by this workflow.
- [ ] P1 Data migration, backup, rollback, and recovery documented.
- [x] License added (MIT); third-party notices still to be reviewed.
- [ ] User guide, changelog, and known limitations reviewed.
- [ ] No production trading capability enabled without a separate explicit safety review.

A green CI run is necessary for code changes but is not sufficient to close any of the production gates above.


## 6.1.0 release-hardening workstream

The initial 6.1.0 hardening branch was squash-merged into `main` as
`ccc3d9c10c2804f50bd01f1caa0aa5efad48fa49`. A follow-up validation branch,
`hardening/6.1.0-validation-gates`, contains additional regression coverage
and operator procedures. This is still a release-candidate validation effort,
not authorization for real-money trading.

### Implemented in this workstream so far

- [x] Fail closed when Binance amount/price precision cannot be applied.
- [x] Validate Binance Spot amount, market-lot, step-size and notional filters before submission.
- [x] Add configurable per-order and aggregate quote-exposure ceilings.
- [x] Add a separate configurable open-order cap and reserve two slots for native OCO child orders before a new Binance Spot entry.
- [x] Enforce per-order exposure, aggregate tracked exposure and free quote balance at the Binance entry boundary.
- [x] Add regression coverage for precision failures, market filters, exposure caps and insufficient free balance.

### Remaining release gates

- [x] Integrate the signed Binance Spot User Data Stream transport into the trader lifecycle for Testnet and the currently blocked Production configuration; events remain evidence only.
- [x] Add authenticated connection timestamps, disconnect locks, durable journal checkpoints and an explicit audited recovery acknowledgement path.
- [x] Add a monitor-only recovery stream action and operator acknowledgement controls to the GUI.
- [x] Add REST recovery inspection of orders, OCO lists, fills, balances and external/manual activity; unknown and partial-fill states remain blocking.
- [x] Add separate exact-host-guarded Binance Spot Production OCO create/cancel adapter methods and environment-specific Trader routing; Production remains blocked by config/GUI policy.
- [ ] Complete Testnet end-to-end entry, partial-fill, OCO, cancel/replace, reconnect and restart scenarios using a dedicated operator account; capture sanitized evidence.
- [ ] Prove that every unknown/ambiguous order state blocks new entries and that no automatic restart or reconnect clears recovery.
- [ ] Independently verify quote exposure accounting for all pending orders, partial fills, locked balances, commissions and multiple symbols against live Testnet responses.
- [ ] Audit stop-loss protection after partial entry fills and every OCO child state transition.
- [ ] Verify emergency-stop behavior, persistence, reset authorization and close-only behavior under failures.
- [x] Add GUI visibility and explicit operator recovery actions; Production order execution remains visibly blocked.
- [ ] Complete clean-machine GUI review, including explicit Testnet/Production labels and no accidental environment switching.
- [x] Run the full Python CI matrix and Windows portable-package build from the current code commit; exact evidence is recorded in the changelog and operator validation record.
- [ ] Verify clean-machine startup, configuration migration, logs, local state files, credential handling and package hash.
- [ ] Complete full local Gitleaks history scan, GitHub cached-ref purge confirmation, and independent review of security-sensitive changes.

### Production activation policy

Production order submission remains disabled throughout this workstream. A green
CI run, a successful read-only Production connection, or a connected User Data
Stream is not evidence that real-money order execution is safe. Production may
only be considered after the Testnet lifecycle evidence and all P0 gates above
have been independently reviewed. The eventual first live pilot must use an
operator-controlled account, minimum practical exposure, a restricted API key
with withdrawals disabled, and an explicit manual activation step.


## Post-merge five-gate validation status

The five operator gates and exact evidence requirements are documented in
[OPERATOR_VALIDATION_6_1_0.md](OPERATOR_VALIDATION_6_1_0.md), with executable
commands in [PREFLIGHT.md](PREFLIGHT.md) and the detailed audit in
[RELEASE_AUDIT_6_1_0.md](RELEASE_AUDIT_6_1_0.md).

- [x] Python CI on audited code commit `3bcf877040ec67832d687bacdcce1e12fa2e0a55`: Python 3.10, Python 3.11 and full-suite jobs passed (workflow run `50525859415`).
- [x] Windows portable package build and frozen self-check passed on the same code commit (workflow run `50525859432`).
- [x] Artifact: `CryptoScanTrader-6.1.0-Windows-x64`, 86,290,504 bytes; artifact ID `17324639030`; SHA-256 `df33f77d0b3e383b0b7e1349a5bc0d899488cca847f107795ea2ac6d8c0f69ef`; expires 2027-01-18.
- [ ] External Binance Spot Testnet order/OCO/partial-fill/cancel/reconnect/restart lifecycle executed by an operator and reviewed.
- [ ] Exposure accounting independently compared with Testnet balances, locked amounts, fills and commissions across multiple symbols.
- [ ] Emergency-stop persistence, reset refusal during recovery, and close-only behavior verified in a controlled Testnet session.
- [ ] Clean Windows machine startup, GUI labels, legacy configuration migration, logs and user-data paths verified.
- [x] Previously exposed credential revoked/replaced and `secrets/` path removed from branches/tags by history rewrite.
- [ ] Full Gitleaks scan across the complete local clone, every reachable ref and Git history.
- [ ] Confirm GitHub cached pull-request refs/forks containing historical secret objects have been purged.

**History note (2026-12-19):** the `secrets/` directory added in `916389d`
was removed from branches and tags by history rewrite. The exposed credential
was revoked and replaced. This source-level history note does not prove that
GitHub cached pull-request refs, forks, downloaded clones or every historical
object are clean; the full local Gitleaks scan and cache-purge confirmation
remain open. Do not reuse the exposed credential.

The emergency-stop reset path fails closed if its cleared state cannot be
persisted: the stop is restored in memory and exchange recovery is required.
Regression tests cover successful persistence, failed reset persistence and
refusal to reset during recovery. Additional tests cover pending-entry aggregate
exposure and fee-reserve calculations.

**Release decision:** do not publish 6.1.0 as production-trading software and do
not enable Binance Production orders until every unchecked P0 item above has
operator evidence and independent review. CI and the Windows portable artifact
are verified for the audited code commit, but clean-machine validation and all
external operator gates remain open.
