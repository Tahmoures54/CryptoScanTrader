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



def test_ohlcv_validation_rejects_duplicate_and_out_of_order_timestamps():
    duplicate = candles()
    duplicate.loc[10, "timestamp"] = duplicate.loc[9, "timestamp"]
    with pytest.raises(ValueError, match="duplicate"):
        run_strategy_backtest(duplicate, config(), "custom", always_enter_custom())

    unordered = candles()
    unordered.loc[10, "timestamp"], unordered.loc[11, "timestamp"] = (
        unordered.loc[11, "timestamp"], unordered.loc[10, "timestamp"]
    )
    with pytest.raises(ValueError, match="chronological"):
        run_strategy_backtest(unordered, config(), "custom", always_enter_custom())


def test_ohlcv_validation_rejects_impossible_ranges_and_negative_volume():
    impossible = candles()
    impossible.loc[25, "high"] = impossible.loc[25, "low"] - 1
    with pytest.raises(ValueError, match="high/low"):
        run_strategy_backtest(impossible, config(), "custom", always_enter_custom())

    negative_volume = candles()
    negative_volume.loc[25, "volume"] = -1
    with pytest.raises(ValueError, match="negative"):
        run_strategy_backtest(negative_volume, config(), "custom", always_enter_custom())


def test_walk_forward_uses_sequential_holdout_folds():
    from backtesting.strategy_research import walk_forward_validate

    report = walk_forward_validate(
        candles(520), config(), "custom", always_enter_custom(), test_bars=50
    )
    assert report["fold_count"] == 6
    assert report["total_test_trades"] >= 2
    assert report["folds"][0]["test_end"] < report["folds"][1]["test_start"]
    assert report["method"] == "anchored chronological walk-forward"


def test_walk_forward_rejects_insufficient_holdout_data():
    from backtesting.strategy_research import walk_forward_validate

    with pytest.raises(ValueError, match="one walk-forward fold"):
        walk_forward_validate(candles(250), config(), "custom", always_enter_custom(), test_bars=50)


def test_cost_sensitivity_reuses_strategy_under_higher_execution_costs():
    from backtesting.strategy_research import cost_sensitivity_analysis

    report = cost_sensitivity_analysis(
        candles(), config(), "custom",
        commission_multipliers=(1, 2), slippage_multipliers=(1, 2),
        custom_strategy=always_enter_custom(),
    )
    assert len(report["scenarios"]) == 4
    base = next(s for s in report["scenarios"]
                if s["commission_multiplier"] == 1 and s["slippage_multiplier"] == 1)
    stressed = next(s for s in report["scenarios"]
                    if s["commission_multiplier"] == 2 and s["slippage_multiplier"] == 2)
    assert stressed["net_return_pct"] < base["net_return_pct"]


def test_strategy_ranking_excludes_insufficient_trade_samples():
    result = compare_strategies(
        candles(), config(), ["indicator_rsi", "indicator_macd"]
    )
    assert result["ranking_min_trades"] == 10
    assert all(item["trades"] >= 10 for item in result["ranking"])
    assert all(item["trades"] < 10 for item in result["ranking_excluded"])



def test_walk_forward_rejects_overlapping_holdout_windows():
    from backtesting.strategy_research import walk_forward_validate

    with pytest.raises(ValueError, match="prevent overlapping"):
        walk_forward_validate(
            candles(520), config(), "custom", always_enter_custom(),
            test_bars=50, step_bars=25,
        )
