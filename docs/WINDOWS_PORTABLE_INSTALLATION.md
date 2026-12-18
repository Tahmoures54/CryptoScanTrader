# Windows portable installation

## Supported build target

The automated package targets Windows x64 and Python 3.11 at build time. Python is bundled by PyInstaller; end users do not need to install Python separately. The distribution is a portable folder packaged as a ZIP, not an MSI installer.

## Install and start

1. Download `CryptoScanTrader-6.0.2-Windows-x64.zip` from the matching GitHub Release.
2. Extract the complete ZIP to a writable folder (do not run the executable from inside the ZIP).
3. Start `CryptoScanTrader.exe`.
4. Keep the extracted folder intact; the `_internal` directory contains required runtime files.

Windows SmartScreen may show an unknown-publisher warning because this project does not currently provide a code-signing certificate. Verify the release source and checksum before running it.

## Data and credentials

Application state is stored locally under `%APPDATA%\CryptoScanner\`. The package must not contain a user's API key, local database, account state, cache, or trading history. Back up this directory before manually changing or removing local application data.

Use only public market data and the local Paper Trading simulator by default. Never enter a real-money exchange API key: live execution is intentionally blocked. Binance Spot Testnet checks require dedicated Testnet credentials and are documented separately in [Exchange operations](EXCHANGE_OPERATIONS.md).

## Commercial and trading limits

- Free market scanning remains unlimited.
- Premium checkout is disabled. Do not send USDT; no wallet payment instruction should be acted upon.
- Real-money trading is disabled.
- Testnet order/OCO/restart behavior has not been independently verified end-to-end.
- Backtesting and machine-learning outputs are experimental research tools, not evidence of profitability.

## Troubleshooting

- If Windows quarantines or blocks the executable, inspect Windows Security's protection history and verify the download came from the official repository Release. Do not disable security protections blindly.
- If the app fails to start, retain the extracted folder and report the Windows version plus any error details. Do not send API keys, passwords, or private account files.
- For a clean reinstall, close the app and replace the extracted application folder. This does not delete local state under `%APPDATA%\CryptoScanner\`.

## Build provenance

Each package includes `BUILD-DEPENDENCIES.txt`, captured from the actual Windows build environment, alongside the application documentation and license. The GitHub Actions workflow also retains the ZIP as a workflow artifact.
