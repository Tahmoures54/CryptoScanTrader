# Release and production readiness

## Current decision

**Not ready for production real-money trading.**

The project has a working desktop application structure, a growing regression suite, a paper-trading simulator, historical research tools, and Binance Spot Testnet-specific integration code. Those are meaningful engineering foundations, but they do not establish production readiness.

## Current status by area

| Area | Current assessment | Evidence / remaining boundary |
| --- | --- | --- |
| Desktop application | Implemented | Tkinter entry point is `main.py`; Windows is the primary target |
| CI and regression tests | Automated | Python 3.10/3.11 matrix and full suite; exchange behavior is mocked |
| Paper trading | Implemented | Local simulator supports persisted state and fee-aware accounting; local files remain user-controlled |
| Backtesting | Research capability | Fees/slippage and walk-forward utilities exist; market impact, order-book depth, and intrabar paths remain limited |
| Machine learning | Experimental | Source-aware opportunity learning and shadow outputs; data quality and out-of-sample performance still require ongoing validation |
| Binance Spot Testnet | Partially implemented | Read-only REST and signed WebSocket smoke scripts; full external order/OCO lifecycle not verified |
| Real-money execution | Blocked | Must remain disabled |
| Security | Incomplete for production | No independent security audit or complete secret-history remediation evidence |
| Premium/payment | Blocked / fail-closed | Desktop activation and checkout are disabled; no central ledger or signed entitlement service is deployed |
| Licensing and release packaging | Incomplete | No license grant or verified release/installer process established by this audit |

## Blocking gates before a production-trading claim

### P0: Exchange lifecycle verification

Run and independently review a controlled Binance Spot Testnet end-to-end test covering entry, native OCO, stop/target exits, partial fills, cancellation races, reconnects, restart recovery, order reconciliation, and actual commission accounting. Record the exact commit, sanitized evidence, and test outcome. Mock tests and read-only smoke checks are not substitutes.

### P0: Security and secrets

Confirm that all previously exposed credentials have been revoked or rotated. Review Git history and all active branches/tags for secrets. Complete a threat model and independent review of authentication, encryption, local state integrity, update distribution, and exchange permissions.


### P0: Premium subscription ledger

- Deploy a central account/entitlement service backed by a transactional database; the desktop client must not activate from a public block-explorer response or local file.
- Validate the actual successful USDT TRC20 Transfer event server-side, including chain/network, token contract, recipient, exact base-unit amount/decimals, transaction success and confirmation.
- Enforce a database-level unique constraint on transaction hash and atomically create the payment record plus entitlement. Prove concurrent replay produces one grant only.
- Issue signed, expiring entitlements; pin the verification public key in the client. Never ship the signing private key or database credentials.
- Add account recovery/device transfer, revocation, key rotation, refund/chargeback/manual-review handling, rate limits, audit events, privacy/retention and operational monitoring.
- Run integration tests against a controlled test ledger and independently validate real TronScan response compatibility before accepting customer funds.
- Keep checkout disabled until all above gates are deployed and verified. A local replay list or encrypted local state does not close this gate.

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
- Publish a clear license before distributing the software as open source or under a third-party license.
- Complete user-facing documentation and remove unsupported marketing or performance claims.

## License and distribution

The current root README states that no license grant is included. Do not assume that public visibility on GitHub grants permission to reuse, modify, or redistribute the code. The repository owner must choose and add an appropriate license before claiming an open-source release. This document does not select a license on the owner's behalf.

## Release checklist

- [ ] P0 Testnet order/OCO lifecycle completed and reviewed.
- [ ] P0 Previously exposed credentials rotated; Git-history review completed.
- [ ] P1 Independent security review and threat model completed.
- [ ] P1 Research validation and untouched holdout completed.
- [ ] P1 Installer/package tested on a clean Windows environment.
- [ ] P1 Data migration, backup, rollback, and recovery documented.
- [ ] License and third-party notices reviewed.
- [ ] User guide, changelog, and known limitations reviewed.
- [ ] No production trading capability enabled without a separate explicit safety review.

A green CI run is necessary for code changes but is not sufficient to close any of the production gates above.
