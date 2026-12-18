import pytest

from gui.safety_policy import LIVE_TRADING_DISABLED_MESSAGE, live_trading_block_reason


@pytest.mark.parametrize("exchange", ["simulator", " Simulator ", "SIMULATOR"])
def test_simulator_mode_is_allowed(exchange):
    assert live_trading_block_reason(exchange) is None


@pytest.mark.parametrize("exchange", ["binance", "binanceus", "kraken", "paper", "", None, "unknown"])
def test_non_simulator_modes_fail_closed(exchange):
    reason = live_trading_block_reason(exchange)
    assert reason == LIVE_TRADING_DISABLED_MESSAGE
    assert "Testnet" in reason
    assert "no live orders" in reason
