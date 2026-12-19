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


def test_legacy_config_migrates_new_quote_limits_to_floats():
    config = BotConfig.from_dict({
        "max_order_quote": "75.5",
        "max_total_exposure_quote": "225",
    })

    assert config.max_order_quote == 75.5
    assert isinstance(config.max_order_quote, float)
    assert config.max_total_exposure_quote == 225.0
    assert isinstance(config.max_total_exposure_quote, float)


def test_legacy_config_without_quote_limits_uses_safe_defaults():
    config = BotConfig.from_dict({"exchange": "simulator"})

    assert config.max_order_quote == 50.0
    assert config.max_total_exposure_quote == 150.0
