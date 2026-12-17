"""Read-only Binance Spot Testnet connectivity preflight.

This utility never submits, cancels, or modifies orders. It verifies the
configured API host before making authenticated read-only requests.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Iterable
from urllib.parse import urlparse

from trading.exchange_ccxt import CCXTClient


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _strings(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _strings(nested)


def has_binance_spot_testnet_api_url(urls: Any) -> bool:
    """Return true only when a configured API URL is on Binance Spot Testnet."""
    api_urls = urls.get("api") if isinstance(urls, dict) else None
    return any(
        (urlparse(candidate).hostname or "").lower() == "testnet.binance.vision"
        for candidate in _strings(api_urls)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acknowledge-testnet",
        action="store_true",
        help="Confirm that this read-only check may contact Binance Spot Testnet.",
    )
    args = parser.parse_args()
    if not args.acknowledge_testnet:
        parser.error("Pass --acknowledge-testnet to confirm the Testnet-only check.")

    api_key = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_KEY", "").strip()
    api_secret = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print(
            "Missing CRYPTOSCAN_BINANCE_TESTNET_API_KEY or "
            "CRYPTOSCAN_BINANCE_TESTNET_API_SECRET.",
            file=sys.stderr,
        )
        return 2

    client = None
    try:
        client = CCXTClient(
            exchange_id="binance",
            api_key=api_key,
            api_secret=api_secret,
            testnet=True,
            futures=False,
        )
        # Check the resolved CCXT URLs before any authenticated request. This
        # deliberately does not rely only on a user-supplied testnet flag.
        if not client.testnet or not has_binance_spot_testnet_api_url(client.exchange.urls):
            raise RuntimeError(
                "Configured API host is not exactly testnet.binance.vision; "
                "refusing authenticated requests."
            )

        server_time = client.get_server_time()
        balances = client.get_balances()
        print("PASS: Binance Spot Testnet API host verified.")
        print(f"PASS: authenticated read-only balance request succeeded ({len(balances)} assets).")
        print(f"PASS: exchange server time received ({server_time}).")
        print("Safety: no orders were submitted, canceled, or modified.")
        return 0
    except Exception as exc:
        # Never print credentials or request headers.
        print(f"FAIL: Testnet preflight failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
