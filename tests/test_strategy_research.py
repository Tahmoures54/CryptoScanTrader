import numpy as np
import pandas as pd
import pytest

from backtesting.strategy_research import (
    ResearchConfig,
    compare_strategies,
    run_strategy_backtest,
    validate_custom_strategy,
)


def candles(count=420):
    timestamps = pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC")
    close = 100 + np.linspace(0, 25, count) + np.sin(np.arange(count) / 7) * 2
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": close - 0.15,
        "high": close + 1.0,
        "low": close - 1.0,
        "close": close,
        "volume": np.full(count, 1000.0),
    })


def config(**overrides):
    values = dict(
        symbol="BTC/USDT", timeframe="1h", days=30,
        initial_capital=10000, position_size_pct=10,
        commission_pct=0.1, slippage_pct=0.05,
        stop_loss_pct=20, take_profit_pct=50, warmup_bars=220,
    )
    values.update(overrides)
    return ResearchConfig(**values)


def always_enter_custom():
    return {
        "entry": {"logic": "AND", "conditions": [
            {"indicator": "RSI", "operator": "lt", "value": 101}
        ]},
        "exit": {"logic": "AND", "conditions": [
            {"indicator": "RSI", "operator": "gt", "value": 101}
        ]},
    }


def test_custom_rule_dsl_rejects_code_and_unknown_indicators():
    with pytest.raises(ValueError):
        validate_custom_strategy({
            "entry": {"logic": "AND", "conditions": [
                {"indicator": "__import__", "operator": "gt", "value": 0}
            ]},
            "exit": {"logic": "AND", "conditions": [
                {"indicator": "RSI", "operator": "gt", "value": 70}
            ]},
        })


def test_custom_rule_dsl_accepts_and_or_and_crosses():
    spec = validate_custom_strategy({
        "entry": {"logic": "OR", "conditions": [
            {"indicator": "RSI", "operator": "lt", "value": 30},
            {"indicator": "MACD", "operator": "cross_above", "crosses": "MACD Signal"},
        ]},
        "exit": {"logic": "AND", "conditions": [
            {"indicator": "RSI", "operator": "gt", "value": 70}
        ]},
    })
    assert spec["entry"]["logic"] == "OR"
    assert spec["entry"]["conditions"][1]["operator"] == "cross_above"


def test_backtest_charges_both_side_costs_and_closes_at_end():
    result = run_strategy_backtest(candles(), config(), "custom", always_enter_custom())
    assert result.total_trades >= 1
    assert result.fees_paid > 0
    assert all(t["fees"] > 0 for t in result.trades)
    assert result.trades[-1]["exit_reason"] in {"end_of_data", "stop_loss", "take_profit"}
    assert result.final_equity == pytest.approx(
        result.initial_capital + result.net_pnl, abs=1e-6
    )


def test_comparison_reports_three_market_regimes_and_cost_model():
    result = compare_strategies(
        candles(), config(), ["indicator_rsi", "indicator_macd"]
    )
    assert len(result["results"]) == 2
    for item in result["results"]:
        assert set(item["by_regime"]) == {"Bullish", "Bearish", "Sideways"}
        assert "fees_paid" in item
    assert result["cost_model"]["commission_pct_per_side"] == 0.1


def test_invalid_cost_parameters_are_rejected():
    with pytest.raises(ValueError):
        run_strategy_backtest(candles(), config(commission_pct=-1), "indicator_rsi")


def test_custom_exit_rule_closes_on_next_candle_open():
    spec = {
        "entry": {"logic": "AND", "conditions": [
            {"indicator": "RSI", "operator": "lt", "value": 101},
            {"indicator": "close", "operator": "lt", "value": 120},
        ]},
        "exit": {"logic": "AND", "conditions": [
            {"indicator": "close", "operator": "gt", "value": 120}
        ]},
    }
    result = run_strategy_backtest(candles(), config(), "custom", spec)
    assert result.total_trades >= 1
    assert any(t["exit_reason"] == "strategy_exit" for t in result.trades)
