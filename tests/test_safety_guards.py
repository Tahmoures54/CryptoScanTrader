import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from trading.trader import TradingBot
from trading.binance_user_stream_journal import BinanceUserStreamJournal


def _stateful_bot(tmp_path):
    bot = object.__new__(TradingBot)
    bot.lock = threading.RLock()
    bot._order_submission_lock = threading.RLock()
    bot.state_file = Path(tmp_path) / "trading_state.json"
    bot.binance_user_stream_journal = BinanceUserStreamJournal(
        Path(tmp_path) / "binance_user_stream_events.jsonl"
    )
    bot.positions = {}
    bot.pending_orders = {}
    bot.current_balance = 250.0
    bot.total_pnl = 12.5
    bot.recovery_required = False
    bot.config = SimpleNamespace(max_open_positions=3)
    bot.emergency_stop = False
    bot.emergency_stop_reason = ""
    bot.daily_risk_date = None
    bot.daily_start_equity = None
    return bot


def test_stop_preserves_open_positions_and_pending_orders(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.running = True
    bot._stop_event = threading.Event()
    bot.thread = None
    bot.positions = {"BTC/USDT": {"quantity": 0.01, "side": "long"}}
    bot.pending_orders = {"order-1": {"symbol": "ETH/USDT"}}
    bot._last_entry_attempt_ts = {"BTC/USDT": 123.0}

    bot.stop()

    assert bot.running is False
    assert bot.positions["BTC/USDT"]["quantity"] == 0.01
    assert "order-1" in bot.pending_orders
    assert bot._last_entry_attempt_ts == {}
    assert bot.state_file.exists()


def test_persistent_state_is_recovered_and_requires_reconciliation(tmp_path):
    first = _stateful_bot(tmp_path)
    first.positions = {"BTC/USDT": {"quantity": 0.2, "entry_price": 50000.0}}
    first.pending_orders = {"p1": {"symbol": "ETH/USDT"}}
    first._persist_state()

    restored = _stateful_bot(tmp_path)
    restored.positions = {}
    restored.pending_orders = {}
    restored._load_persistent_state()

    assert restored.positions["BTC/USDT"]["quantity"] == 0.2
    assert restored.pending_orders["p1"]["symbol"] == "ETH/USDT"
    assert restored.recovery_required is True
    with pytest.raises(RuntimeError, match="manually reconciled"):
        restored.start()


def test_persisted_state_is_written_atomically(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.positions = {"BTC/USDT": {"quantity": 0.1}}
    bot._persist_state()

    payload = json.loads(bot.state_file.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["positions"]["BTC/USDT"]["quantity"] == 0.1
    assert not bot.state_file.with_suffix(".json.tmp").exists()


def test_confirmed_order_uses_exchange_fill_not_signal_price(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance.return_value = 1000.0
    bot.exchange.place_order.return_value = {
        "order_id": "entry-1",
        "client_order_id": "cs-entry-1",
        "status": "closed",
        "executed_qty": 0.25,
        "executed_price": 101.75,
    }
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        risk_per_trade=1.0,
        stop_loss_percent=2.0,
        position_size_mode="fixed",
        fixed_position_quote=100.0,
        trailing_distance_pct=1.5,
    )
    bot.learning_enabled = False
    bot.learner = None
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.calculate_position_size", return_value=0.25), patch(
        "trading.trader.log_trade"
    ):
        bot._execute_confirmed_order(
            {
                "symbol": "BTC/USDT",
                "stop_loss_price": 98.0,
                "take_profit_price": 110.0,
            },
            current_price=100.0,
        )

    position = bot.positions["BTC/USDT"]
    assert position["entry_price"] == 101.75
    assert position["quantity"] == 0.25
    assert position["entry_order_id"] == "entry-1"
    assert position["entry_client_order_id"] == "cs-entry-1"
    assert position["entry_executed_qty"] == 0.25
    assert bot.state_file.exists()


def test_partial_entry_fill_blocks_new_trading_until_reconciled(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance.return_value = 1000.0
    bot.exchange.place_order.return_value = {
        "order_id": "entry-partial",
        "status": "open",
        "executed_qty": 0.1,
        "executed_price": 101.0,
    }
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        risk_per_trade=1.0,
        stop_loss_percent=2.0,
        position_size_mode="fixed",
        fixed_position_quote=100.0,
        trailing_distance_pct=1.5,
    )
    bot.learning_enabled = False
    bot.learner = None
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.calculate_position_size", return_value=0.25), patch(
        "trading.trader.log_trade"
    ):
        bot._execute_confirmed_order(
            {
                "symbol": "BTC/USDT",
                "stop_loss_price": 98.0,
                "take_profit_price": 110.0,
            },
            current_price=100.0,
        )

    assert bot.positions["BTC/USDT"]["quantity"] == 0.1
    assert bot.recovery_required is True
    assert any(value["status"] == "partial_fill_review" for value in bot.pending_orders.values())
    assert bot.state_file.exists()


def test_live_exchange_is_blocked_until_recovery_and_protection_exist(monkeypatch):
    monkeypatch.setenv("CRYPTOSCANNER_ALLOW_LIVE_TRADING", "1")
    bot = object.__new__(TradingBot)

    class Config:
        exchange = "binance"
        quote_currency = "USDT"
        testnet = False

    bot.config = Config()

    with pytest.raises(RuntimeError, match="durable position recovery"):
        bot._init_exchange()



def test_order_submission_timeout_persists_unknown_intent_and_blocks_restart(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_order.side_effect = TimeoutError("network timeout after submit")
    with pytest.raises(TimeoutError):
        bot._submit_order_with_intent("BTC/USDT", "buy", 0.1, "entry")

    assert bot.recovery_required is True
    assert len(bot.pending_orders) == 1
    intent = next(iter(bot.pending_orders.values()))
    assert intent["status"] == "submission_unknown"
    assert intent["client_order_id"].startswith("cs-")
    assert bot.state_file.exists()

    restored = _stateful_bot(tmp_path)
    restored._load_persistent_state()
    assert restored.recovery_required is True
    with pytest.raises(RuntimeError, match="manually reconciled"):
        restored.start()


def test_recovery_inspection_matches_client_order_id_without_unlocking(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {"BTC/USDT": {"quantity": 0.2, "entry_price": 50000}}
    bot.pending_orders = {
        "entry-intent-cs-abc": {
            "symbol": "ETH/USDT",
            "side": "buy",
            "client_order_id": "cs-abc",
            "status": "submission_unknown",
        }
    }
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balances.return_value = {"BTC": 0.2, "USDT": 100.0}
    bot.exchange.get_open_orders.return_value = [{
        "order_id": "exchange-1",
        "client_order_id": "cs-abc",
        "symbol": "ETH/USDT",
        "side": "buy",
        "status": "open",
        "executed_qty": 0.0,
        "type": "limit",
    }]
    bot.exchange.get_order_history.return_value = []

    report = bot.inspect_recovery()

    assert report["complete"] is True
    assert report["pending_orders"][0]["match"] == "exact_exchange_order_match"
    assert report["positions"][0]["balance_is_attributable_to_bot"] is False
    assert report["automatic_clear"] is False
    assert bot.recovery_required is True


def test_recovery_inspection_attributes_tracked_position_to_entry_order_history(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.15,
            "entry_price": 50000.0,
            "entry_order_id": "entry-exchange-7",
            "entry_client_order_id": "cs-entry-7",
            "entry_executed_qty": 0.2,
        }
    }
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.15, "USDT": 100.0},
        "used": {},
        "total": {"BTC": 0.15, "USDT": 100.0},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = [{
        "order_id": "entry-exchange-7",
        "client_order_id": "cs-entry-7",
        "symbol": "BTC/USDT",
        "side": "buy",
        "status": "closed",
        "executed_qty": 0.2,
        "executed_price": 50000.0,
    }]

    report = bot.inspect_recovery()

    entry = report["positions"][0]["entry_order"]
    assert entry["status"] == "matched"
    assert entry["verified"] is True
    assert entry["executed_qty"] == 0.2
    assert entry["recorded_entry_executed_qty"] == 0.2
    assert entry["exchange_entry_executed_qty"] == 0.2
    assert entry["quantity_matches"] is True
    assert bot.recovery_required is True
    assert report["automatic_clear"] is False


def test_recovery_inspection_flags_entry_fill_quantity_mismatch(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.15,
            "entry_price": 50000.0,
            "entry_order_id": "entry-exchange-8",
            "entry_client_order_id": "cs-entry-8",
            "entry_executed_qty": 0.2,
        }
    }
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.15}, "used": {}, "total": {"BTC": 0.15},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = [{
        "order_id": "entry-exchange-8",
        "client_order_id": "cs-entry-8",
        "symbol": "BTC/USDT",
        "side": "buy",
        "status": "closed",
        "executed_qty": 0.25,
        "executed_price": 50000.0,
    }]

    report = bot.inspect_recovery()

    entry = report["positions"][0]["entry_order"]
    assert entry["status"] == "entry_quantity_mismatch"
    assert entry["quantity_matches"] is False
    assert entry["verified"] is False
    assert any("Entry executed quantity mismatch" in error for error in report["errors"])
    assert bot.recovery_required is True
    assert report["automatic_clear"] is False


def test_recovery_inspection_requires_exchange_entry_quantity(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.15,
            "entry_price": 50000.0,
            "entry_order_id": "entry-exchange-9",
            "entry_client_order_id": "cs-entry-9",
            "entry_executed_qty": 0.2,
        }
    }
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.15}, "used": {}, "total": {"BTC": 0.15},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = [{
        "order_id": "entry-exchange-9",
        "client_order_id": "cs-entry-9",
        "symbol": "BTC/USDT",
        "side": "buy",
        "status": "closed",
        "executed_price": 50000.0,
    }]

    report = bot.inspect_recovery()

    entry = report["positions"][0]["entry_order"]
    assert entry["status"] == "entry_quantity_unverifiable"
    assert entry["quantity_matches"] is None
    assert entry["verified"] is False
    assert any("Entry executed quantity could not be verified" in error for error in report["errors"])
    assert bot.recovery_required is True
    assert report["automatic_clear"] is False


def test_recovery_inspection_fails_closed_when_history_unavailable(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.pending_orders = {
        "entry-1": {"symbol": "BTC/USDT", "client_order_id": "cs-1"}
    }
    bot.positions = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balances.return_value = {"USDT": 100.0}
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.side_effect = RuntimeError("history unavailable")

    report = bot.inspect_recovery()

    assert report["complete"] is False
    assert report["errors"]
    assert bot.recovery_required is True
    assert report["automatic_clear"] is False


def test_recovery_report_does_not_infer_position_ownership_from_balance(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {"BTC/USDT": {"quantity": 0.1}}
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.1},
        "used": {},
        "total": {"BTC": 0.1},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []

    report = bot.inspect_recovery()

    assert report["positions"][0]["exchange_free_base_balance"] == 0.1
    assert report["positions"][0]["balance_is_attributable_to_bot"] is False
    assert bot.recovery_required is True


def test_operator_recovery_review_is_audited_without_unlocking(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.recovery_report = {
        "complete": True,
        "pending_orders": [{"match": "exact_exchange_order_match"}],
        "positions": [{"symbol": "BTC/USDT"}],
    }

    result = bot.record_recovery_review(
        "operator-1",
        "Checked the exchange order and position directly; protection still needs verification.",
    )

    audit_file = Path(result["audit_file"])
    records = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["operator"] == "operator-1"
    assert records[0]["pending_order_count"] == 1
    assert records[0]["position_count"] == 1
    assert records[0]["trading_unlocked"] is False
    assert bot.recovery_required is True


def test_operator_recovery_review_requires_identity_and_notes(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_report = {"complete": False, "pending_orders": [], "positions": []}

    with pytest.raises(ValueError, match="identity and review notes"):
        bot.record_recovery_review("", "Reviewed")



def test_binance_entry_requires_confirmed_and_persisted_oco_protection(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_protective_oco.return_value = {
        "order_list_id": "98765",
        "client_order_id": "cs-oco-test",
        "status": "EXECUTING",
    }
    bot.exchange.get_protective_oco_status.return_value = {
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
        ],
    }
    position = {
        "quantity": 0.02,
        "stop_loss": 62000.0,
        "take_profit": 70000.0,
    }

    bot._install_exchange_protection("BTC/USDT", position)

    assert position["protection_status"] == "active"
    assert position["protection_order_list_id"] == "98765"
    assert bot.pending_orders == {}
    assert bot.recovery_required is False
    persisted = json.loads(bot.state_file.read_text(encoding="utf-8"))
    assert persisted["pending_orders"] == {}


def test_binance_entry_blocks_trading_when_oco_submission_is_ambiguous(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_protective_oco.side_effect = TimeoutError("response lost")
    position = {
        "quantity": 0.02,
        "stop_loss": 62000.0,
        "take_profit": 70000.0,
    }

    with pytest.raises(TimeoutError):
        bot._install_exchange_protection("BTC/USDT", position)

    assert bot.recovery_required is True
    assert position["protection_status"] == "unknown"
    assert any(
        item["status"] == "protection_submission_unknown"
        for item in bot.pending_orders.values()
    )


def test_binance_manual_close_cancels_oco_before_market_sell(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-1",
        "status": "closed",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
    }
    bot.exchange.get_balance.return_value = 100.0
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
            "trade_id": "trade-1",
        }
    }
    bot.learning_enabled = False
    bot.learner = None
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    bot.exchange.cancel_protective_oco.assert_called_once_with("BTC/USDT", "98765")
    bot.exchange.get_protective_oco_status.assert_called_once_with("BTC/USDT", "98765")
    bot.exchange.place_order.assert_called_once()
    assert "BTC/USDT" not in bot.positions


def test_binance_manual_close_refuses_second_sell_if_oco_child_filled(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "FILLED", "executed_qty": 0.02},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }

    bot._close_position("BTC/USDT", reason="manual")

    bot.exchange.place_order.assert_not_called()
    assert bot.recovery_required is True
    assert bot.positions["BTC/USDT"]["protection_status"] == "cancel_unknown"
    assert bot.positions["BTC/USDT"]["protection_order_list_id"] == "98765"


def test_binance_manual_close_halts_if_oco_cancel_is_ambiguous(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.side_effect = TimeoutError("cancel response lost")
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }

    bot._close_position("BTC/USDT", reason="manual")

    assert bot.recovery_required is True
    bot.exchange.place_order.assert_not_called()
    assert bot.positions["BTC/USDT"]["protection_status"] == "cancel_unknown"


def test_daily_equity_includes_tracked_spot_holdings(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance.return_value = 900.0
    bot.exchange.get_ticker.return_value = {"last": 100.0}
    bot.positions = {"BTC/USDT": {"quantity": 1.0, "entry_price": 100.0}}
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        max_drawdown_percent=5.0,
        trading_fee_pct=0.1,
    )
    bot.daily_risk_date = __import__("datetime").datetime.now().date().isoformat()
    bot.daily_start_equity = 1000.0

    assert bot._check_daily_drawdown() is False
    assert bot.emergency_stop is False


def test_daily_loss_limit_persists_emergency_stop(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance.return_value = 700.0
    bot.exchange.get_ticker.return_value = {"last": 100.0}
    bot.positions = {"BTC/USDT": {"quantity": 1.0, "entry_price": 100.0}}
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        max_drawdown_percent=10.0,
        trading_fee_pct=0.1,
    )
    bot.daily_risk_date = __import__("datetime").datetime.now().date().isoformat()
    bot.daily_start_equity = 1000.0

    assert bot._check_daily_drawdown() is True
    assert bot.emergency_stop is True
    assert bot.emergency_stop_reason == "daily_loss_limit"

    restored = _stateful_bot(tmp_path)
    restored._load_persistent_state()
    assert restored.emergency_stop is True
    assert restored.emergency_stop_reason == "daily_loss_limit"


def test_emergency_stop_blocks_entries_but_allows_exit_orders(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(max_open_positions=3)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_order.return_value = {
        "order_id": "exit-1",
        "status": "closed",
        "executed_qty": 0.1,
        "executed_price": 100.0,
    }
    bot.emergency_stop_trading("operator")

    with pytest.raises(RuntimeError, match="Emergency stop"):
        bot._submit_order_with_intent("ETH/USDT", "buy", 0.1, "entry")
    assert bot.exchange.place_order.call_count == 0

    result, _ = bot._submit_order_with_intent("BTC/USDT", "sell", 0.1, "close")
    assert result["order_id"] == "exit-1"
    assert bot.exchange.place_order.call_count == 1


def test_order_boundary_enforces_maximum_positions(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(max_open_positions=1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []

    bot.positions = {"BTC/USDT": {"quantity": 0.1, "side": "long"}}
    with pytest.raises(RuntimeError, match="Maximum open-position limit"):
        bot._submit_order_with_intent("ETH/USDT", "buy", 0.1, "entry")

    bot.exchange.place_order.assert_not_called()


def test_binance_partial_close_reinstalls_oco_for_residual_position(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-partial",
        "status": "closed",
        "executed_qty": 0.01,
        "executed_price": 65000.0,
        "fee": {"cost": 0.65, "currency": "USDT"},
    }
    bot.exchange.place_protective_oco.return_value = {
        "order_list_id": "98766",
        "client_order_id": "cs-oco-residual",
        "status": "EXECUTING",
    }
    bot.exchange.get_protective_oco_status.side_effect = [
        {
            "orderListId": "98765",
            "listOrderStatus": "ALL_DONE",
            "child_order_statuses": [
                {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
                {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            ],
        },
        {
            "orderListId": "98766",
            "listOrderStatus": "EXECUTING",
            "child_order_statuses": [
                {"order_id": "oco-residual-child-1", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
                {"order_id": "oco-residual-child-2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            ],
        },
    ]
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
            "trade_id": "trade-partial",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    position = bot.positions["BTC/USDT"]
    assert position["quantity"] == pytest.approx(0.01)
    assert position["protection_status"] == "active"
    assert position["protection_order_list_id"] == "98766"
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == pytest.approx(0.01)
    assert bot.recovery_required is True
    assert any(item.get("status") == "partial_close_review" for item in bot.pending_orders.values())


def test_binance_partial_close_nonterminal_order_does_not_reinstall_oco(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-open",
        "status": "open",
        "executed_qty": 0.01,
        "executed_price": 65000.0,
        "fee": {"cost": 0.65, "currency": "USDT"},
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    assert bot.positions["BTC/USDT"]["quantity"] == pytest.approx(0.02)
    assert bot.positions["BTC/USDT"]["protection_status"] == "close_order_nonterminal"
    assert bot.total_pnl == pytest.approx(12.5)
    bot.exchange.place_protective_oco.assert_not_called()
    assert bot.recovery_required is True


def test_emergency_stop_does_not_block_real_position_exit_path(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-exit",
        "status": "closed",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot.emergency_stop_trading("operator")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="stop_loss")

    assert "BTC/USDT" not in bot.positions
    bot.exchange.cancel_protective_oco.assert_called_once_with("BTC/USDT", "98765")
    bot.exchange.place_order.assert_called_once()
    assert bot.emergency_stop is True


def test_recovery_report_verifies_recorded_oco_and_free_locked_total_balances(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.02,
            "entry_price": 64000.0,
            "protection_order_list_id": "98765",
        }
    }
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT", exchange="binance")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.005, "USDT": 100.0},
        "used": {"BTC": 0.015, "USDT": 0.0},
        "total": {"BTC": 0.02, "USDT": 100.0},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []
    bot.exchange.get_open_protective_ocos.return_value = [
        {"orderListId": 98765, "listOrderStatus": "EXECUTING"}
    ]
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": [
            {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }

    report = bot.inspect_recovery()

    position = report["positions"][0]
    assert report["complete"] is True
    assert position["exchange_free_base_balance"] == pytest.approx(0.005)
    assert position["exchange_locked_base_balance"] == pytest.approx(0.015)
    assert position["exchange_total_base_balance"] == pytest.approx(0.02)
    assert position["protective_oco"]["verified"] is True
    assert position["protective_oco"]["status"] == "EXECUTING"
    assert report["automatic_clear"] is False
    assert bot.recovery_required is True


def test_close_timeout_after_oco_cancel_marks_position_unprotected(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.side_effect = TimeoutError("close response lost")
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }

    bot._close_position("BTC/USDT", reason="manual")

    assert bot.recovery_required is True
    assert bot.positions["BTC/USDT"]["protection_status"] == "close_submission_unknown"
    assert "protection_order_list_id" not in bot.positions["BTC/USDT"]
    assert any(item["status"] == "submission_unknown" for item in bot.pending_orders.values())


def test_restart_recovery_does_not_treat_inactive_oco_as_protected(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", quote_currency="USDT")
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.02,
            "entry_price": 64000.0,
            "protection_order_list_id": "98765",
            "protection_status": "active",
        }
    }
    bot._persist_state()

    restored = _stateful_bot(tmp_path)
    restored.config = SimpleNamespace(exchange="binance", quote_currency="USDT")
    restored._load_persistent_state()
    restored.exchange = Mock()
    restored.exchange.get_open_orders.return_value = []
    restored.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.0, "USDT": 100.0},
        "used": {},
        "total": {"BTC": 0.0, "USDT": 100.0},
    }
    restored.exchange.get_open_orders.return_value = []
    restored.exchange.get_order_history.return_value = []
    restored.exchange.get_open_protective_ocos.return_value = []
    restored.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "listOrderStatus": "ALL_DONE",
        "orders": [],
    }

    inactive_report = restored.inspect_recovery()

    assert inactive_report["complete"] is False
    assert inactive_report["positions"][0]["protective_oco"]["verified"] is True
    assert inactive_report["positions"][0]["protective_oco"]["active"] is False
    assert restored.recovery_required is True

    restored.exchange.get_open_protective_ocos.return_value = [{
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
    }]
    restored.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": [
            {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }
    active_report = restored.inspect_recovery()

    assert active_report["complete"] is True
    assert active_report["positions"][0]["protective_oco"]["active"] is True
    assert active_report["automatic_clear"] is False
    assert restored.recovery_required is True


def test_binance_entry_does_not_mark_inactive_oco_as_protected(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_protective_oco.return_value = {
        "order_list_id": "98765",
        "client_order_id": "cs-oco-test",
        "status": "ALL_DONE",
    }
    position = {
        "quantity": 0.02,
        "stop_loss": 62000.0,
        "take_profit": 70000.0,
    }

    with pytest.raises(RuntimeError, match="not confirmed active"):
        bot._install_exchange_protection("BTC/USDT", position)

    assert bot.recovery_required is True
    assert position["protection_status"] == "unknown"
    assert "protection_order_list_id" not in position
    assert any(
        item["status"] == "protection_submission_unknown"
        for item in bot.pending_orders.values()
    )


def test_full_quantity_close_with_nonterminal_status_keeps_position_and_pnl(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-still-open",
        "status": "open",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }

    bot._close_position("BTC/USDT", reason="manual")

    assert bot.positions["BTC/USDT"]["quantity"] == pytest.approx(0.02)
    assert bot.positions["BTC/USDT"]["protection_status"] == "close_order_nonterminal"
    assert bot.total_pnl == pytest.approx(12.5)
    assert bot.recovery_required is True
    assert any(item["status"] == "execution_unknown" for item in bot.pending_orders.values())


def test_terminal_canceled_partial_close_reprotects_confirmed_residual(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": "98765",
        "listOrderStatus": "ALL_DONE",
        "child_order_statuses": [
            {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
        ],
    }
    bot.exchange.place_order.return_value = {
        "order_id": "sell-canceled-partial",
        "status": "canceled",
        "executed_qty": 0.01,
        "executed_price": 65000.0,
        "fee": {"cost": 0.65, "currency": "USDT"},
    }
    bot.exchange.place_protective_oco.return_value = {
        "order_list_id": "98766",
        "client_order_id": "cs-oco-residual",
        "status": "EXECUTING",
    }
    bot.exchange.get_protective_oco_status.side_effect = [
        {
            "orderListId": "98765",
            "listOrderStatus": "ALL_DONE",
            "child_order_statuses": [
                {"order_id": "oco-child-1", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
                {"order_id": "oco-child-2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
            ],
        },
        {
            "orderListId": "98766",
            "listOrderStatus": "EXECUTING",
            "child_order_statuses": [
                {"order_id": "oco-residual-child-1", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
                {"order_id": "oco-residual-child-2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            ],
        },
    ]
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "entry_fee_quote": 1.28,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    assert bot.positions["BTC/USDT"]["quantity"] == pytest.approx(0.01)
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"
    assert bot.positions["BTC/USDT"]["protection_order_list_id"] == "98766"
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == pytest.approx(0.01)
    assert bot.recovery_required is True


def test_recovery_reports_untracked_open_protective_oco_without_canceling_it(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {"BTC/USDT": {"quantity": 0.02, "protection_order_list_id": "98765"}}
    bot.pending_orders = {}
    bot.config = SimpleNamespace(exchange="binance", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {"free": {}, "used": {}, "total": {}}
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []
    bot.exchange.get_open_protective_ocos.return_value = [
        {"orderListId": 98765, "symbol": "BTCUSDT", "listOrderStatus": "EXECUTING"},
        {"orderListId": 22222, "symbol": "ETHUSDT", "listOrderStatus": "EXECUTING"},
    ]
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": [
            {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }

    report = bot.inspect_recovery()

    assert report["complete"] is False
    assert report["untracked_open_protective_order_lists"] == [{
        "order_list_id": "22222",
        "symbol": "ETHUSDT",
        "status": "EXECUTING",
        "tracked_position_match": False,
        "operator_review_required": True,
    }]
    assert any("Untracked open protective OCO" in error for error in report["errors"])
    bot.exchange.cancel_protective_oco.assert_not_called()
    assert bot.recovery_required is True


def test_recovery_requires_recorded_oco_to_exist_in_open_list_snapshot(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {"BTC/USDT": {"quantity": 0.02, "protection_order_list_id": "98765"}}
    bot.pending_orders = {}
    bot.config = SimpleNamespace(exchange="binance", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {"free": {}, "used": {}, "total": {}}
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []
    bot.exchange.get_open_protective_ocos.return_value = []
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": [
            {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }

    report = bot.inspect_recovery()

    protection = report["positions"][0]["protective_oco"]
    assert report["complete"] is False
    assert protection["verified"] is True
    assert protection["present_in_open_oco_lists"] is False
    assert protection["active"] is False
    assert any("absent from the exchange open-list snapshot" in error for error in report["errors"])
    assert bot.recovery_required is True


def test_recovery_rejects_protective_oco_symbol_mismatch(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {"BTC/USDT": {"quantity": 0.02, "protection_order_list_id": "98765"}}
    bot.pending_orders = {}
    bot.config = SimpleNamespace(exchange="binance", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {"free": {}, "used": {}, "total": {}}
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []
    bot.exchange.get_open_protective_ocos.return_value = [
        {"orderListId": 98765, "symbol": "ETHUSDT", "listOrderStatus": "EXECUTING"}
    ]
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "symbol": "ETHUSDT",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": [
            {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }

    report = bot.inspect_recovery()

    protection = report["positions"][0]["protective_oco"]
    assert report["complete"] is False
    assert protection["present_in_open_oco_lists"] is True
    assert protection["symbol_matches"] is False
    assert protection["active"] is False
    assert any("symbol mismatch" in error for error in report["errors"])
    assert bot.recovery_required is True



def _oco_recovery_report_for_child_states(tmp_path, child_states):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.02,
            "entry_price": 64000.0,
            "protection_order_list_id": "98765",
        }
    }
    bot.pending_orders = {}
    bot.config = SimpleNamespace(quote_currency="USDT", exchange="binance")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.0, "USDT": 100.0},
        "used": {"BTC": 0.02, "USDT": 0.0},
        "total": {"BTC": 0.02, "USDT": 100.0},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = []
    bot.exchange.get_open_protective_ocos.return_value = [{
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
    }]
    bot.exchange.get_protective_oco_status.return_value = {
        "orderListId": 98765,
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 1}, {"orderId": 2}],
        "child_order_statuses": child_states,
    }
    return bot, bot.inspect_recovery()


def test_recovery_flags_filled_oco_child_with_live_sibling(tmp_path):
    bot, report = _oco_recovery_report_for_child_states(tmp_path, [
        {"order_id": "1", "symbol": "BTCUSDT", "status": "FILLED", "executed_qty": 0.02},
        {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
    ])

    protection = report["positions"][0]["protective_oco"]
    assert report["complete"] is False
    assert protection["active"] is False
    assert protection["execution_state"] == "sibling_live_after_fill"
    assert any("sibling remains live" in error for error in report["errors"])
    bot.exchange.cancel_protective_oco.assert_not_called()
    assert bot.recovery_required is True


def test_recovery_reports_filled_oco_and_terminal_sibling_for_operator_review(tmp_path):
    bot, report = _oco_recovery_report_for_child_states(tmp_path, [
        {"order_id": "1", "symbol": "BTCUSDT", "status": "FILLED", "executed_qty": 0.02},
        {"order_id": "2", "symbol": "BTCUSDT", "status": "CANCELED", "executed_qty": 0.0},
    ])

    protection = report["positions"][0]["protective_oco"]
    assert report["complete"] is False
    assert protection["active"] is False
    assert protection["execution_state"] == "completed_fill_pending_position_reconciliation"
    assert any("completed a fill" in error for error in report["errors"])
    bot.exchange.cancel_protective_oco.assert_not_called()
    assert bot.recovery_required is True


def test_recovery_marks_partial_oco_child_fill_as_ambiguous_exposure(tmp_path):
    bot, report = _oco_recovery_report_for_child_states(tmp_path, [
        {"order_id": "1", "symbol": "BTCUSDT", "status": "PARTIALLY_FILLED", "executed_qty": 0.005},
        {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
    ])

    protection = report["positions"][0]["protective_oco"]
    assert report["complete"] is False
    assert protection["active"] is False
    assert protection["execution_state"] == "partial_fill_operator_review_required"
    assert any("partial child fill" in error for error in report["errors"])
    bot.exchange.cancel_protective_oco.assert_not_called()
    assert bot.recovery_required is True


def test_tracked_oco_stream_event_blocks_trading_until_rest_reconciliation(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(
        max_open_positions=3, exchange="binance", testnet=True
    )
    bot.binance_user_stream_state = {
        "connected": False,
        "last_event_at": None,
        "last_event_time": None,
        "last_disconnect_at": None,
        "disconnect_reason": None,
        "needs_rest_reconciliation": False,
        "orders": {},
        "order_lists": {},
        "seen_event_ids": [],
        "last_error": None,
    }
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.01,
            "protection_order_list_id": "987",
            "protection_status": "active",
        }
    }
    event = {
        "e": "listStatus",
        "E": 1700000000100,
        "T": 1700000000100,
        "s": "BTCUSDT",
        "g": 987,
        "c": "OCO",
        "l": "EXEC_STARTED",
        "L": "EXECUTING",
        "O": [{"s": "BTCUSDT", "i": 101}, {"s": "BTCUSDT", "i": 102}],
    }

    result = bot.handle_binance_user_stream_event(event)

    assert result["accepted"] is True
    assert result["recovery_required"] is True
    assert bot.recovery_required is True
    assert bot.positions["BTC/USDT"]["quantity"] == 0.01
    assert bot.positions["BTC/USDT"]["protection_status"] == (
        "stream_event_pending_rest_reconciliation"
    )
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True


def test_user_stream_disconnect_with_exposure_sets_recovery_lock(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", testnet=True)
    bot.binance_user_stream_state = {
        "connected": True,
        "orders": {},
        "order_lists": {},
        "seen_event_ids": [],
        "needs_rest_reconciliation": False,
    }
    bot.positions = {"BTC/USDT": {"quantity": 0.01}}

    bot.mark_binance_user_stream_disconnected("network_lost")

    assert bot.binance_user_stream_state["connected"] is False
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert bot.recovery_required is True


def test_user_stream_event_handler_rejects_non_spot_exchange_modes(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", testnet=False, futures=True)
    bot.binance_user_stream_state = {}

    with pytest.raises(RuntimeError, match="Binance Spot only"):
        bot.handle_binance_user_stream_event({"e": "listStatus"})


def test_stream_disconnect_recovery_requirement_survives_restart(tmp_path):
    first = _stateful_bot(tmp_path)
    first.binance_user_stream_state = {
        "connected": True,
        "last_event_at": "2026-12-17T00:00:00+00:00",
        "last_event_time": 1700000000100,
        "last_disconnect_at": None,
        "disconnect_reason": None,
        "needs_rest_reconciliation": False,
        "orders": {},
        "order_lists": {},
        "seen_event_ids": [],
        "last_error": None,
    }
    first._persist_state()

    restored = _stateful_bot(tmp_path)
    restored._load_persistent_state()

    assert restored.binance_user_stream_state["connected"] is False
    assert restored.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert restored.recovery_required is True


def test_recovery_report_is_incomplete_while_stream_gap_remains_unresolved(tmp_path):
    bot, _ = _oco_recovery_report_for_child_states(tmp_path, [
        {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
        {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
    ])
    bot.binance_user_stream_state = {
        "connected": True,
        "needs_rest_reconciliation": True,
        "orders": {},
        "order_lists": {},
    }

    report = bot.inspect_recovery()

    assert report["complete"] is False
    assert report["automatic_clear"] is False
    assert any("user-stream gap cannot be acknowledged" in error for error in report["errors"])
    assert bot.recovery_required is True


def test_protective_fill_does_not_clear_recovery_lock_during_stream_gap(tmp_path, monkeypatch):
    bot = _stateful_bot(tmp_path)
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.01,
            "entry_price": 100.0,
            "entry_fee_quote": 0.5,
            "side": "long",
            "trade_id": "trade-1",
        }
    }
    bot.pending_orders = {}
    bot.recovery_required = True
    bot.binance_user_stream_state = {"needs_rest_reconciliation": True}
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot._fee_in_quote = lambda *args, **kwargs: 0.5
    monkeypatch.setattr("trading.trader.log_trade", lambda *args, **kwargs: None)

    bot._finalize_exchange_protective_fill(
        "BTC/USDT", bot.positions["BTC/USDT"], 0.01, 110.0, exchange_fee={}
    )

    assert "BTC/USDT" not in bot.positions
    assert bot.recovery_required is True
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True


def test_recovery_flags_stream_rest_order_state_disagreement(tmp_path):
    bot, _ = _oco_recovery_report_for_child_states(tmp_path, [
        {"order_id": "1", "symbol": "BTCUSDT", "status": "NEW"},
        {"order_id": "2", "symbol": "BTCUSDT", "status": "NEW"},
    ])
    bot.binance_user_stream_state = {
        "connected": True,
        "orders": {
            "BTCUSDT:1": {
                "status": "FILLED",
                "cumulative_filled_qty": "0.02",
                "conflict": False,
            }
        },
        "order_lists": {
            "BTCUSDT:98765": {
                "status": "ALL_DONE",
                "conflict": False,
            }
        },
        "seen_event_ids": [],
        "needs_rest_reconciliation": True,
    }

    report = bot.inspect_recovery()
    protection = report["positions"][0]["protective_oco"]

    assert report["complete"] is False
    assert protection["active"] is False
    assert protection["execution_state"] == "stream_rest_status_mismatch"
    assert len(protection["stream_event_mismatches"]) == 2
    assert any("stream and REST order states disagree" in error for error in report["errors"])
    bot.exchange.cancel_protective_oco.assert_not_called()



def test_bot_start_requires_current_entitlement(monkeypatch):
    from trading.bot_config import BotConfig
    bot = TradingBot.get_instance(config=BotConfig(exchange="simulator"))
    monkeypatch.setattr("core.user_status.has_bot_access", lambda: False)
    with pytest.raises(PermissionError, match="Bot access is not active"):
        bot.start()
    assert bot.running is False


def test_entry_order_is_blocked_before_exchange_submission_without_entitlement(tmp_path, monkeypatch):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    monkeypatch.setattr("core.user_status.has_bot_access", lambda: False)
    with pytest.raises(PermissionError, match="Bot access is not active"):
        bot._submit_order_with_intent("BTC/USDT", "buy", 0.01, "entry")
    bot.exchange.place_order.assert_not_called()
    assert bot.pending_orders == {}


def test_entitlement_lookup_failure_fails_closed_for_entry(tmp_path, monkeypatch):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []

    def unavailable():
        raise OSError("status store unavailable")

    monkeypatch.setattr("core.user_status.has_bot_access", unavailable)
    with pytest.raises(RuntimeError, match="Unable to verify bot access"):
        bot._submit_order_with_intent("BTC/USDT", "buy", 0.01, "confirmed-entry")
    bot.exchange.place_order.assert_not_called()
    assert bot.pending_orders == {}


def test_close_order_remains_available_after_entitlement_expiry(tmp_path, monkeypatch):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.place_order.return_value = {
        "order_id": "exit-1", "status": "closed",
        "executed_qty": 0.01, "executed_price": 100.0,
    }
    monkeypatch.setattr("core.user_status.has_bot_access", lambda: False)
    result, intent_key = bot._submit_order_with_intent(
        "BTC/USDT", "sell", 0.01, "close"
    )
    assert result["order_id"] == "exit-1"
    assert intent_key in bot.pending_orders
    bot.exchange.place_order.assert_called_once()


def test_binance_requires_both_credentials_and_never_falls_back_to_simulator():
    from trading.bot_config import BotConfig, validate_config
    config = BotConfig(exchange="binance", testnet=True, api_key="only-key")
    errors = validate_config(config)
    assert any("Both Binance API key and API secret are required" in item for item in errors)


def test_binance_testnet_accepts_complete_credentials_and_spot_only():
    from trading.bot_config import BotConfig, validate_config
    config = BotConfig(
        exchange="binance", testnet=True, api_key="test-key",
        api_secret="test-secret", futures=False,
    )
    assert validate_config(config) == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_risk_validation_rejects_non_finite_numbers(value):
    from trading.bot_config import BotConfig, validate_config
    assert any(
        "risk_per_trade must be a finite number" in item
        for item in validate_config(BotConfig(risk_per_trade=value))
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("risk_per_trade", 5.01), ("max_open_positions", 21),
        ("stop_loss_percent", 0), ("take_profit_percent", 501),
        ("max_drawdown_percent", 100.1), ("fixed_position_quote", -1),
        ("min_signal_strength", 1.1), ("check_interval_seconds", 4),
        ("kline_limit", 1001),
    ],
)
def test_risk_validation_rejects_out_of_range_values(field, value):
    from trading.bot_config import BotConfig, validate_config
    config = BotConfig()
    setattr(config, field, value)
    assert validate_config(config)


def test_config_rejects_futures_and_unknown_exchanges():
    from trading.bot_config import BotConfig, validate_config
    assert any(
        "Futures trading is disabled" in item
        for item in validate_config(BotConfig(futures=True))
    )
    assert any(
        "Unsupported exchange" in item
        for item in validate_config(BotConfig(exchange="toobit"))
    )


def test_config_rejects_duplicate_and_malformed_market_symbols():
    from trading.bot_config import BotConfig, validate_config
    duplicate = BotConfig(trading_pairs=["BTCUSDT", "BTC/USDT"])
    malformed = BotConfig(trading_pairs=["BTC/USDT;DROP TABLE"])
    assert any("duplicate markets" in item for item in validate_config(duplicate))
    assert any("valid symbol" in item for item in validate_config(malformed))


def test_direct_exchange_initialization_rejects_missing_testnet_credentials():
    from trading.bot_config import BotConfig
    bot = object.__new__(TradingBot)
    bot.config = BotConfig(exchange="binance", testnet=True, api_key="", api_secret="")
    with pytest.raises(RuntimeError, match="Both Binance API key and API secret are required"):
        bot._init_exchange()


def test_user_stream_event_cannot_resurrect_authenticated_connection_after_disconnect(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", testnet=True)
    bot.binance_user_stream_state = {
        "connected": False,
        "orders": {},
        "order_lists": {},
        "seen_event_ids": [],
        "needs_rest_reconciliation": True,
    }
    bot.positions = {}
    bot.pending_orders = {}
    bot.recovery_required = True

    result = bot.handle_binance_user_stream_event({
        "event": {
            "e": "outboundAccountPosition",
            "E": 1700000000100,
            "u": 1700000000100,
            "B": [],
        }
    })

    assert result["accepted"] is True
    assert bot.binance_user_stream_state["connected"] is False
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert bot.recovery_required is True


def test_recovery_inspection_reports_untracked_open_exchange_orders_without_canceling(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.pending_orders = {}
    bot.positions = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balances.return_value = {"USDT": 100.0}
    bot.exchange.get_open_orders.return_value = [{
        "order_id": "manual-order-9",
        "client_order_id": "manual-client-9",
        "symbol": "ETH/USDT",
        "side": "buy",
        "type": "limit",
        "status": "open",
    }]

    report = bot.inspect_recovery()

    assert report["complete"] is False
    assert report["untracked_open_orders"][0]["order_id"] == "manual-order-9"
    assert report["untracked_open_orders"][0]["operator_review_required"] is True
    bot.exchange.cancel_order.assert_not_called()
    bot.exchange.cancel_protective_oco.assert_not_called()
    assert bot.recovery_required is True
    assert report["automatic_clear"] is False


def test_recovery_inspection_flags_symbol_mismatch_for_tracked_open_order(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.pending_orders = {
        "entry-intent-1": {
            "symbol": "BTC/USDT",
            "side": "buy",
            "order_id": "exchange-order-1",
            "client_order_id": "cs-known-1",
        }
    }
    bot.positions = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_balances.return_value = {"USDT": 100.0}
    bot.exchange.get_open_orders.return_value = [{
        "order_id": "exchange-order-1",
        "client_order_id": "cs-known-1",
        "symbol": "ETH/USDT",
        "side": "buy",
        "status": "open",
    }]

    report = bot.inspect_recovery()

    assert report["complete"] is False
    assert report["mismatched_open_orders"][0]["reasons"] == ["symbol_mismatch"]
    assert report["untracked_open_orders"] == []
    assert bot.recovery_required is True



def test_emergency_stop_is_persisted_and_survives_restart(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.emergency_stop_trading("operator_test")

    payload = json.loads(bot.state_file.read_text(encoding="utf-8"))
    assert payload["emergency_stop"] is True
    assert payload["emergency_stop_reason"] == "operator_test"

    restored = _stateful_bot(tmp_path)
    restored._load_persistent_state()
    assert restored.emergency_stop is True
    assert restored.emergency_stop_reason == "operator_test"


def test_emergency_stop_reset_rolls_back_when_persistence_fails(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.emergency_stop = True
    bot.emergency_stop_reason = "operator_test"
    bot._persist_state = Mock(return_value=False)

    with pytest.raises(RuntimeError, match="reset could not be persisted"):
        bot.reset_emergency_stop()

    assert bot.emergency_stop is True
    assert bot.emergency_stop_reason == "operator_test"
    assert bot.recovery_required is True


def test_emergency_stop_cannot_be_reset_while_recovery_is_required(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.emergency_stop = True
    bot.recovery_required = True
    bot._persist_state = Mock()

    with pytest.raises(RuntimeError, match="exchange recovery is required"):
        bot.reset_emergency_stop()

    bot._persist_state.assert_not_called()
    assert bot.emergency_stop is True



def test_emergency_stop_persistence_failure_halts_automation(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.running = True
    bot._stop_event = threading.Event()
    bot._persist_state = Mock(return_value=False)

    persisted = bot.emergency_stop_trading("disk_failure")

    assert persisted is False
    assert bot.emergency_stop is True
    assert bot.emergency_stop_reason == "disk_failure"
    assert bot.recovery_required is True
    assert bot.running is False
    assert bot._stop_event.is_set()
