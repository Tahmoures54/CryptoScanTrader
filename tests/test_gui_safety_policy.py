import pytest

from gui_safety_policy import LIVE_TRADING_DISABLED_MESSAGE, live_trading_block_reason


@pytest.mark.parametrize("exchange", ["simulator", " Simulator ", "SIMULATOR"])
def test_simulator_mode_is_allowed(exchange):
    assert live_trading_block_reason(exchange) is None


def test_binance_spot_testnet_mode_is_allowed():
    assert live_trading_block_reason("binance", True) is None


@pytest.mark.parametrize(
    ("exchange", "testnet"),
    [
        ("binance", False),
        ("binance", "true"),
        ("binanceus", True),
        ("kraken", True),
        ("paper", False),
        ("", False),
        (None, False),
        ("unknown", False),
    ],
)
def test_non_testnet_modes_fail_closed(exchange, testnet):
    reason = live_trading_block_reason(exchange, testnet)
    assert reason == LIVE_TRADING_DISABLED_MESSAGE
    assert "Testnet" in reason
    assert "production orders remain blocked" in reason
