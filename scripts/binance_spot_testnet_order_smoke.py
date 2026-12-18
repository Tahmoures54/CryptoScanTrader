"""One-shot, strictly bounded Binance Spot Testnet entry + OCO smoke test.

This script submits a small LIMIT/IOC buy and leaves the filled quantity
protected by a native OCO. It never targets production and never retries an
ambiguous order submission. The resulting Testnet position remains open until
the OCO triggers or the operator closes it manually.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from typing import Any, Dict
from urllib.parse import urlparse

from trading.exchange_ccxt import CCXTClient

MAX_QUOTE_BUDGET = 10.0
DEFAULT_QUOTE_BUDGET = 5.0


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _strings(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _strings(nested)


def is_binance_spot_testnet(client: Any) -> bool:
    """Require the actual resolved REST URL, not merely a Testnet config flag."""
    if getattr(client, "exchange_id", None) != "binance":
        return False
    if getattr(client, "futures", True) is not False:
        return False
    if getattr(client, "_sandbox_enabled", False) is not True:
        return False
    urls = getattr(getattr(client, "exchange", None), "urls", {})
    api_urls = urls.get("api") if isinstance(urls, dict) else None
    return any(
        (urlparse(url).hostname or "").lower() == "testnet.binance.vision"
        for url in _strings(api_urls)
    )


def _positive_float(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a positive finite number.") from exc
    if number <= 0 or not (number < float("inf")):
        raise ValueError(f"{label} must be a positive finite number.")
    return number


def run_order_smoke(
    client: Any,
    symbol: str,
    quote_budget: float,
    stop_loss_pct: float = 2.0,
    take_profit_pct: float = 3.0,
    *,
    sleep_fn=time.sleep,
    timeout_seconds: float = 20.0,
) -> Dict[str, Any]:
    """Submit one bounded Testnet entry, then verify the exchange-native OCO."""
    if not is_binance_spot_testnet(client):
        raise RuntimeError("Refusing to submit: resolved client is not Binance Spot Testnet.")
    budget = _positive_float(quote_budget, "quote_budget")
    if budget > MAX_QUOTE_BUDGET:
        raise ValueError(f"quote_budget cannot exceed {MAX_QUOTE_BUDGET:.2f} USDT.")
    stop_pct = _positive_float(stop_loss_pct, "stop_loss_pct")
    take_pct = _positive_float(take_profit_pct, "take_profit_pct")
    if stop_pct >= 20 or take_pct >= 50:
        raise ValueError("Stop-loss must be below 20% and take-profit below 50%.")

    formatted = client.resolve_symbol(symbol)
    market = client.exchange.market(formatted)
    if market.get("spot") is not True or market.get("active") is False:
        raise RuntimeError("Selected market is not an active Spot market.")

    ticker = client.get_ticker(formatted)
    ask = _positive_float(ticker.get("ask") or ticker.get("last"), "ask price")
    free_quote = client.get_balance(client.quote_currency)
    if free_quote < budget:
        raise RuntimeError(
            f"Insufficient free {client.quote_currency} balance for the requested Testnet budget."
        )

    # IOC limit buys cap the execution price; reserve 0.5% of the budget for fees.
    limit_price = float(client.exchange.price_to_precision(formatted, ask))
    quantity = float(
        client.exchange.amount_to_precision(formatted, (budget * 0.995) / limit_price)
    )
    if quantity <= 0 or quantity * limit_price > budget:
        raise RuntimeError("Rounded order quantity is invalid or exceeds the quote budget.")
    limits = market.get("limits") or {}
    min_amount = ((limits.get("amount") or {}).get("min"))
    min_cost = ((limits.get("cost") or {}).get("min"))
    if min_amount is not None and quantity < float(min_amount):
        raise RuntimeError("Requested budget is below the market's minimum order quantity.")
    if min_cost is not None and quantity * limit_price < float(min_cost):
        raise RuntimeError("Requested budget is below the market's minimum order cost.")

    entry_client_id = "cs-smoke-" + uuid.uuid4().hex[:20]
    # place_order deliberately sends create_order once; an ambiguous timeout is
    # a reconciliation case, never a reason to resubmit.
    entry = client.place_order(
        symbol=formatted,
        side="buy",
        order_type="limit",
        quantity=quantity,
        price=limit_price,
        time_in_force="IOC",
        clientOrderId=entry_client_id,
    )
    order_id = entry.get("order_id")
    if not order_id:
        raise RuntimeError(
            "Entry response has no exchange order ID. Inspect Testnet order history; do not retry."
        )

    status = str(entry.get("status") or "").lower()
    if status in {"open", "new", "partially_filled", "partial"}:
        client.cancel_order(formatted, str(order_id))
        entry = client.get_order_status(formatted, str(order_id))
        status = str(entry.get("status") or "").lower()
    if status not in {"closed", "canceled", "cancelled", "expired"}:
        raise RuntimeError(
            f"Entry final status is ambiguous ({status or 'unknown'}); inspect Testnet before proceeding."
        )

    filled_qty = _positive_float(
        entry.get("executed_qty") or entry.get("filled") or 0,
        "confirmed executed quantity",
    )
    balance = client.get_balance_snapshot()
    base = str(market.get("base") or "").upper()
    free_base = float((balance.get("free") or {}).get(base, 0.0))
    protect_qty = float(client.exchange.amount_to_precision(formatted, min(filled_qty, free_base)))
    if protect_qty <= 0:
        raise RuntimeError(
            "No free filled base asset is available for OCO protection; manual Testnet reconciliation required."
        )

    latest = client.get_ticker(formatted)
    last = _positive_float(latest.get("last") or latest.get("close"), "last price")
    stop_price = float(
        client.exchange.price_to_precision(formatted, last * (1.0 - stop_pct / 100.0))
    )
    take_price = float(
        client.exchange.price_to_precision(formatted, last * (1.0 + take_pct / 100.0))
    )
    if not stop_price < last < take_price:
        raise RuntimeError("Rounded OCO prices do not bracket the current Testnet market price.")

    oco_client_id = "cs-smoke-oco-" + uuid.uuid4().hex[:16]
    # Native OCO is also sent once only. If the response is lost, reconcile by
    # client/list ID and open order lists; never create a duplicate OCO blindly.
    oco = client.place_protective_oco(
        symbol=formatted,
        quantity=protect_qty,
        stop_price=stop_price,
        take_profit_price=take_price,
        client_order_id=oco_client_id,
    )
    list_id = oco.get("order_list_id")
    if not list_id or str(oco.get("status") or "").upper() != "EXECUTING":
        raise RuntimeError("OCO was not confirmed active; Testnet recovery is required.")

    verified = client.get_protective_oco_status(formatted, str(list_id))
    children = verified.get("child_order_statuses") or []
    child_states = [str(item.get("status") or "").upper() for item in children]
    if (
        str(verified.get("listOrderStatus") or "").upper() != "EXECUTING"
        or len(children) != 2
        or any(state != "NEW" for state in child_states)
    ):
        raise RuntimeError(
            "OCO list/child orders could not be verified active. Inspect Testnet immediately; "
            "do not submit another entry."
        )

    return {
        "symbol": formatted,
        "entry_order_id": str(order_id),
        "entry_status": status,
        "filled_quantity": filled_qty,
        "protected_quantity": protect_qty,
        "oco_order_list_id": str(list_id),
        "stop_price": stop_price,
        "take_profit_price": take_price,
        "child_statuses": child_states,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acknowledge-testnet-order",
        action="store_true",
        help="Explicitly authorize one bounded Testnet entry and OCO submission.",
    )
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--quote-budget", type=float, default=DEFAULT_QUOTE_BUDGET)
    parser.add_argument("--stop-loss-pct", type=float, default=2.0)
    parser.add_argument("--take-profit-pct", type=float, default=3.0)
    args = parser.parse_args()
    if not args.acknowledge_testnet_order:
        parser.error("Pass --acknowledge-testnet-order to authorize this Testnet-only order test.")
    if args.quote_budget > MAX_QUOTE_BUDGET:
        parser.error(f"--quote-budget cannot exceed {MAX_QUOTE_BUDGET:.2f} USDT.")

    api_key = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_KEY", "").strip()
    api_secret = os.environ.get("CRYPTOSCAN_BINANCE_TESTNET_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print("Missing dedicated Binance Spot Testnet API credentials.", file=sys.stderr)
        return 2

    client = None
    try:
        client = CCXTClient(
            exchange_id="binance",
            api_key=api_key,
            api_secret=api_secret,
            testnet=True,
            futures=False,
            quote_currency="USDT",
        )
        result = run_order_smoke(
            client,
            args.symbol,
            args.quote_budget,
            args.stop_loss_pct,
            args.take_profit_pct,
        )
        print("PASS: one Binance Spot Testnet entry was filled/closed.")
        print("PASS: native OCO list and both child orders were confirmed active.")
        for key, value in result.items():
            print(f"{key}: {value}")
        print("The Testnet position is intentionally left open under its verified OCO.")
        print("No production endpoint or real-money order was used.")
        return 0
    except Exception as exc:
        print(
            f"FAIL: Testnet order smoke test failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        print(
            "If an order submission may have timed out, inspect Testnet order history "
            "and open OCO lists before taking any further action.",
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
