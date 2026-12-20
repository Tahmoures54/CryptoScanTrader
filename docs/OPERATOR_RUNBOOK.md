# Operator runbook: credential remediation and Testnet evidence

This runbook covers actions that cannot be completed from source code alone.
It does not enable Production trading. Every item feeds an open gate in
[RELEASE_READINESS.md](RELEASE_READINESS.md).

Nothing here authorizes Production order placement. Do not bypass the
application's Production guards.

---

## 1. Historical credential remediation status (verify, do not assume)

The 6.1.0 release audit records that on 2026-12-19:

- The previously exposed credential was revoked and replaced.
- The historical `secrets/` path was removed from branches and tags by a
  coordinated history rewrite.
- GitHub cached pull-request refs/forks and the complete local history scan
  have **not** been independently confirmed clean.

The earlier `secrets/api_key.txt` was operator-confirmed to be a low-value
public API key, not an exchange credential. The old `status_key.key` and
`user_status.enc` were local premium/status material. Do not reuse any
historical credential or encryption key.

Required operator verification:

1. Confirm with the issuing provider that the previously exposed credential
   remains revoked/replaced. Review its access/usage history where available.
2. On a fresh clone of the current repository, inspect all reachable branches
   and tags and run Gitleaks across the complete reachable Git history:
   ```powershell
   gitleaks detect --source . --redact --report-format json --report-path gitleaks-redacted.json
   ```
3. Inspect the repository's pull-request refs, forks, tags, release assets,
   CI logs and cached copies for the old objects. A clean current tree alone
   is not sufficient.
4. If GitHub cached pull-request refs or forks still expose the old objects,
   contact GitHub Support for cache removal. Coordinate any further history
   rewrite with collaborators; do not run `git push --mirror --force`
   or rewrite shared history again without an explicit, reviewed plan.
5. Keep only the redacted scan report and a record of provider revocation,
   reviewed refs, date and operator. Never publish raw secret values.

A clean Gitleaks result on reachable refs does not prove GitHub's caches,
external forks or previously downloaded clones have been purged.

## 2. Provide exchange credentials safely

For the desktop app, prefer environment variables over the GUI:

- `CRYPTOSCAN_EXCHANGE_API_KEY`
- `CRYPTOSCAN_EXCHANGE_API_SECRET`

Environment-supplied values override the config file and are never written to
disk. Set them only in the shell or process that launches the app. Use a
dedicated Testnet key for every validation step below. Give trading keys no
withdrawal permission.

## 3. Testnet lifecycle validation (gate P0)

Run every scenario below against Binance Spot Testnet with a dedicated operator
account. Use the minimum practical quote size allowed by the exchange filters.

| # | Scenario | Pass condition |
|---|----------|----------------|
| 1 | Entry market/limit fill | Position recorded with the exact filled quantity and the actual commission |
| 2 | Partial entry fill | Stop protection is placed or the position is flagged; no unprotected exposure beyond the filled quantity |
| 3 | Native OCO placement | OCO list id stored; both legs visible on the exchange |
| 4 | Stop-loss trigger | Exit recorded; OCO sibling cancelled; balances reconciled |
| 5 | Take-profit trigger | Exit recorded; stop leg cancelled |
| 6 | Cancel during open OCO | Cancellation confirmed on exchange before local state changes |
| 7 | Cancel/replace race | Ambiguous result blocks new entries until reconciled |
| 8 | WebSocket disconnect while an order is open | Reconnect or recovery mode; no automatic entry |
| 9 | Process restart with an open position | Recovery restores state from exchange; no duplicate orders |
| 10 | Emergency stop | Persists across restart; reset refused while recovery is pending |
| 11 | Quote exposure check | Aggregate exposure matches exchange balances, locked amounts and fills across at least two symbols |
| 12 | Unknown order state | Blocks new entries; visible in the GUI; requires explicit operator acknowledgement |

### Evidence record

For each scenario keep a sanitized record. Do not include keys, account ids, or
raw balances.

```
Scenario:           <number and name>
Commit:             <exact git commit hash>
Date (UTC):         <timestamp>
Symbols:            <pairs>
Exchange order ids: <hashed or truncated>
Expected:           <from the table above>
Observed:           <what happened>
Result:             PASS | FAIL | BLOCKED
Reviewer:           <name, date>
```

A failing scenario blocks the gate. Do not re-run until the cause is understood
and recorded.

## 4. Independent review

Before any Production gate is reopened, a reviewer who did not write the code
must review:

- The evidence records from section 3.
- The changes to order state transitions, recovery, and exposure accounting.
- The credential handling changes (environment override, encrypted storage).

Record the reviewer, the reviewed commit, and the outcome in
RELEASE_READINESS.md.

## 5. Clean-machine validation (gate P1)

On a Windows machine without developer tools:

1. Install the exact release artifact and verify its SHA-256 against the value
   recorded in RELEASE_READINESS.md.
2. Start the application and confirm the Testnet and Production labels are
   correct.
3. Confirm that no Production order can be placed (the GUI and the trader both
   refuse).
4. Confirm that a config file from an earlier version migrates without losing
   settings.
5. Record logs location and confirm that no credentials appear in logs.

## What does not close a gate

- A green CI run.
- Mock-based tests.
- A successful read-only connection to Production.
- A connected User Data Stream.

These are necessary, not sufficient.
