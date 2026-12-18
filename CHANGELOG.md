# Changelog

All notable changes to CryptoScanTrader are recorded here. The version shown
by the application comes from `core/config.py` (`APP_VERSION`).

## 6.0.1 — Release-hygiene pass (unreleased)

### Fixed
- The bot panel's **Run Backtest** button no longer displays placeholder
  results. It now runs the research engine on public Binance OHLCV candles and
  shows the computed metrics, or the error if the run fails.
- The Premium window no longer advertises instant activation or USDT payment.
  Checkout remains disabled.
- Removed the superseded `tests/tests.py` legacy file, which tested APIs that
  no longer exist and was not run by CI.
- The GUI module docstring no longer carries a conflicting version number.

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
- No license is included yet. See `docs/RELEASE_READINESS.md`.
