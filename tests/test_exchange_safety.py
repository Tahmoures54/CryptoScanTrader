from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from trading.exchange_ccxt import CCXTClient


def _client(exchange):
    client = object.__new__(CCXTClient)
    client.exchange_id = "example"
    client.exchange = exchange
    client.futures = False
    client._sandbox_enabled = False
    return client


def test_testnet_mode_is_explicitly_enabled():
    exchange = SimpleNamespace(set_sandbox_mode=Mock())
    client = _client(exchange)

    client._enable_sandbox_mode()

    exchange.set_sandbox_mode.assert_called_once_with(True)
    assert client._sandbox_enabled is True


def test_testnet_mode_fails_closed_when_exchange_has_no_sandbox_support():
    client = _client(SimpleNamespace())

    with pytest.raises(RuntimeError, match="does not expose"):
        client._enable_sandbox_mode()

    assert client._sandbox_enabled is False


def test_testnet_mode_fails_closed_when_sandbox_activation_raises():
    exchange = SimpleNamespace(
        set_sandbox_mode=Mock(side_effect=RuntimeError("sandbox endpoint unavailable"))
    )
    client = _client(exchange)

    with pytest.raises(RuntimeError, match="refusing to connect"):
        client._enable_sandbox_mode()

    assert client._sandbox_enabled is False


def test_generic_adapter_rejects_unverified_stop_order_types():
    client = _client(SimpleNamespace())
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(NotImplementedError, match="exchange-specific"):
        client.place_order(
            symbol="BTC/USDT",
            side="sell",
            order_type="stop_loss",
            quantity=0.01,
            stop_price=60000,
        )



def test_binance_oco_uses_native_order_list_once():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.010"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(return_value={
            "orderListId": 12345,
            "listClientOrderId": "cs-oco-test",
            "listOrderStatus": "EXECUTING",
            "orders": [{"orderId": 1}, {"orderId": 2}],
        }),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    result = client.place_protective_oco(
        "BTC/USDT", 0.01, 62000, 70000, "cs-oco-test"
    )

    assert result["order_list_id"] == "12345"
    exchange.request.assert_called_once()
    args = exchange.request.call_args.args
    assert args[:3] == ("orderList/oco", "private", "POST")
    params = args[3]
    assert params["symbol"] == "BTCUSDT"
    assert params["side"] == "SELL"
    assert params["aboveType"] == "LIMIT_MAKER"
    assert params["abovePrice"] == "70000.0"
    assert params["belowType"] == "STOP_LOSS"
    assert params["belowStopPrice"] == "62000.0"
    assert params["listClientOrderId"] == "cs-oco-test"


def test_binance_oco_rejects_invalid_price_relationship_before_submission():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.01"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(ValueError, match="stop-loss < last price < take-profit"):
        client.place_protective_oco("BTC/USDT", 0.01, 66000, 70000)

    exchange.request.assert_not_called()


def test_binance_oco_submission_is_not_retried_after_ambiguous_error():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.01"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(side_effect=TimeoutError("response lost")),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(TimeoutError):
        client.place_protective_oco("BTC/USDT", 0.01, 62000, 70000)

    exchange.request.assert_called_once()


def test_binance_oco_cancel_and_open_list_queries_use_native_endpoints():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(side_effect=[{"orderListId": 123}, []]),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    client.cancel_protective_oco("BTC/USDT", "123")
    assert client.get_open_protective_ocos("BTC/USDT") == []

    assert exchange.request.call_args_list[0].args[:3] == (
        "orderList", "private", "DELETE"
    )
    assert exchange.request.call_args_list[1].args[:3] == (
        "openOrderList", "private", "GET"
    )


def test_binance_oco_refuses_production_mode():
    exchange = SimpleNamespace()
    client = _client(exchange)
    client.exchange_id = "binance"
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="explicitly enabled Testnet"):
        client.place_protective_oco("BTC/USDT", 0.01, 62000, 70000)


def test_market_order_creation_is_not_retried_after_ambiguous_timeout():
    exchange = SimpleNamespace(
        amount_to_precision=Mock(return_value="0.01"),
        createMarketBuyOrderRequiresPrice=False,
        create_order=Mock(side_effect=TimeoutError("response lost")),
    )
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(TimeoutError):
        client.place_order(
            symbol="BTC/USDT",
            side="buy",
            order_type="market",
            quantity=0.01,
            clientOrderId="cs-timeout-test",
        )

    exchange.create_order.assert_called_once()



def test_binance_order_parser_extracts_commissions_from_raw_fills():
    client = _client(SimpleNamespace())
    parsed = client._parse_order({
        "id": "42",
        "symbol": "BTC/USDT",
        "filled": 0.01,
        "average": 50_000,
        "status": "closed",
        "info": {
            "fills": [
                {"commission": "0.000005", "commissionAsset": "BTC"},
                {"commission": "0.20", "commissionAsset": "USDT"},
            ]
        },
    })

    assert parsed["fee"] == [
        {"cost": 0.000005, "currency": "BTC"},
        {"cost": 0.2, "currency": "USDT"},
    ]



def test_order_fee_is_recovered_from_matching_exchange_trades():
    exchange = SimpleNamespace(
        fetch_my_trades=Mock(return_value=[
            {"order": "other", "fee": {"cost": 9.0, "currency": "USDT"}},
            {"order": "42", "fee": {"cost": 0.1, "currency": "USDT"}},
            {"order": "42", "fee": {"cost": 0.00001, "currency": "BTC"}},
        ])
    )
    client = _client(exchange)
    parsed = client._enrich_order_fee_from_trades({
        "order_id": "42",
        "symbol": "BTC/USDT",
        "fee": None,
    })

    assert parsed["fee"] == [
        {"cost": 0.1, "currency": "USDT"},
        {"cost": 0.00001, "currency": "BTC"},
    ]
    exchange.fetch_my_trades.assert_called_once_with("BTC/USDT", None, 1000)



def test_order_history_batches_fee_reconciliation_per_symbol():
    exchange = SimpleNamespace(
        fetch_my_trades=Mock(return_value=[
            {"order": "10", "fee": {"cost": 0.1, "currency": "USDT"}},
            {"order": "11", "fee": {"cost": 0.2, "currency": "USDT"}},
        ])
    )
    client = _client(exchange)
    orders = [
        {"order_id": "10", "symbol": "BTC/USDT", "fee": None},
        {"order_id": "11", "symbol": "BTC/USDT", "fee": None},
    ]

    enriched = client._enrich_orders_fees_from_trades(orders)

    assert [item["fee"]["cost"] for item in enriched] == [0.1, 0.2]
    exchange.fetch_my_trades.assert_called_once_with("BTC/USDT", None, 1000)
