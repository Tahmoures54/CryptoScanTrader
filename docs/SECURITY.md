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

The desktop application can also take the exchange key and secret from `CRYPTOSCAN_EXCHANGE_API_KEY` and `CRYPTOSCAN_EXCHANGE_API_SECRET`. When these variables are set they override the values in the local config file, and `save_config` never writes them to disk. Without them, keys entered in the GUI are stored encrypted, but the encryption key (`status_key.key`) sits next to the config file in the same application-data directory. Treat that as protection against casual reading, not against another process running as the same user. Prefer the environment variables for any account you care about.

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

## Premium subscriptions: disabled in this release

Premium payment activation is disabled in the 6.0.2 source release. The codebase contains a local TRC20 verification path, but the payment screen must not accept or solicit funds until wallet ownership, the TRON network, USDT contract, displayed plan prices, transaction parsing, replay behavior, and user-facing activation have been independently verified. Do not send USDT in this release.

If local best-effort activation is re-enabled later, it must be described accurately: device-local encryption and replay checks can deter accidental reuse but cannot prevent a determined user from patching the client, altering local files, resetting the installation, or reusing a payment on another device. It is not a central ledger or tamper-proof entitlement.
