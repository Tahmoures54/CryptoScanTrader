"""Read-only Binance Spot Production User Data Stream connectivity smoke test.

This command verifies the real Spot account permissions, then authenticates a
signed Production User Data Stream subscription. It never submits, cancels, or
modifies orders and does not unlock TradingBot Production execution.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from typing import Any, Dict
from urllib.parse import urlparse

from trading.binance_spot_production_user_stream import (
    BinanceSpotProductionUserStream,
)
from trading.exchange_ccxt import CCXTClient
from scripts.binance_spot_production_readonly_preflight import (
    has_binance_spot_production_api_url,
    validate_spot_account_permissions,
)


def summarize_event(payload: Dict[str, Any]) -> Dict[str, str]:
    """Return a minimal event summary; never print balances, prices, or secrets."""
    event = payload.get("event") if isinstance(payload.get("event"), dict) else payload
    if not isinstance(event, dict):
        return {"event_type": "unknown"}
    summary = {"event_type": str(event.get("e") or "unknown")}
    for source, target in (("s", "symbol"), ("X", "order_status"), ("x", "execution_type")):
        value = event.get(source)
        if value is not None:
            summary[target] = str(value)[:40]
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acknowledge-production-user-stream",
        action="store_true",
        help="Confirm a read-only connection to the real Binance Spot account.",
    )
    parser.add_argument(
        "--duration-seconds",
        type=int,
        default=60,
        help="How long to keep the read-only stream open (10-3600 seconds; default 60).",
    )
    args = parser.parse_args()
    if not args.acknowledge_production_user_stream:
        parser.error(
            "Pass --acknowledge-production-user-stream to confirm a read-only "
            "connection to the real Binance Spot account."
        )
    if not 10 <= args.duration_seconds <= 3600:
        parser.error("--duration-seconds must be between 10 and 3600.")

    api_key = os.environ.get("CRYPTOSCAN_BINANCE_PRODUCTION_API_KEY", "").strip()
    api_secret = os.environ.get("CRYPTOSCAN_BINANCE_PRODUCTION_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print(
            "Missing CRYPTOSCAN_BINANCE_PRODUCTION_API_KEY or "
            "CRYPTOSCAN_BINANCE_PRODUCTION_API_SECRET.",
            file=sys.stderr,
        )
        return 2

    client = None
    stream = None
    connected = threading.Event()
    disconnected = threading.Event()
    event_count = 0
    event_lock = threading.Lock()
    disconnect_reasons = []

    def on_event(payload: Dict[str, Any]) -> None:
        nonlocal event_count
        summary = summarize_event(payload)
        with event_lock:
            event_count += 1
            count = event_count
        print(f"EVENT {count}: {summary}", flush=True)

    def on_connected() -> None:
        connected.set()
        print("PASS: authenticated Production user stream subscription acknowledged.", flush=True)

    def on_disconnected(reason: str) -> None:
        disconnect_reasons.append(str(reason)[:100])
        disconnected.set()
        print(f"NOTICE: user stream disconnected ({str(reason)[:100]}).", flush=True)

    try:
        client = CCXTClient(
            exchange_id="binance",
            api_key=api_key,
            api_secret=api_secret,
            testnet=False,
            futures=False,
        )
        if client.testnet or client.futures:
            raise RuntimeError("Production Spot mode mismatch; refusing to continue.")
        if not has_binance_spot_production_api_url(client.exchange.urls):
            raise RuntimeError("Resolved REST host is not an approved Binance Spot Production host.")

        account = client.exchange.request("account", "private", "GET", {})
        balance_count = validate_spot_account_permissions(account)
        server_time = client.get_server_time()
        print("PASS: official Binance Spot Production REST host verified.")
        print("PASS: authenticated Spot account read succeeded.")
        print("PASS: Spot trading permission enabled; withdrawals disabled.")
        print(f"PASS: account snapshot contains {balance_count} asset rows; server time {server_time}.")

        stream = BinanceSpotProductionUserStream(
            api_key=api_key,
            api_secret=api_secret,
            on_event=on_event,
            on_connected=on_connected,
            on_disconnected=on_disconnected,
        )
        stream.start()
        if not connected.wait(timeout=20):
            raise RuntimeError("Production user stream subscription was not acknowledged within 20 seconds.")

        deadline = time.monotonic() + args.duration_seconds
        while time.monotonic() < deadline:
            if disconnected.is_set():
                # Reconnect may restore transport, but the disconnect remains
                # visible and this smoke test does not claim gap reconciliation.
                time.sleep(0.25)
                if not stream.connected:
                    raise RuntimeError("User stream disconnected during the observation window.")
                disconnected.clear()
            time.sleep(0.25)

        if not stream.connected:
            raise RuntimeError("User stream is not connected at the end of the observation window.")
        print(f"PASS: stream remained connected for {args.duration_seconds} seconds.")
        print(f"INFO: received {event_count} account event(s).")
        if disconnect_reasons:
            print(f"NOTICE: {len(disconnect_reasons)} disconnect(s) occurred; a REST reconciliation is still required.")
        print("SAFETY: read-only diagnostic; no order was submitted, canceled, or modified.")
        print("BOUNDARY: this test does not enable Production trading or prove order lifecycle recovery.")
        return 0
    except Exception as exc:
        print(f"FAIL: Production stream smoke test failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if stream is not None:
            stream.stop(timeout=5)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
