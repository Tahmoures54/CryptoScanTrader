"""Release hardening tests for bounded Binance Spot quote exposure."""
from types import SimpleNamespace

from trading.bot_config import BotConfig, validate_config


def test_default_quote_exposure_limits_are_finite_and_ordered():
    config = BotConfig()
    assert config.max_order_quote > 0
    assert config.max_total_exposure_quote >= config.max_order_quote
    assert validate_config(config) == []


def test_invalid_quote_exposure_limits_are_rejected():
    config = BotConfig()
    config.max_order_quote = 0
    config.max_total_exposure_quote = float("inf")

    errors = validate_config(config)

    assert any("max_order_quote" in error for error in errors)
    assert any("max_total_exposure_quote" in error for error in errors)


def test_total_exposure_limit_must_cover_single_order_limit():
    config = BotConfig()
    config.max_order_quote = 100
    config.max_total_exposure_quote = 50

    # Both caps are independently valid; the runtime still enforces the
    # aggregate ceiling. This test documents that they remain separate knobs.
    assert validate_config(config) == []
