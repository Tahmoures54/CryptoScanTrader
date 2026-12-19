# Changelog

All notable changes to CryptoScanTrader are recorded here. The version shown
by the application comes from `core/config.py` (`APP_VERSION`).

## 6.1.0 — Release candidate hardening (in progress)

### Added
- Binance Spot quote-exposure limits, authenticated User Data Stream monitoring,
  durable event journaling, and explicit operator recovery review.
- Additional fail-closed checks for exchange precision, market filters, and
  restart/reconciliation state.


### Final hardening and release evidence (2026-12-19)

- Original audit baseline: `634ac7e5c81e2c895d8d0e1a0d9d074a660e4d0d`.
- Audited code commit on `main`: `3bcf877040ec67832d687bacdcce1e12fa2e0a55`.
- Python CI passed on that exact commit: Python 3.10, Python 3.11 and full-suite jobs (workflow run `50525859415`).
- Windows Portable Package and frozen self-check passed on that exact commit ([workflow run and artifact](https://github.com/Tahmoures54/CryptoScanTrader/actions/runs/50525859432)).
- Windows artifact: `CryptoScanTrader-6.1.0-Windows-x64`; 86,290,504 bytes; artifact ID `17324639030`; SHA-256 `df33f77d0b3e383b0b7e1349a5bc0d899488cca847f107795ea2ac6d8c0f69ef`; expires 2027-01-18.
- The artifact is a CI portable ZIP, not a signed installer and not clean-machine acceptance evidence.
- Merged hardening: configurable open-order cap with two reserved OCO child slots, explicit Binance step-size checks, single-shot order/cancel/OCO mutations, 429/5xx regression coverage, direct Binance Production generic order/cancel guards, WebSocket-loss-during-OCO coverage, and redacted exchange diagnostics.
- Operator commands and pass criteria are in [docs/PREFLIGHT.md](docs/PREFLIGHT.md); full execution trace and remaining gaps are in [docs/RELEASE_AUDIT_6_1_0.md](docs/RELEASE_AUDIT_6_1_0.md).

### Status
- This is a release candidate workstream, not a production-trading release.
- Production order submission remains disabled.
- A complete external Binance Spot Testnet order/OCO/restart lifecycle and
  independent clean-machine verification are still required before publication.

### Changed (unreleased, 2026-12-19)
- Exchange API key and secret can be supplied through `CRYPTOSCAN_EXCHANGE_API_KEY`
  and `CRYPTOSCAN_EXCHANGE_API_SECRET`. These override the config file and are never
  written to disk.
- Test runs now store application data in a temporary directory instead of the
  operator's real application-data folder (`tests/conftest.py`).
- Added `docs/OPERATOR_RUNBOOK.md` and `docs/KNOWN_LIMITATIONS.md`.
- A credential that had been committed to the repository history was revoked and
  replaced. The `secrets/` path was removed from all branches and tags on
  2026-12-19 with a force push. Commit hashes from before that date no longer exist
  on the branches. Existing clones should be re-cloned or reset to `origin`.
  GitHub's cache for old pull-request refs is still pending purge.
- The application version remains 6.1.0. Publication is a separate decision.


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
