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

## Premium subscriptions: local best-effort mode

Premium checkout currently uses a local desktop ledger to avoid recurring server costs. The client queries the public TronScan transaction-info endpoint and accepts only a confirmed, successful TRC20 Transfer event matching the configured USDT contract, recipient wallet, exact plan amount (six decimals), transaction hash, and age limit. Transaction hashes are recorded in the encrypted, device-bound local status file and checked again under a cross-process lock before an entitlement is extended.

This reduces accidental duplicate claims and rejects common invalid-payment attempts. It is not strong anti-fraud protection: the application, embedded integrity constants, local encryption key derivation, and local ledger are under the customer's control. A determined user can patch the client, alter local state, or reset the installation. Do not describe local encryption or device binding as a central ledger, signed license, or tamper-proof control. The business explicitly accepts this limited residual risk while avoiding paid hosting.

Never ask a customer to send funds if the configured wallet, token contract, network, or plan price has not been independently checked. Do not treat a successful HTTP response alone as payment proof. Keep the transaction event validation and local replay checks enabled. A future central service can replace this mode without changing the user-facing payment workflow.
