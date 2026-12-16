from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from trading.exchange_ccxt import CCXTClient


def _client(exchange):
    client = object.__new__(CCXTClient)
    client.exchange_id = "example"
    client.exchange = exchange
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
