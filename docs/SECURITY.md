# Security and credential handling

## Security posture

CryptoScanTrader is experimental software and has not been represented as independently security-certified or production-hardened. CI tests and local encryption utilities do not replace a threat model, independent review, secure update process, or operational controls.

## Credentials

- Use dedicated Binance Spot Testnet keys for sandbox checks.
- Keep API keys and secrets in local environment variables or an appropriate local secret store.
- Do not commit credentials, account configuration, database files, logs containing private data, or market/trade snapshots.
- Do not use production API keys in the Testnet scripts.
- Apply least privilege at the provider. Do not grant withdrawal permissions to trading credentials.
- Rotate credentials immediately if they may have been exposed.

The current Testnet scripts read `CRYPTOSCAN_BINANCE_TESTNET_API_KEY` and `CRYPTOSCAN_BINANCE_TESTNET_API_SECRET`. Do not place their values in source code or CI logs.

## If a secret was committed

Deleting a secret from the latest branch does not remove it from Git history, forks, caches, or downloaded clones.

1. Revoke or rotate the exposed credential at the provider first.
2. Review provider access logs and permissions.
3. Identify affected commits, branches, tags, releases, and forks.
4. Decide whether history rewriting is required and coordinate it with collaborators.
5. Do not reuse the exposed credential even if the file was removed.

History rewriting is not performed automatically by this documentation change.

## Local data

Application state and databases may contain account identifiers, trading activity, or other sensitive information. Keep runtime data in the user-specific application-data location, restrict access to the operating-system account, and avoid sharing raw databases or logs publicly.

Local state files are not a substitute for a trusted server-side ledger or tamper-resistant audit system. Treat local account, premium, and trading state as untrusted if an attacker can modify the machine or files.

## Trading safety

- Real-money execution is blocked in the current code.
- Do not bypass safety guards or redirect Testnet operations to production endpoints.
- Ambiguous order outcomes require reconciliation; never retry blindly.
- A missing fee or uncertain fill must not be silently treated as a confirmed zero-cost execution.
- A green CI run is not proof of secure exchange operation.

## Reporting

Before publishing a security report, remove API keys, account identifiers, local paths, private database content, and any personal information from logs and screenshots. Share a minimal reproducible description and affected commit references.

## Premium subscriptions: fail-closed status

The desktop application is not an authoritative subscription system. Local encryption, a device ID, and a per-device list of transaction hashes cannot prevent a user with control of the machine from patching the application or its state. The desktop client therefore does not grant Premium from a TronScan lookup or a locally stored plan field. The Premium purchase controls are intentionally disabled; users must not send USDT while this gate is in place.

A production subscription service must own the complete transaction boundary: authenticate/identify the account, fetch and independently validate the TRC20 Transfer event, verify the configured USDT contract, recipient, exact integer token amount and decimals, successful execution and confirmation, then insert the transaction hash under a database UNIQUE constraint and create/extend the entitlement in the same database transaction. Concurrent submissions of the same hash must yield exactly one entitlement. The service must return a short-lived or refreshable signed entitlement; the desktop client must verify it with a pinned public key and fail closed on missing, expired, malformed, revoked, or unverifiable licenses. The signing private key and database credentials must never ship in the desktop app.

The central service is not deployed or configured by this repository change. Do not re-enable checkout until its database, authentication/device-binding policy, signing-key rotation, abuse/rate limits, privacy/retention policy, monitoring, backups, and end-to-end payment tests are operational.
