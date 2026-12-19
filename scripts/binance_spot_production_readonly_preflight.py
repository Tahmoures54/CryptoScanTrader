"""Read-only Binance Spot Production credential and account preflight.

This tool contacts the real Binance Spot API but never submits, cancels, or
modifies orders. It is intentionally separate from the Testnet utilities.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Iterable
from urllib.parse import urlparse

from trading.exchange_ccxt import CCXTClient

PRODUCTION_SPOT_API_HOSTS = {
    "api.binance.com",
    "api1.binance.com",
    "api2.binance.com",
    "api3.binance.com",
    "api4.binance.com",
    "api-gcp.binance.com",
}


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _strings(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _strings(nested)


def has_binance_spot_production_api_url(urls: Any) -> bool:
    """Accept only known Binance Spot production REST hosts, never Testnet/Futures."""
    api_urls = urls.get("api") if isinstance(urls, dict) else None
    hosts = {
        (urlparse(candidate).hostname or "").lower()
        for candidate in _strings(api_urls)
        if urlparse(candidate).scheme in {"http", "https"}
    }
    return bool(hosts) and "api.binance.com" in hosts and hosts.issubset(
        PRODUCTION_SPOT_API_HOSTS
    )


def validate_spot_account_permissions(account: Any) -> int:
    """Fail closed unless the key can trade Spot and cannot withdraw."""
    if not isinstance(account, dict):
        raise RuntimeError("Binance account response is malformed.")
    if account.get("accountType") != "SPOT":
        raise RuntimeError("The API key did not resolve to a Binance Spot account.")
    if account.get("canTrade") is not True:
        raise RuntimeError("The API key does not have Spot trading permission.")
    if account.get("canWithdraw") is not False:
        raise RuntimeError(
            "Withdrawals appear enabled or cannot be verified; disable withdrawal "
            "permission in Binance API settings before continuing."
        )
    balances = account.get("balances")
    if not isinstance(balances, list):
        raise RuntimeError("Spot account balances are missing or malformed.")
    return len(balances)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acknowledge-production-read-only",
        action="store_true",
        help="Confirm this check may contact your real Binance Spot account; no orders are sent.",
    )
    args = parser.parse_args()
    if not args.acknowledge_production_read_only:
        parser.error(
            "Pass --acknowledge-production-read-only to confirm a read-only "
            "connection to the real Binance Spot account."
        )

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
    try:
        client = CCXTClient(
            exchange_id="binance",
            api_key=api_key,
            api_secret=api_secret,
            testnet=False,
            futures=False,
        )
        if client.testnet or client.futures:
            raise RuntimeError("Production Spot mode mismatch; refusing authenticated request.")
        if not has_binance_spot_production_api_url(client.exchange.urls):
            raise RuntimeError(
                "Resolved REST API host is not an approved Binance Spot production "
                "host; refusing authenticated requests."
            )

        # Binance Spot GET /api/v3/account: read-only account/permission snapshot.
        account = client.exchange.request("account", "private", "GET", {})
        balance_count = validate_spot_account_permissions(account)
        server_time = client.get_server_time()
        print("PASS: official Binance Spot Production REST host verified.")
        print("PASS: authenticated Spot account read succeeded.")
        print("PASS: Spot trading permission is enabled; withdrawals are disabled.")
        print(f"PASS: account snapshot contains {balance_count} asset balance rows.")
        print(f"PASS: exchange server time received ({server_time}).")
        print("SAFETY: read-only preflight; no order was submitted, canceled, or modified.")
        print("BOUNDARY: this does not enable or authorize Production trading in the bot.")
        return 0
    except Exception as exc:
        # Never print credentials, request headers, or signed payloads.
        print(
            f"FAIL: Production read-only preflight failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
