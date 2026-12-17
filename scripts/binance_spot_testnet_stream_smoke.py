"""Read-only authenticated Binance Spot Testnet User Data Stream smoke test.

This command verifies WebSocket connectivity and the signed subscription
acknowledgement only. It never submits, cancels, or modifies orders.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
from typing import Any, Callable, Optional

from trading.binance_user_stream_transport import BinanceSpotTestnetUserStream


def verify_user_stream_subscription(
    api_key: str,
    api_secret: str,
    timeout: float = 15.0,
    stream_factory: Optional[Callable[..., Any]] = None,
) -> bool:
    """Return true only after Binance acknowledges an authenticated subscription."""
    authenticated = threading.Event()
    disconnect_reasons = []

    factory = stream_factory or BinanceSpotTestnetUserStream
    stream = factory(
        api_key=api_key,
        api_secret=api_secret,
        on_event=lambda _event: None,
        on_connected=authenticated.set,
        on_disconnected=disconnect_reasons.append,
    )
    try:
        stream.start()
        return authenticated.wait(timeout=max(1.0, float(timeout))) and bool(stream.connected)
    finally:
        stream.stop(timeout=5.0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acknowledge-testnet",
        action="store_true",
        help="Confirm that this read-only check may connect to Binance Spot Testnet.",
    )
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()

    if not args.acknowledge_testnet:
        parser.error("Pass --acknowledge-testnet to confirm the Testnet-only check.")
    if args.timeout <= 0 or args.timeout > 120:
        parser.error("--timeout must be greater than 0 and no more than 120 seconds.")

    api_key = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_KEY", "").strip()
    api_secret = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print(
            "Missing CRYPTOSCAN_BINANCE_TESTNET_API_KEY or "
            "CRYPTOSCAN_BINANCE_TESTNET_API_SECRET.",
            file=sys.stderr,
        )
        return 2

    try:
        if not verify_user_stream_subscription(api_key, api_secret, args.timeout):
            print(
                "FAIL: Binance did not acknowledge the authenticated Testnet subscription "
                "before timeout or the socket disconnected.",
                file=sys.stderr,
            )
            return 1
        print("PASS: Binance Spot Testnet WebSocket connected.")
        print("PASS: signed User Data Stream subscription was acknowledged.")
        print("Safety: no orders were submitted, canceled, or modified.")
        return 0
    except Exception as exc:
        # Do not print request payloads, signatures, or credentials.
        print(f"FAIL: User Data Stream smoke test failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
