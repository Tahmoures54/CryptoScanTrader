import pytest

from analysis.indicator_strategies import (
    bollinger_strategy,
    indicator_combo_strategy,
    macd_strategy,
    rsi_strategy,
)
from analysis.signals import get_strategy
from trading.bot_config import BotConfig


def test_rsi_reentry_signals_only_on_cross():
    buy = rsi_strategy({"RSI_prev": 25, "RSI": 32})
    sell = rsi_strategy({"RSI_prev": 75, "RSI": 68})
    neutral = rsi_strategy({"RSI_prev": 45, "RSI": 50})

    assert buy["signal"] == "Buy Signal"
    assert buy["tradable_long"] is True
    assert sell["signal"] == "Sell Signal"
    assert sell["tradable_long"] is False
    assert neutral["signal"] == "Neutral"


def test_macd_crossover_requires_current_and_previous_values():
    buy = macd_strategy({
        "MACD_prev": -0.2, "MACD_Signal_prev": -0.1,
        "MACD": 0.1, "MACD Signal": 0.0,
    })
    missing = macd_strategy({"MACD": 1.0, "MACD Signal": 0.5})

    assert buy["signal"] == "Buy Signal"
    assert missing["signal"] == "Neutral"


def test_bollinger_reentry_uses_previous_and_current_candles():
    buy = bollinger_strategy({
        "Close_prev": 90, "BB_Lower_prev": 95,
        "close": 97, "BB Lower": 94, "BB Upper": 106,
    })
    assert buy["signal"] == "Buy Signal"


def test_combo_requires_two_indicators_to_agree():
    row = {
        "RSI_prev": 25, "RSI": 32,
        "MACD_prev": -0.2, "MACD_Signal_prev": -0.1,
        "MACD": 0.1, "MACD Signal": 0.0,
        "Close_prev": 100, "BB_Lower_prev": 95,
        "close": 101, "BB Lower": 94, "BB Upper": 106,
    }
    result = indicator_combo_strategy(row)
    assert result["signal"] == "Buy Signal"
    assert result["tradable_long"] is True


@pytest.mark.parametrize(
    "name",
    ["indicator_rsi", "indicator_macd", "indicator_bollinger", "indicator_combo"],
)
def test_indicator_strategies_are_registered(name):
    assert callable(get_strategy(name))


def test_bot_config_round_trips_strategy_and_indicator_overrides():
    config = BotConfig(
        strategy="indicator_combo",
        indicator_config={"rsi_period": 10, "bb_period": 24},
    )
    restored = BotConfig.from_dict(config.to_dict())
    assert restored.strategy == "indicator_combo"
    assert restored.indicator_config == {"rsi_period": 10, "bb_period": 24}
