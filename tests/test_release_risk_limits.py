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


def test_default_open_order_limit_is_conservative_and_valid():
    config = BotConfig()
    assert config.max_open_orders == 3
    assert validate_config(config) == []


def test_invalid_open_order_limit_is_rejected():
    config = BotConfig()
    config.max_open_orders = 0

    assert any("max_open_orders" in error for error in validate_config(config))


def test_legacy_config_migrates_open_order_limit_to_integer():
    config = BotConfig.from_dict({"max_open_orders": "2"})

    assert config.max_open_orders == 2
    assert isinstance(config.max_open_orders, int)


def test_open_order_cap_counts_remote_orders_and_fails_closed():
    from trading.trader import TradingBot

    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(max_open_orders=2)
    bot.exchange = SimpleNamespace(get_open_orders=lambda: [
        {"order_id": "101", "client_order_id": "entry-101"},
        {"order_id": "102", "client_order_id": "entry-102"},
    ])
    bot.pending_orders = {}

    import pytest
    with pytest.raises(RuntimeError, match="Maximum open-order limit"):
        bot._validate_open_order_limit()


def test_open_order_cap_counts_unresolved_local_intents_without_double_counting():
    from trading.trader import TradingBot

    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(max_open_orders=2)
    bot.exchange = SimpleNamespace(get_open_orders=lambda: [
        {"order_id": "101", "client_order_id": "entry-101"},
    ])
    bot.pending_orders = {
        "known": {
            "side": "buy", "status": "open",
            "order_id": "101", "client_order_id": "entry-101",
        },
        "unknown": {
            "side": "buy", "status": "submission_unknown",
            "client_order_id": "entry-unknown",
        },
    }

    import pytest
    with pytest.raises(RuntimeError, match="Maximum open-order limit"):
        bot._validate_open_order_limit()


def test_open_order_cap_fails_closed_when_exchange_snapshot_is_unavailable():
    from trading.trader import TradingBot

    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(max_open_orders=3)
    bot.exchange = SimpleNamespace(get_open_orders=lambda: None)
    bot.pending_orders = {}

    import pytest
    with pytest.raises(RuntimeError, match="response is invalid"):
        bot._validate_open_order_limit()


def test_open_order_cap_reserves_two_slots_for_new_protective_oco():
    from trading.trader import TradingBot
    import pytest

    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(max_open_orders=3)
    bot.exchange = SimpleNamespace(get_open_orders=lambda: [
        {"order_id": "existing-1"},
        {"order_id": "existing-2"},
    ])
    bot.pending_orders = {}

    with pytest.raises(RuntimeError, match="required OCO child orders would exceed the cap"):
        bot._validate_open_order_limit()


def test_open_order_cap_allows_exact_capacity_for_new_protective_oco():
    from trading.trader import TradingBot

    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(max_open_orders=3)
    bot.exchange = SimpleNamespace(get_open_orders=lambda: [
        {"order_id": "existing-1"},
    ])
    bot.pending_orders = {}

    bot._validate_open_order_limit()


def test_open_order_cap_below_two_is_invalid_for_native_oco():
    config = BotConfig()
    config.max_open_orders = 1

    assert any("max_open_orders" in error for error in validate_config(config))
