# Operator runbook: credential remediation and Testnet evidence

This runbook is for the operator. It covers the steps that cannot be completed
from source code alone. It does not enable production trading. Every item here
feeds one of the open gates in [RELEASE_READINESS.md](RELEASE_READINESS.md).

Nothing in this document should be run against a production account unless the
production gate has been explicitly reopened after independent review.

---

## 1. Rotate exposed credentials (blocking, do first)

The initial commit `916389d` contained a `secrets/` directory with:

- `secrets/api_key.txt`: a plaintext 36-character API key. The issuing provider
  has not been verified; confirm whether it is a market-data key or an exchange key.
- `secrets/status_key.key`: the Fernet key that encrypts `user_status.enc`.
- `secrets/user_status.enc`: encrypted local status data encrypted with that key.

Commit `cded673` removed the files from the tip of `main`, but the content is
still in the history of this public repository.

Steps:

1. Identify the provider that issued `api_key.txt`. Check the key format and the
   provider's dashboard. Do not paste the key into tickets, chats, or logs.
2. Revoke the key at the provider and issue a new one. Store the new key outside
   the repository.
3. Review the provider's usage and access logs for the period the key was public.
   Record any anomalous use.
4. Regenerate `status_key.key` only if the premium/status feature is re-enabled.
   Old `user_status.enc` data is not needed for the current release.
5. Record the completed rotation (date, provider, operator) in the release notes,
   without the key value.

Do not treat deletion from the tip as remediation.

## 2. Decide on history rewriting (after rotation)

Rotation is the real fix. History rewriting only reduces future exposure through
clones and search indexes. It has side effects:

- Every commit SHA changes. Tags, PR references, and the commit hashes recorded
  in release evidence (for example `fc61967` and `93ea19f`) become stale.
- Forks, cached clones, and GitHub's own caches keep the old objects until GitHub
  garbage-collects them or support is contacted.
- Collaborators must re-clone.

If you decide to rewrite, do it on a mirror first and verify:

```bash
git clone --mirror https://github.com/Tahmoures54/CryptoScanTrader.git audit-mirror.git
cd audit-mirror.git
git filter-repo --path secrets --invert-paths --force
git log --all --oneline -- secrets   # must print nothing
```

Only after verifying the mirror, and after agreeing the coordination plan, push
with `git push --mirror --force` and contact GitHub support to purge cached
objects. Record the new HEAD commit in RELEASE_READINESS.md.

## 3. Provide exchange credentials safely

For the desktop app, prefer environment variables over the GUI:

- `CRYPTOSCAN_EXCHANGE_API_KEY`
- `CRYPTOSCAN_EXCHANGE_API_SECRET`

Environment-supplied values override the config file and are never written to
disk. Set them only in the shell or process that launches the app. Use a Testnet
key for every validation step below. Give trading keys no withdrawal permission.

## 4. Testnet lifecycle validation (gate P0)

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
Scenario:          <number and name>
Commit:            <exact git commit hash>
Date (UTC):        <timestamp>
Symbols:           <pairs>
Exchange order ids: <hashed or truncated>
Expected:          <from the table above>
Observed:          <what happened>
Result:            PASS | FAIL | BLOCKED
Reviewer:          <name, date>
```

A failing scenario blocks the gate. Do not re-run until the cause is understood
and recorded.

## 5. Independent review

Before any production gate is reopened, a reviewer who did not write the code
must review:

- The evidence records from section 4.
- The changes to order state transitions, recovery, and exposure accounting.
- The credential handling changes (environment override, encrypted storage).

Record the reviewer, the reviewed commit, and the outcome in RELEASE_READINESS.md.

## 6. Clean-machine validation (gate P1)

On a Windows machine without developer tools:

1. Install the exact release artifact and verify its SHA-256 against the value
   recorded in RELEASE_READINESS.md.
2. Start the application and confirm the Testnet and Production labels are
   correct.
3. Confirm that no production order can be placed (the GUI and the trader both
   refuse).
4. Confirm that a config file from an earlier version migrates without losing
   settings.
5. Record logs location and confirm that no credentials appear in logs.

## What does not close a gate

- A green CI run.
- Mock-based tests.
- A successful read-only connection to production.
- A connected User Data Stream.

These are necessary, not sufficient.
