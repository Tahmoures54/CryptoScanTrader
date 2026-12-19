from decimal import Decimal, ROUND_DOWN
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.binance_spot_testnet_order_smoke import (
    MAX_QUOTE_BUDGET,
    is_binance_spot_testnet,
    run_order_smoke,
)


def _amount_to_precision(_symbol, value):
    # CCXT truncates amount precision; ordinary formatting rounds up and can
    # make a valid budget appear to exceed its hard cap.
    return str(Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_DOWN))


def _client():
    client = SimpleNamespace()
    client.exchange_id = "binance"
    client.futures = False
    client._sandbox_enabled = True
    client.quote_currency = "USDT"
    client.exchange = SimpleNamespace(
        urls={"api": {"public": "https://testnet.binance.vision/api/v3"}},
        market=Mock(return_value={
            "spot": True,
            "active": True,
            "base": "BTC",
            "limits": {"amount": {"min": 0.00001}, "cost": {"min": 1.0}},
        }),
        price_to_precision=Mock(side_effect=lambda _symbol, value: f"{value:.2f}"),
        amount_to_precision=Mock(side_effect=_amount_to_precision),
    )
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client.get_ticker = Mock(side_effect=[
        {"ask": 65000.0},
        {"last": 65000.0},
    ])
    client.get_balance = Mock(return_value=100.0)
    client.place_order = Mock(return_value={
        "order_id": "entry-1",
        "status": "closed",
        "executed_qty": 0.000076,
    })
    client.get_balance_snapshot = Mock(return_value={"free": {"BTC": 0.000076}})
    client.place_protective_oco = Mock(return_value={
        "order_list_id": "oco-1",
        "status": "EXECUTING",
    })
    client.get_protective_oco_status = Mock(return_value={
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [{"status": "NEW"}, {"status": "NEW"}],
    })
    return client


def test_only_exact_binance_spot_testnet_host_is_accepted():
    client = _client()
    assert is_binance_spot_testnet(client)
    client.exchange.urls["api"]["public"] = "https://api.binance.com/api/v3"
    assert not is_binance_spot_testnet(client)


def test_testnet_order_smoke_submits_one_ioc_entry_then_verifies_oco():
    client = _client()

    result = run_order_smoke(client, "BTC/USDT", 5.0, sleep_fn=lambda _delay: None)

    assert result["entry_order_id"] == "entry-1"
    assert result["oco_order_list_id"] == "oco-1"
    assert result["child_statuses"] == ["NEW", "NEW"]
    client.place_order.assert_called_once()
    entry_kwargs = client.place_order.call_args.kwargs
    assert entry_kwargs["side"] == "buy"
    assert entry_kwargs["order_type"] == "limit"
    assert entry_kwargs["time_in_force"] == "IOC"
    assert entry_kwargs["clientOrderId"].startswith("cs-smoke-")
    client.place_protective_oco.assert_called_once()
    client.get_protective_oco_status.assert_called_once_with("BTC/USDT", "oco-1")


@pytest.mark.parametrize("budget", [0, -1, MAX_QUOTE_BUDGET + 0.01, float("inf")])
def test_invalid_or_over_cap_budget_is_rejected_before_order(budget):
    client = _client()
    with pytest.raises(ValueError):
        run_order_smoke(client, "BTC/USDT", budget)
    client.place_order.assert_not_called()


def test_production_host_is_rejected_before_any_order():
    client = _client()
    client.exchange.urls["api"]["public"] = "https://api.binance.com/api/v3"

    with pytest.raises(RuntimeError, match="not Binance Spot Testnet"):
        run_order_smoke(client, "BTC/USDT", 5.0)

    client.place_order.assert_not_called()


def test_ambiguous_entry_status_does_not_create_oco_or_retry():
    client = _client()
    client.place_order.return_value = {
        "order_id": "entry-ambiguous",
        "status": "unknown",
        "executed_qty": 0.00001,
    }

    with pytest.raises(RuntimeError, match="ambiguous"):
        run_order_smoke(client, "BTC/USDT", 5.0)

    client.place_order.assert_called_once()
    client.place_protective_oco.assert_not_called()


def test_oco_child_state_must_be_confirmed_active():
    client = _client()
    client.get_protective_oco_status.return_value = {
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [{"status": "NEW"}, {"status": "UNKNOWN"}],
    }

    with pytest.raises(RuntimeError, match="could not be verified active"):
        run_order_smoke(client, "BTC/USDT", 5.0)



def test_partial_ioc_fill_is_canceled_once_and_only_filled_quantity_is_protected():
    client = _client()
    client.place_order.return_value = {
        "order_id": "entry-partial",
        "status": "open",
        "executed_qty": 0.00002,
    }
    client.cancel_order = Mock(return_value={"status": "canceled"})
    client.get_order_status = Mock(return_value={
        "order_id": "entry-partial",
        "status": "canceled",
        "executed_qty": 0.00002,
    })
    client.get_balance_snapshot.return_value = {"free": {"BTC": 0.00002}}

    result = run_order_smoke(client, "BTC/USDT", 5.0)

    client.place_order.assert_called_once()
    client.cancel_order.assert_called_once_with("BTC/USDT", "entry-partial")
    client.get_order_status.assert_called_once_with("BTC/USDT", "entry-partial")
    client.place_protective_oco.assert_called_once()
    assert client.place_protective_oco.call_args.kwargs["quantity"] == pytest.approx(0.00002)
    assert result["filled_quantity"] == pytest.approx(0.00002)
    assert result["protected_quantity"] == pytest.approx(0.00002)


def test_uncertain_ioc_cancel_aborts_without_creating_oco_or_resubmitting():
    client = _client()
    client.place_order.return_value = {
        "order_id": "entry-cancel-uncertain",
        "status": "open",
        "executed_qty": 0.00002,
    }
    client.cancel_order = Mock(side_effect=TimeoutError("cancel response lost"))

    with pytest.raises(TimeoutError):
        run_order_smoke(client, "BTC/USDT", 5.0)

    client.place_order.assert_called_once()
    client.cancel_order.assert_called_once_with("BTC/USDT", "entry-cancel-uncertain")
    client.place_protective_oco.assert_not_called()
