"""Regression tests for safe Binance entry cancellation and OCO coverage."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import trading.trader as trader_module
from trading.trader import TradingBot


def _bot(tmp_path, monkeypatch, fill_qty=1.0, status="closed", fill_price=101.0):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(
        exchange="binance",
        testnet=True,
        quote_currency="USDT",
        risk_per_trade=2.0,
        stop_loss_percent=2.0,
        take_profit_percent=5.0,
        position_size_mode="fixed",
        fixed_position_quote=100.0,
        trailing_distance_pct=1.5,
        max_open_positions=3,
    )
    bot.exchange = SimpleNamespace(
        get_open_orders=Mock(return_value=[]),
        get_ticker=Mock(return_value={"ask": 100.0, "last": 100.0}),
        get_balance=Mock(return_value=1000.0),
        place_order=Mock(return_value={
            "order_id": "entry-1",
            "executed_price": fill_price,
            "executed_qty": fill_qty,
            "status": status,
        }),
        cancel_order=Mock(return_value={"status": "canceled"}),
        get_order_status=Mock(return_value={
            "order_id": "entry-1",
            "executed_price": fill_price,
            "executed_qty": fill_qty,
            "status": "canceled",
        }),
        place_protective_oco=Mock(return_value={
            "order_list_id": "oco-1",
            "status": "EXECUTING",
        }),
        get_protective_oco_status=Mock(return_value={
            "listOrderStatus": "EXECUTING",
            "child_order_statuses": [
                {"order_id": "oco-child-1", "symbol": "BTC/USDT", "status": "NEW", "executed_qty": 0.0},
                {"order_id": "oco-child-2", "symbol": "BTC/USDT", "status": "NEW", "executed_qty": 0.0},
            ],
        }),
    )
    bot.positions = {}
    bot.pending_orders = {}
    bot.recovery_required = False
    bot.lock = threading.RLock()
    bot._order_submission_lock = threading.RLock()
    bot.state_file = tmp_path / "trading_state.json"
    bot.trade_log_file = str(tmp_path / "trades.json")
    bot.current_balance = 1000.0
    bot.total_pnl = 0.0
    bot.emergency_stop = False
    bot.emergency_stop_reason = ""
    bot.daily_risk_date = None
    bot.daily_start_equity = None
    bot.binance_user_stream_state = {
        "connected": True,
        "needs_rest_reconciliation": False,
    }
    monkeypatch.setattr(trader_module, "calculate_position_size", lambda **kwargs: 1.0)
    return bot


def test_direct_entry_installs_exchange_protection(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    with patch("trading.trader.log_trade"):
        bot._open_position("BTC/USDT", "long", {})

    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == 1.0
    position = bot.positions["BTC/USDT"]
    assert position["protection_status"] == "active"
    assert position["entry_price"] == 101.0
    assert position["stop_loss"] == pytest.approx(101.0 * 0.98)
    assert position["take_profit"] == pytest.approx(101.0 * 1.05)


def test_partial_direct_entry_cancels_remainder_and_protects_confirmed_fill(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch, fill_qty=0.4, status="open")
    with patch("trading.trader.log_trade"):
        bot._open_position("BTC/USDT", "long", {})

    bot.exchange.cancel_order.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.get_order_status.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == 0.4
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"
    assert bot.recovery_required is True


def test_confirmed_entry_installs_exchange_protection(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    order = {
        "symbol": "BTC/USDT",
        "stop_loss_price": 98.0,
        "take_profit_price": 105.0,
    }
    with patch("trading.trader.log_trade"):
        bot._execute_confirmed_order(order, 100.0)

    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"
    assert bot.positions["BTC/USDT"]["entry_price"] == 101.0


def test_partial_confirmed_entry_is_protected_while_recovery_lock_stays_active(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch, fill_qty=0.4, status="open")
    order = {
        "symbol": "BTC/USDT",
        "stop_loss_price": 98.0,
        "take_profit_price": 105.0,
    }
    with patch("trading.trader.log_trade"):
        bot._execute_confirmed_order(order, 100.0)

    bot.exchange.cancel_order.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.get_order_status.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == 0.4
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"
    assert bot.recovery_required is True


def test_binance_static_oco_keeps_local_stop_and_target_unchanged(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    bot.config.trailing_stop = True
    bot.config.trailing_activation_pct = 2.0
    bot.config.break_even_pct = 1.5
    bot.exchange.get_ticker.return_value = {"last": 104.0, "close": 104.0}
    bot.positions["BTC/USDT"] = {
        "side": "long", "entry_price": 100.0, "quantity": 1.0,
        "stop_loss": 98.0, "take_profit": 105.0, "highest_price": 100.0,
        "break_even_active": False, "trailing_distance_pct": 1.5,
        "protection_status": "active", "protection_order_list_id": "oco-1",
    }
    bot._check_positions()
    position = bot.positions["BTC/USDT"]
    assert position["stop_loss"] == 98.0
    assert position["take_profit"] == 105.0
    assert position["highest_price"] == 100.0
    assert position["break_even_active"] is False
    assert position["dynamic_stop_management"] == "disabled_static_exchange_oco"
    bot.exchange.place_protective_oco.assert_not_called()



def test_oco_is_not_marked_active_without_two_verified_child_orders(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    bot.exchange.get_protective_oco_status.return_value = {
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTC/USDT", "status": "NEW", "executed_qty": 0.0},
        ],
    }
    with patch("trading.trader.log_trade"):
        bot._open_position("BTC/USDT", "long", {})

    position = bot.positions["BTC/USDT"]
    assert position["protection_status"] == "unknown"
    assert bot.recovery_required is True
    assert position.get("protection_order_list_id") is None


def test_oco_partial_child_fill_is_not_marked_fully_protected(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    bot.exchange.get_protective_oco_status.return_value["child_order_statuses"][0]["status"] = "PARTIALLY_FILLED"
    bot.exchange.get_protective_oco_status.return_value["child_order_statuses"][0]["executed_qty"] = 0.2
    with patch("trading.trader.log_trade"):
        bot._open_position("BTC/USDT", "long", {})

    position = bot.positions["BTC/USDT"]
    assert position["protection_status"] == "unknown"
    assert bot.recovery_required is True
    assert position.get("protection_order_list_id") is None


def test_websocket_disconnect_during_oco_keeps_recovery_lock_active(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    oco_response = {
        "order_list_id": "oco-during-disconnect",
        "status": "EXECUTING",
    }

    def disconnect_before_oco_response(**kwargs):
        bot.mark_binance_user_stream_disconnected("socket_lost_during_oco")
        return oco_response

    bot.exchange.place_protective_oco.side_effect = disconnect_before_oco_response
    with patch("trading.trader.log_trade"):
        bot._open_position("BTC/USDT", "long", {})

    position = bot.positions["BTC/USDT"]
    assert position["protection_status"] == "active"
    assert position["protection_order_list_id"] == "oco-during-disconnect"
    assert bot.recovery_required is True
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True


def test_oco_exchange_exception_is_sanitized_before_persisting_recovery_state(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch)
    secret_marker = "LEAKED_SIGNED_QUERY_VALUE"
    bot.exchange.place_protective_oco.side_effect = RuntimeError(
        f"signature={secret_marker}"
    )
    position = {
        "quantity": 0.4,
        "stop_loss": 98.0,
        "take_profit": 105.0,
    }

    with pytest.raises(RuntimeError):
        bot._install_exchange_protection("BTC/USDT", position)

    protection_intents = [
        item for item in bot.pending_orders.values()
        if item.get("kind") == "binance_spot_oco"
    ]
    assert protection_intents
    assert protection_intents[0]["error"] == "RuntimeError"
    assert secret_marker not in str(bot.state_file.read_text(encoding="utf-8"))
