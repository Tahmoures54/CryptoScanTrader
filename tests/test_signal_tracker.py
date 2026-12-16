"""Regression tests for the current SignalTracker v4.5 public helpers."""
from signal_tracker import SignalTracker


def test_asset_key_priority():
    assert SignalTracker._get_asset_key({"Slug": "bitcoin", "Symbol": "BTC"}) == "cg:bitcoin"
    assert SignalTracker._get_asset_key({"Symbol": "ETH"}) == "sym:ETH"


def test_safe_float_or_zero():
    assert SignalTracker._safe_float_or_zero(None) == 0.0
    assert SignalTracker._safe_float_or_zero("12.5") == 12.5


def test_long_take_profit_reports_net_pnl():
    risk = {
        "take_profit_pct": 10.0,
        "stop_loss_pct": 5.0,
        "trailing_stop_enabled": False,
        "reverse_signal_exit_enabled": False,
        "trading_fee_pct": 0.1,
    }
    result = SignalTracker._evaluate_open_trade(
        "long", 100.0, 111.0, None, "", risk, 1.0
    )
    assert result["should_close"] is True
    assert result["exit_reason"] == "Take Profit"
    assert result["pnl_pct"] == SignalTracker._compute_net_pnl_pct(
        "long", 100.0, 110.0, 0.1
    )


def test_long_stop_loss_reports_net_pnl():
    risk = {
        "take_profit_pct": 10.0,
        "stop_loss_pct": 5.0,
        "trailing_stop_enabled": False,
        "reverse_signal_exit_enabled": False,
        "trading_fee_pct": 0.1,
    }
    result = SignalTracker._evaluate_open_trade(
        "long", 100.0, 94.0, None, "", risk, 1.0
    )
    assert result["should_close"] is True
    assert result["exit_reason"] == "Stop Loss"
    assert result["pnl_pct"] == SignalTracker._compute_net_pnl_pct(
        "long", 100.0, 95.0, 0.1
    )


def test_short_take_profit_and_stop_loss():
    risk = {
        "take_profit_pct": 10.0,
        "stop_loss_pct": 5.0,
        "trailing_stop_enabled": False,
        "reverse_signal_exit_enabled": False,
        "trading_fee_pct": 0.1,
    }
    take = SignalTracker._evaluate_open_trade(
        "short", 100.0, 89.0, None, "", risk, 1.0
    )
    stop = SignalTracker._evaluate_open_trade(
        "short", 100.0, 106.0, None, "", risk, 1.0
    )
    assert take["exit_reason"] == "Take Profit"
    assert take["pnl_pct"] == SignalTracker._compute_net_pnl_pct(
        "short", 100.0, 90.0, 0.1
    )
    assert stop["exit_reason"] == "Stop Loss"
    assert stop["pnl_pct"] == SignalTracker._compute_net_pnl_pct(
        "short", 100.0, 105.0, 0.1
    )


def test_reverse_signal_exit_requires_trending_adx():
    risk = {
        "take_profit_pct": 10.0,
        "stop_loss_pct": 5.0,
        "trailing_stop_enabled": False,
        "reverse_signal_exit_enabled": True,
        "trading_fee_pct": 0.1,
        "adx": 30.0,
    }
    result = SignalTracker._evaluate_open_trade(
        "long", 100.0, 102.0, None, "Strong Sell", risk, 1.0
    )
    assert result["should_close"] is True
    assert result["exit_reason"] == "Signal Exit"


def test_trailing_stop_only_moves_in_favorable_direction():
    risk = {
        "take_profit_pct": 20.0,
        "stop_loss_pct": 5.0,
        "trailing_stop_enabled": True,
        "trailing_activation_pct": 5.0,
        "trailing_distance_pct": 2.0,
        "reverse_signal_exit_enabled": False,
    }
    result = SignalTracker._evaluate_open_trade(
        "long", 100.0, 106.0, None, "", risk, 1.0
    )
    assert result["should_close"] is False
    assert result["new_sl"] > 100.0
