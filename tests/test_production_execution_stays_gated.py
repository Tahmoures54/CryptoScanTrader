"""Production adapter contract tests.

These tests exercise mocked transport boundaries only. They do not authorize
or perform live trading; configuration and GUI gates must continue to reject
Production execution until external Testnet lifecycle evidence is reviewed.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gui_safety_policy import live_trading_block_reason
from trading.bot_config import BotConfig, validate_config
from trading.exchange_ccxt import CCXTClient


def _production_client(*, host="https://api.binance.com/api/v3", request=None):
    exchange = SimpleNamespace(
        urls={"api": {"public": host}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.010"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000.0}),
        request=request or Mock(return_value={
            "orderListId": 12345,
            "listClientOrderId": "cs-production-oco",
            "listOrderStatus": "EXECUTING",
            "orders": [{"orderId": 1}, {"orderId": 2}],
        }),
    )
    client = object.__new__(CCXTClient)
    client.exchange_id = "binance"
    client.exchange = exchange
    client.futures = False
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._call = lambda fn, *args, **kwargs: fn(*args, **kwargs)
    return client, exchange


def test_production_configuration_remains_blocked_even_with_valid_credentials():
    config = BotConfig(
        exchange="binance",
        testnet=False,
        futures=False,
        api_key="mock-key",
        api_secret="mock-secret",
    )

    errors = validate_config(config)

    assert any("Live trading is disabled" in error for error in errors)
    assert live_trading_block_reason("binance", False)


def test_production_configuration_cannot_be_enabled_by_truthy_testnet_value():
    config = BotConfig(
        exchange="binance",
        testnet="true",
        futures=False,
        api_key="mock-key",
        api_secret="mock-secret",
    )

    errors = validate_config(config)

    assert any("testnet must be a boolean" in error for error in errors)
    assert live_trading_block_reason("binance", "true")


def test_production_oco_create_uses_exact_spot_host_and_native_order_list_once():
    client, exchange = _production_client()

    result = client.place_production_protective_oco(
        "BTC/USDT", 0.01, 62000, 70000, "cs-production-oco"
    )

    assert result["order_list_id"] == "12345"
    exchange.request.assert_called_once()
    endpoint, scope, method, params = exchange.request.call_args.args
    assert (endpoint, scope, method) == ("orderList/oco", "private", "POST")
    assert params["symbol"] == "BTCUSDT"
    assert params["side"] == "SELL"
    assert params["aboveType"] == "LIMIT_MAKER"
    assert params["belowType"] == "STOP_LOSS"
    assert params["listClientOrderId"] == "cs-production-oco"


@pytest.mark.parametrize(
    ("host", "sandbox"),
    [
        ("https://testnet.binance.vision/api/v3", False),
        ("https://evil-api.binance.com/api/v3", False),
        ("https://api.binance.com.attacker.invalid/api/v3", False),
        ("https://api.binance.com/api/v3", True),
    ],
)
def test_production_oco_create_refuses_non_production_host_or_sandbox(host, sandbox):
    client, exchange = _production_client(host=host)
    client._sandbox_enabled = sandbox

    with pytest.raises(RuntimeError):
        client.place_production_protective_oco(
            "BTC/USDT", 0.01, 62000, 70000, "cs-production-oco"
        )

    exchange.request.assert_not_called()


def test_production_oco_create_is_never_retried_after_ambiguous_response():
    request = Mock(side_effect=TimeoutError("response lost"))
    client, exchange = _production_client(request=request)

    with pytest.raises(TimeoutError):
        client.place_production_protective_oco(
            "BTC/USDT", 0.01, 62000, 70000, "cs-production-oco"
        )

    request.assert_called_once()


def test_production_oco_cancel_is_one_shot_and_validates_numeric_list_id():
    client, exchange = _production_client(request=Mock(return_value={
        "orderListId": 12345,
        "listOrderStatus": "ALL_DONE",
    }))

    client.cancel_production_protective_oco("BTC/USDT", "12345")

    exchange.request.assert_called_once_with(
        "orderList", "private", "DELETE",
        {"symbol": "BTCUSDT", "orderListId": 12345},
    )


def test_production_oco_cancel_refuses_invalid_list_id_before_exchange_mutation():
    client, exchange = _production_client()

    with pytest.raises(ValueError, match="integer"):
        client.cancel_production_protective_oco("BTC/USDT", "not-an-id")

    exchange.request.assert_not_called()
