# Known limitations (6.1.0 experimental preview)

This list describes what the software does not do or does not guarantee. It applies
to any experimental build of CryptoScanTrader. It is not a production-trading release.

## Trading

- **Real-money execution is blocked.** The GUI and `trading/trader.py` both refuse
  any exchange configuration that is not Binance Spot Testnet or the local simulator.
- **Binance Spot Testnet lifecycle is not independently verified.** Entry, partial
  fills, native OCO, cancel/replace, reconnects and restarts have not been run against
  the exchange by an operator and reviewed. Automated tests use mocks.
- **Exposure accounting is not reconciled against live Testnet balances** across
  multiple symbols, locked amounts and commissions.
- **Emergency-stop persistence and reset refusal during recovery** are covered by
  unit tests only.
- **Only Binance Spot is supported for exchange integration.** Other exchanges are
  limited to scanning or simulation.
- **Spot only.** Futures are not supported.

## Analysis and research

- **Scores and signals are analytical inputs,** not trade instructions or forecasts.
- **Backtests** use completed public candles and a simplified fill model. They do not
  model order-book depth, market impact, intrabar price paths or partial fills.
- **No holdout validation has been completed.** Walk-forward and parameter-sensitivity
  results across several symbols and market regimes are not yet available.
- **Historical results do not predict future returns.** No feature guarantees profit.
- **Machine-learning outputs are experimental.** Their out-of-sample performance is
  unverified.

## Security and data

- **Local encryption is not tamper-proof.** The encryption key (`status_key.key`) is
  stored in the same application-data folder as the data it protects. Anyone with
  access to that user account can read the data. See `docs/SECURITY.md`.
- **Exchange keys can be supplied through environment variables**
  (`CRYPTOSCAN_EXCHANGE_API_KEY`, `CRYPTOSCAN_EXCHANGE_API_SECRET`). Prefer this for any
  account you use.
- **No independent security review** has been completed.
- **Local state is not authoritative.** Trial, plan and simulator state live on the
  user's machine and can be modified there.

## Premium and payments

- **Premium checkout is disabled.** Do not send USDT. The verification code exists but
  has not been independently reviewed.

## Packaging and platform

- **Windows is the primary target.** The Windows portable package has been built in CI,
  but it has not been verified on a clean machine.
- **No signed installer** is provided.
- **Upgrade, migration and rollback procedures** for user data are not yet documented.
- **CI covers Python 3.10 and 3.11 only.** CI checks do not prove exchange behaviour.

## Documentation

- **Some user documentation predates the 6.1.0 hardening work** and is being revised.
  `docs/RELEASE_READINESS.md` is the authoritative status document.
