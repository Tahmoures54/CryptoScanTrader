from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from trading.exchange_ccxt import CCXTClient


def _client(exchange):
    client = object.__new__(CCXTClient)
    client.exchange_id = "example"
    if not hasattr(exchange, "urls"):
        exchange.urls = {"api": {"public": "https://testnet.binance.vision/api/v3"}}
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
    client._sandbox_enabled = True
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


def test_balance_snapshot_exposes_free_used_and_total_without_dropping_locked_assets():
    exchange = SimpleNamespace(fetch_balance=Mock(return_value={
        "free": {"BTC": 0.005, "USDT": 100.0},
        "used": {"BTC": 0.015, "USDT": 0.0},
        "total": {"BTC": 0.02, "USDT": 100.0},
    }))
    client = _client(exchange)
    client._call = lambda fn, *args, **kwargs: fn(*args, **kwargs)

    snapshot = client.get_balance_snapshot()

    assert snapshot["free"]["BTC"] == pytest.approx(0.005)
    assert snapshot["used"]["BTC"] == pytest.approx(0.015)
    assert snapshot["total"]["BTC"] == pytest.approx(0.02)
    assert client.get_balances()["BTC"] == pytest.approx(0.005)


def test_all_binance_oco_endpoints_refuse_production_mode():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    calls = (
        lambda: client.cancel_protective_oco("BTC/USDT", "123"),
        lambda: client.get_protective_oco_status("BTC/USDT", "123"),
        lambda: client.get_open_protective_ocos("BTC/USDT"),
    )
    for call in calls:
        with pytest.raises(RuntimeError, match="explicitly enabled Testnet"):
            call()

    exchange.request.assert_not_called()


def test_binance_oco_status_fetches_each_child_order_execution_state():
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(return_value={
            "orderListId": 12345,
            "symbol": "BTCUSDT",
            "listOrderStatus": "EXECUTING",
            "orders": [
                {"orderId": 101, "clientOrderId": "take-profit"},
                {"orderId": 102, "clientOrderId": "stop-loss"},
            ],
        }),
        fetch_order=Mock(side_effect=[
            {"id": "101", "symbol": "BTC/USDT", "status": "closed", "filled": 0.01},
            {"id": "102", "symbol": "BTC/USDT", "status": "canceled", "filled": 0.0},
        ]),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._call = lambda fn, *args, **kwargs: fn(*args, **kwargs)

    result = client.get_protective_oco_status("BTC/USDT", "12345")

    assert [item["status"] for item in result["child_order_statuses"]] == [
        "FILLED", "CANCELED"
    ]
    assert [item["order_id"] for item in result["child_order_statuses"]] == [
        "101", "102"
    ]
    assert exchange.fetch_order.call_count == 2
    assert exchange.request.call_args.args[:3] == (
        "orderList", "private", "GET"
    )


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
            symbol="BTC/USDT", side="buy", order_type="market",
            quantity=0.01, clientOrderId="cs-timeout-test",
        )

    exchange.create_order.assert_called_once()



def test_binance_oco_rejects_production_host_even_if_sandbox_flag_is_set():
    exchange = SimpleNamespace(
        urls={"api": {"public": "https://api.binance.com/api/v3"}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="resolved REST host"):
        client.get_open_protective_ocos("BTC/USDT")

    exchange.request.assert_not_called()


def test_production_readonly_oco_queries_require_exact_production_host():
    exchange = SimpleNamespace(
        urls={"api": {"public": "https://api.binance.com/api/v3"}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(return_value=[]),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    assert client.get_open_production_protective_ocos_readonly("BTC/USDT") == []
    exchange.request.assert_called_once_with(
        "openOrderList", "private", "GET", {"symbol": "BTCUSDT"}
    )


def test_production_readonly_oco_queries_reject_testnet_and_sandbox_hosts():
    for host, sandbox in (
        ("https://testnet.binance.vision/api/v3", False),
        ("https://api.binance.com/api/v3", True),
    ):
        exchange = SimpleNamespace(
            urls={"api": {"public": host}},
            market=Mock(return_value={"id": "BTCUSDT"}),
            request=Mock(),
        )
        client = _client(exchange)
        client.exchange_id = "binance"
        client._sandbox_enabled = sandbox
        client.resolve_symbol = Mock(return_value="BTC/USDT")

        with pytest.raises(RuntimeError, match="Production recovery queries"):
            client.get_open_production_protective_ocos_readonly("BTC/USDT")
        exchange.request.assert_not_called()


def test_production_readonly_oco_status_fetches_child_states_without_mutations():
    exchange = SimpleNamespace(
        urls={"api": {"public": "https://api.binance.com/api/v3"}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(return_value={
            "orderListId": 987,
            "symbol": "BTCUSDT",
            "listOrderStatus": "EXECUTING",
            "orders": [
                {"orderId": 501, "clientOrderId": "tp-501"},
                {"orderId": 502, "clientOrderId": "sl-502"},
            ],
        }),
        fetch_order=Mock(side_effect=[
            {"id": "501", "symbol": "BTC/USDT", "status": "open", "filled": 0.002},
            {"id": "502", "symbol": "BTC/USDT", "status": "open", "filled": 0.0},
        ]),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._call = lambda fn, *args, **kwargs: fn(*args, **kwargs)

    result = client.get_production_protective_oco_status_readonly("BTC/USDT", "987")

    assert [row["status"] for row in result["child_order_statuses"]] == [
        "PARTIALLY_FILLED", "NEW"
    ]
    assert [row["order_id"] for row in result["child_order_statuses"]] == ["501", "502"]
    assert exchange.request.call_args.args[:3] == ("orderList", "private", "GET")
    assert exchange.fetch_order.call_count == 2
    # The only native request is GET orderList; no order create/cancel endpoint is used.
    assert exchange.request.call_args.args[2] == "GET"



def _binance_order_client(*, amount="0.010", market_info=None, ticker=None):
    exchange = SimpleNamespace(
        amount_to_precision=Mock(return_value=amount),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        market=Mock(return_value={
            "id": "BTCUSDT",
            "limits": {"amount": {"min": 0.001, "max": 10}, "cost": {"min": 5}},
            "info": {"filters": market_info or []},
        }),
        fetch_ticker=Mock(return_value=ticker or {"ask": 1000, "bid": 999, "last": 1000}),
        create_order=Mock(return_value={"id": "order-1", "status": "open", "filled": 0}),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._call = lambda fn, *args, **kwargs: fn(*args, **kwargs)
    return client, exchange


def test_order_precision_failure_refuses_submission_instead_of_using_raw_quantity():
    client, exchange = _binance_order_client()
    exchange.amount_to_precision.side_effect = ValueError("precision unavailable")

    with pytest.raises(ValueError, match="amount precision"):
        client.place_order("BTC/USDT", "buy", "market", 0.01)

    exchange.create_order.assert_not_called()


def test_binance_spot_rejects_quantity_below_market_minimum_before_submission():
    client, exchange = _binance_order_client(
        amount="0.0001",
        market_info=[{"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "100"}],
    )

    with pytest.raises(ValueError, match="minimum amount"):
        client.place_order("BTC/USDT", "buy", "market", 0.0001)

    exchange.create_order.assert_not_called()


def test_binance_spot_rejects_market_order_below_minimum_notional():
    client, exchange = _binance_order_client(
        amount="0.001",
        market_info=[{
            "filterType": "MIN_NOTIONAL",
            "minNotional": "10",
            "applyToMarket": True,
        }],
        ticker={"ask": 1000, "last": 1000},
    )

    with pytest.raises(ValueError, match="minimum notional"):
        client.place_order("BTC/USDT", "buy", "market", 0.001)

    exchange.create_order.assert_not_called()


def test_binance_spot_accepts_order_after_precision_and_market_filter_validation():
    client, exchange = _binance_order_client(
        amount="0.010",
        market_info=[{
            "filterType": "LOT_SIZE",
            "minQty": "0.001",
            "maxQty": "10",
            "stepSize": "0.001",
        }, {
            "filterType": "MIN_NOTIONAL",
            "minNotional": "5",
            "applyToMarket": True,
        }],
        ticker={"ask": 1000, "last": 1000},
    )

    result = client.place_order(
        "BTC/USDT", "buy", "market", 0.01, clientOrderId="cs-valid-test"
    )

    assert result["order_id"] == "order-1"
    exchange.create_order.assert_called_once()
    assert exchange.create_order.call_args.args[3] == pytest.approx(0.01)



def test_binance_notional_filter_honors_independent_market_min_and_max_flags():
    client, exchange = _binance_order_client(
        amount="0.020",
        market_info=[{
            "filterType": "NOTIONAL",
            "minNotional": "1",
            "maxNotional": "10",
            "applyMinToMarket": False,
            "applyMaxToMarket": True,
        }],
        ticker={"ask": 1000, "last": 1000},
    )

    with pytest.raises(ValueError, match="maximum notional"):
        client.place_order("BTC/USDT", "buy", "market", 0.02)

    exchange.create_order.assert_not_called()



def test_production_oco_create_and_cancel_use_exact_production_host_once():
    exchange = SimpleNamespace(
        urls={"api": {"public": "https://api.binance.com/api/v3"}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.010"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(side_effect=[
            {
                "orderListId": 7654,
                "listClientOrderId": "cs-prod-oco",
                "listOrderStatus": "EXECUTING",
                "orders": [{"orderId": 1}, {"orderId": 2}],
            },
            {"orderListId": 7654, "listOrderStatus": "ALL_DONE"},
        ]),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    created = client.place_production_protective_oco(
        "BTC/USDT", 0.01, 62000, 70000, "cs-prod-oco"
    )
    canceled = client.cancel_production_protective_oco("BTC/USDT", "7654")

    assert created["order_list_id"] == "7654"
    assert canceled["order_list_id"] == "7654"
    assert exchange.request.call_count == 2
    create_args = exchange.request.call_args_list[0].args
    assert create_args[:3] == ("orderList/oco", "private", "POST")
    assert create_args[3]["symbol"] == "BTCUSDT"
    assert create_args[3]["side"] == "SELL"
    assert create_args[3]["listClientOrderId"] == "cs-prod-oco"
    cancel_args = exchange.request.call_args_list[1].args
    assert cancel_args[:3] == ("orderList", "private", "DELETE")
    assert cancel_args[3] == {"symbol": "BTCUSDT", "orderListId": 7654}


def test_production_oco_mutations_refuse_testnet_or_sandbox_hosts():
    for host, sandbox in (
        ("https://testnet.binance.vision/api/v3", False),
        ("https://api.binance.com/api/v3", True),
        ("https://evil.example/api/v3", False),
    ):
        exchange = SimpleNamespace(
            urls={"api": {"public": host}},
            market=Mock(return_value={"id": "BTCUSDT"}),
            amount_to_precision=Mock(return_value="0.010"),
            price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
            fetch_ticker=Mock(return_value={"last": 65000}),
            request=Mock(),
        )
        client = _client(exchange)
        client.exchange_id = "binance"
        client._sandbox_enabled = sandbox
        client.resolve_symbol = Mock(return_value="BTC/USDT")

        with pytest.raises(RuntimeError, match="Production recovery queries"):
            client.place_production_protective_oco(
                "BTC/USDT", 0.01, 62000, 70000
            )
        with pytest.raises(RuntimeError, match="Production recovery queries"):
            client.cancel_production_protective_oco("BTC/USDT", "7654")
        exchange.request.assert_not_called()


def test_production_oco_mutations_do_not_retry_ambiguous_responses():
    exchange = SimpleNamespace(
        urls={"api": {"public": "https://api.binance.com/api/v3"}},
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.010"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(side_effect=TimeoutError("response lost")),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(TimeoutError):
        client.place_production_protective_oco("BTC/USDT", 0.01, 62000, 70000)
    exchange.request.assert_called_once()


def test_binance_spot_rejects_quantity_not_aligned_to_step_size():
    exchange = SimpleNamespace(
        amount_to_precision=Mock(return_value="0.0105"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        market=Mock(return_value={
            "id": "BTCUSDT",
            "limits": {"amount": {"min": 0.001, "max": 10}, "cost": {"min": 5}},
            "info": {"filters": [{
                "filterType": "LOT_SIZE",
                "minQty": "0.001",
                "maxQty": "10",
                "stepSize": "0.001",
            }]},
        }),
        fetch_ticker=Mock(return_value={"ask": 1000, "last": 1000}),
        create_order=Mock(return_value={"id": "order-step", "status": "open", "filled": 0}),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(ValueError, match="not a multiple of Binance step size"):
        client.place_order("BTC/USDT", "buy", "market", 0.0105)

    exchange.create_order.assert_not_called()


def test_generic_order_cancel_is_not_retried_after_ambiguous_timeout():
    exchange = SimpleNamespace(
        cancel_order=Mock(side_effect=TimeoutError("response lost after acceptance"))
    )
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="outcome.*unknown.*reconcile"):
        client.cancel_order("BTC/USDT", "order-123")

    exchange.cancel_order.assert_called_once()
    assert exchange.cancel_order.call_args.args == (
        "order-123", "BTC/USDT", {"recvWindow": client.DEFAULT_RECV_WINDOW}
    )


def test_generic_order_cancel_preserves_exchange_status_without_assuming_success():
    exchange = SimpleNamespace(
        cancel_order=Mock(return_value={"id": "order-123", "status": "canceled"})
    )
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    result = client.cancel_order("BTC/USDT", "order-123")

    assert result["status"] == "canceled"
    assert result["raw"]["id"] == "order-123"
    exchange.cancel_order.assert_called_once()


def test_generic_order_cancel_rejects_non_mapping_response_as_ambiguous():
    exchange = SimpleNamespace(cancel_order=Mock(return_value=None))
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="response.*ambiguous.*reconcile"):
        client.cancel_order("BTC/USDT", "order-123")

    exchange.cancel_order.assert_called_once()

@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("429 Too Many Requests"),
        RuntimeError("500 Internal Server Error"),
        RuntimeError("503 Service Unavailable"),
    ],
)
def test_market_order_submission_is_not_retried_after_http_error(error):
    exchange = SimpleNamespace(
        amount_to_precision=Mock(return_value="0.01"),
        createMarketBuyOrderRequiresPrice=False,
        create_order=Mock(side_effect=error),
    )
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError):
        client.place_order(
            symbol="BTC/USDT", side="buy", order_type="market",
            quantity=0.01, clientOrderId="cs-http-error-test",
        )

    exchange.create_order.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("429 Too Many Requests"),
        RuntimeError("500 Internal Server Error"),
        RuntimeError("503 Service Unavailable"),
    ],
)
def test_order_cancellation_is_not_retried_after_http_error(error):
    exchange = SimpleNamespace(cancel_order=Mock(side_effect=error))
    client = _client(exchange)
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="outcome.*unknown.*reconcile"):
        client.cancel_order("BTC/USDT", "order-http-error")

    exchange.cancel_order.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("429 Too Many Requests"),
        RuntimeError("500 Internal Server Error"),
        RuntimeError("503 Service Unavailable"),
    ],
)
def test_binance_oco_creation_is_not_retried_after_http_error(error):
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        amount_to_precision=Mock(return_value="0.010"),
        price_to_precision=Mock(side_effect=lambda symbol, value: str(value)),
        fetch_ticker=Mock(return_value={"last": 65000}),
        request=Mock(side_effect=error),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError):
        client.place_protective_oco("BTC/USDT", 0.01, 62000, 70000)

    exchange.request.assert_called_once()
    assert exchange.request.call_args.args[:3] == (
        "orderList/oco", "private", "POST"
    )


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("429 Too Many Requests"),
        RuntimeError("500 Internal Server Error"),
        RuntimeError("503 Service Unavailable"),
    ],
)
def test_binance_oco_cancellation_is_not_retried_after_http_error(error):
    exchange = SimpleNamespace(
        market=Mock(return_value={"id": "BTCUSDT"}),
        request=Mock(side_effect=error),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = True
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError):
        client.cancel_protective_oco("BTC/USDT", "123")

    exchange.request.assert_called_once()
    assert exchange.request.call_args.args[:3] == (
        "orderList", "private", "DELETE"
    )


def test_generic_binance_order_cancellation_refuses_direct_production_adapter_use():
    exchange = SimpleNamespace(cancel_order=Mock())
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="Direct Binance Production order cancellation is disabled"):
        client.cancel_order("BTC/USDT", "production-order-1")

    exchange.cancel_order.assert_not_called()
    client.resolve_symbol.assert_not_called()


def test_generic_binance_order_submission_refuses_direct_production_adapter_use():
    exchange = SimpleNamespace(
        create_order=Mock(),
        amount_to_precision=Mock(return_value="0.01"),
    )
    client = _client(exchange)
    client.exchange_id = "binance"
    client._sandbox_enabled = False
    client.resolve_symbol = Mock(return_value="BTC/USDT")

    with pytest.raises(RuntimeError, match="Direct Binance Production order submission is disabled"):
        client.place_order(
            symbol="BTC/USDT", side="buy", order_type="market", quantity=0.01
        )

    exchange.create_order.assert_not_called()
    client.resolve_symbol.assert_not_called()


def test_ccxt_verbose_is_forced_off_even_when_environment_and_options_enable_it(monkeypatch):
    import trading.exchange_ccxt as exchange_module

    captured = {}

    class FakeBinance:
        def __init__(self, options):
            captured.update(options)

        def set_sandbox_mode(self, enabled):
            assert enabled is True

    monkeypatch.setattr(exchange_module.ccxt, "binance", FakeBinance)
    monkeypatch.setattr(exchange_module.CCXTClient, "_ensure_markets_loaded", lambda self: None)
    monkeypatch.setattr(exchange_module.CCXTClient, "_sync_time", lambda self: None)
    monkeypatch.setenv("CCXT_VERBOSE", "1")

    exchange_module.CCXTClient(
        "binance",
        api_key="TEST_API_KEY",
        api_secret="TEST_API_SECRET",
        testnet=True,
        options={"verbose": True},
    )

    assert captured["verbose"] is False


def test_exchange_retry_logs_do_not_include_raw_exception_text(caplog):
    exchange = SimpleNamespace()
    client = _client(exchange)
    secret_marker = "LEAKED_SIGNATURE_VALUE"

    with caplog.at_level("WARNING"):
        with pytest.raises(RuntimeError):
            client._call(
                Mock(side_effect=RuntimeError(f"signature={secret_marker}")),
                retries=1,
                backoff=0,
            )

    assert secret_marker not in caplog.text
    assert "RuntimeError" in caplog.text
