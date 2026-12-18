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

Premium checkout uses a local desktop ledger to avoid recurring server costs. The client queries TronScan's public transaction-info endpoint and accepts only a confirmed, successful TRC20 Transfer event matching the configured USDT contract, recipient wallet, exact plan amount (six decimals), transaction hash, and payment-age limit. Only a parsed transfer event with a success status is accepted; decoded call parameters and HTTP success alone are not payment evidence.

Transaction hashes and entitlements are recorded in the encrypted, device-bound local status file and rechecked under a cross-process lock before activation. This prevents accidental reuse on the same installation and handles simultaneous local app instances. It is not strong anti-fraud protection: a determined user can patch the application, alter local files, reset the installation, or reuse a payment on another device. Do not describe this mode as a central ledger, signed license, or tamper-proof control.

Before accepting payments, independently verify the configured wallet address, TRON network, USDT contract, and displayed plan prices. Keep transaction receipts. A future central service can replace this local mode if fraud or revenue exposure justifies its operating cost.
