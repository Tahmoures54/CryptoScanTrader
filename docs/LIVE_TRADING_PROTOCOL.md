# Live trading release protocol (staged, operator-driven)

This protocol is the only path to real-money trading for CryptoScanTrader. It is staged.
No stage may be skipped. Each stage ends with a gate that only the operator can pass.
The Production Gate in the application stays closed until Stage 5 records an explicit
operator decision.

Status and evidence for each gate live in
[RELEASE_AUDIT_6_1_0.md](RELEASE_AUDIT_6_1_0.md) and
[OPERATOR_VALIDATION_6_1_0.md](OPERATOR_VALIDATION_6_1_0.md).

## Principles

- Start only with an amount you can lose entirely.
- Never enable withdrawal permission on any API key used by the application.
- Keep caps very low until every earlier stage has passed.
- Do not treat an automated test pass as evidence of exchange behaviour.
- This is operational guidance, not financial advice.

## Stage 1: full Binance Spot Testnet (prerequisite)

Run every Testnet script in [PREFLIGHT.md](PREFLIGHT.md): read-only preflight, signed
WebSocket smoke and the bounded order/OCO smoke.

Run each operational scenario from the gap table in RELEASE_AUDIT_6_1_0.md:
partial fill; real stop-loss trigger; real take-profit trigger; manual cancel;
WebSocket disconnect and reconnect; restart with an open OCO; manual close; balance and
commission reconciliation.

Gate: every scenario passes, and sanitized evidence is recorded under the Evidence
record format in OPERATOR_VALIDATION_6_1_0.md.

## Stage 2: clean Windows install

- Install the exact 6.1.0 package on a clean Windows 10 or 11 profile.
- Verify the SHA-256 of the ZIP against the value recorded in the release audit.
- Check the self-check screen and the Testnet/Production labels.
- Check configuration migration, the location of stored keys, and that no credentials
  appear in logs.
- Restart with an open order and confirm recovery.

Gate: completed checklist, signed by the operator.

## Stage 3: security review

- Run Gitleaks on the full local clone, every branch, every tag and the complete history.
  Publish only the redacted report.
- Confirm that withdrawal permission is disabled on the Binance API key.
- Confirm the revoked credential is not in use anywhere.
- Obtain an independent security review of the order, OCO and recovery paths.

Gate: redacted report and written operator approval.

## Stage 4: gradual release with very small capital

Proceed only after Stages 1 to 3 pass. Move to the next step only after the previous
step's report has been reviewed.

1. **4.1 Minimum-risk round trip.** One order at the exchange's minimum quantity, with
   `max_order_quote` set to about 5 to 10 USD. OCO must be active. Prove the full flow:
   entry, OCO, manual cancel, close.
2. **4.2 Full stop-loss cycle** at minimum quantity.
3. **4.3 Full take-profit cycle** at minimum quantity.
4. **4.4 Internet or WebSocket cut during an open OCO** at minimum quantity.
5. **4.5 Restart with an open OCO.** Confirm correct recovery.
6. **4.6 Gradual increase.** Double the caps at most once per step, with at least 24
   hours between steps and a review of the report before each increase.

### Circuit breaker

If any of the following occurs at any step, stop immediately. Re-enable the Production
Gate only through a new operator decision.

- An order without protection (no OCO) remains open for more than 30 seconds.
- An UNKNOWN response is not resolved by later verification.
- Any PARTIAL_PROTECTION or unknown-protection lock.
- Any credential appears in a log.
- Any unexpected difference in balance or commission reconciliation.

## Stage 5: operator decision

After Stage 4 passes, the operator reviews the reports and logs, redacted, and decides
whether to raise the caps or keep them fixed. The decision is recorded in section 8
("Production Gate decision") of RELEASE_AUDIT_6_1_0.md with the operator's name, date
and the commit hash. The decision is the operator's, not the application's.

## Known limitations that stay in force

- If an entry is confirmed and its OCO cannot be verified, the lock does not protect the
  existing asset. The operator must reconcile or close the exposure manually.
- Protection is not guaranteed during a market gap, outage or exchange halt.
- Partial OCO outcomes are treated as unknown, not as protected.
