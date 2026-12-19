# Changelog

All notable changes to CryptoScanTrader are recorded here. The version shown
by the application comes from `core/config.py` (`APP_VERSION`).

## 6.1.0 — Release candidate hardening (in progress)

### Added
- Binance Spot quote-exposure limits, authenticated User Data Stream monitoring,
  durable event journaling, and explicit operator recovery review.
- Additional fail-closed checks for exchange precision, market filters, and
  restart/reconciliation state.

### Status
- This is a release candidate workstream, not a production-trading release.
- Production order submission remains disabled.
- A complete external Binance Spot Testnet order/OCO/restart lifecycle and
  independent clean-machine verification are still required before publication.


## 6.0.1 — Release-hygiene pass

### Fixed
- The bot panel's **Run Backtest** button no longer displays placeholder
  results. It now runs the research engine on public Binance OHLCV candles and
  shows the computed metrics, or the error if the run fails.
- The Premium window no longer advertises instant activation or USDT payment.
  Checkout remains disabled.
- Removed the superseded `tests/tests.py` legacy file, which tested APIs that
  no longer exist and was not run by CI.
- The GUI module docstring no longer carries a conflicting version number.

### Added
- MIT `LICENSE`.

### Changed
- CI step renamed from "legacy suite" to "complete test suite".

### Known limitations
- Live exchange trading is blocked in code. Only Binance Spot Testnet is
  available for exchange integration, and its order/OCO lifecycle is not yet
  independently verified.
- Premium checkout is disabled. Local plan and trial state is stored on the
  user's machine and can be modified there, so it is not an authoritative
  entitlement. See `docs/SECURITY.md`.
- Backtests use completed public candles and a simplified fill model. They do
  not model order-book depth, market impact, or partial fills.
- Continuous integration covers Python 3.10 and 3.11 only.


## 6.0.2 — Source release (2026-12-18)

### Added
- Explicit fixed-notional and risk-percent position sizing controls in Bot Settings.
- Regression coverage for Binance Spot Testnet static OCO stop/target consistency.

### Changed
- Free market scanning remains unlimited; Premium messaging now focuses on implemented bot access and workspace features.
- Local break-even and trailing-stop changes are suspended while a confirmed static Binance OCO is active, preventing local/exchange stop levels from drifting apart.
- Application version advanced to 6.0.2.

### Safety and release scope
- Premium checkout is disabled in this release. Do not send USDT; payment activation will return only after the payment path is independently verified.
- Use the local paper-trading simulator as the recommended mode.
- Binance integration is restricted to Spot Testnet; external order/OCO/restart lifecycle is not fully verified.
- Real-money trading remains blocked. This is not a production-trading release.
- CI tests are automated regression checks and do not prove exchange execution or profitability.
- Distribution is source-only; no signed Windows installer or executable is provided.
