import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from trading.trader import TradingBot


def _stateful_bot(tmp_path):
    bot = object.__new__(TradingBot)
    bot.lock = threading.RLock()
    bot.state_file = Path(tmp_path) / "trading_state.json"
    bot.positions = {}
    bot.pending_orders = {}
    bot.current_balance = 250.0
    bot.total_pnl = 12.5
    bot.recovery_required = False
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
    bot.exchange.get_balance.return_value = 1000.0
    bot.exchange.place_order.return_value = {
        "order_id": "entry-1",
        "status": "closed",
        "executed_qty": 0.25,
        "executed_price": 101.75,
    }
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        risk_per_trade=1.0,
        stop_loss_percent=2.0,
        take_profit_percent=10.0,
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
    assert bot.state_file.exists()


def test_partial_entry_fill_blocks_new_trading_until_reconciled(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.exchange = Mock()
    bot.exchange.get_balance.return_value = 1000.0
    bot.exchange.place_order.return_value = {
        "order_id": "entry-partial",
        "status": "open",
        "executed_qty": 0.1,
        "executed_price": 101.0,
    }
    bot.exchange.cancel_order.return_value = {"status": "canceled"}
    bot.exchange.get_order_status.return_value = {
        "order_id": "entry-partial",
        "status": "canceled",
        "executed_qty": 0.1,
        "executed_price": 101.0,
    }
    bot.config = SimpleNamespace(
        quote_currency="USDT",
        risk_per_trade=1.0,
        stop_loss_percent=2.0,
        take_profit_percent=10.0,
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


def test_recovery_inspection_fails_closed_when_history_unavailable(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.recovery_required = True
    bot.pending_orders = {
        "entry-1": {"symbol": "BTC/USDT", "client_order_id": "cs-1"}
    }
    bot.positions = {}
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.exchange = Mock()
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
    bot.exchange.get_balances.return_value = {"BTC": 0.1}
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
    bot.exchange.place_protective_oco.return_value = {
        "order_list_id": "98765",
        "client_order_id": "cs-oco-test",
        "status": "EXECUTING",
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
    bot.exchange.cancel_protective_oco.return_value = {"order_list_id": "98765"}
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
    bot.exchange.place_order.assert_called_once()
    assert "BTC/USDT" not in bot.positions


def test_binance_manual_close_halts_if_oco_cancel_is_ambiguous(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="binance", trading_fee_pct=0.1)
    bot.exchange = Mock()
    bot.exchange.cancel_protective_oco.side_effect = TimeoutError("cancel response lost")
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.02,
            "entry_price": 64000.0,
            "stop_loss": 62000.0,
            "take_profit": 70000.0,
            "protection_order_list_id": "98765",
        }
    }

    bot._close_position("BTC/USDT", reason="manual")

    assert bot.recovery_required is True
    bot.exchange.place_order.assert_not_called()
    assert bot.positions["BTC/USDT"]["protection_status"] == "cancel_unknown"



def test_manual_close_pnl_uses_actual_entry_and_exit_commissions(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="simulator", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.place_order.return_value = {
        "order_id": "exit-1",
        "status": "closed",
        "executed_qty": 1.0,
        "executed_price": 110.0,
        "fee": {"cost": 0.11, "currency": "USDT"},
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 1.0,
            "entry_price": 100.0,
            "entry_fee_quote": 0.10,
            "stop_loss": 98.0,
            "take_profit": 110.0,
            "trade_id": "trade-fees",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    assert bot.total_pnl == pytest.approx(22.29)
    assert "BTC/USDT" not in bot.positions
    assert bot.recovery_required is False


def test_partial_close_allocates_actual_entry_fee_to_closed_quantity(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="simulator", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.place_order.return_value = {
        "order_id": "exit-partial",
        "status": "closed",
        "executed_qty": 0.4,
        "executed_price": 110.0,
        "fee": {"cost": 0.044, "currency": "USDT"},
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 1.0,
            "entry_price": 100.0,
            "entry_fee_quote": 0.10,
            "stop_loss": 98.0,
            "take_profit": 110.0,
            "trade_id": "trade-partial-fees",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    assert bot.total_pnl == pytest.approx(16.416)
    assert bot.positions["BTC/USDT"]["quantity"] == pytest.approx(0.6)
    assert bot.positions["BTC/USDT"]["entry_fee_quote"] == pytest.approx(0.06)
    assert bot.recovery_required is True


def test_missing_actual_commission_blocks_pnl_estimation(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(exchange="simulator", quote_currency="USDT")
    bot.exchange = Mock()
    bot.exchange.place_order.return_value = {
        "order_id": "exit-no-fee",
        "status": "closed",
        "executed_qty": 1.0,
        "executed_price": 110.0,
    }
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 1.0,
            "entry_price": 100.0,
            "entry_fee_quote": 0.10,
            "stop_loss": 98.0,
            "take_profit": 110.0,
            "trade_id": "trade-no-fee",
        }
    }
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")

    with patch("trading.trader.log_trade"):
        bot._close_position("BTC/USDT", reason="manual")

    assert bot.total_pnl == 12.5
    assert bot.recovery_required is True
    assert "BTC/USDT" not in bot.positions
    assert any(
        item["status"] == "fee_reconciliation_required"
        for item in bot.pending_orders.values()
    )



def test_native_oco_exit_records_net_pnl_using_actual_commissions(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.5,
            "entry_price": 100.0,
            "entry_fee_quote": 0.05,
            "trade_id": "oco-fee-trade",
        }
    }
    bot.pending_orders = {
        "oco-1": {"kind": "binance_spot_oco", "symbol": "BTC/USDT"}
    }

    with patch("trading.trader.log_trade"):
        bot._finalize_exchange_protective_fill(
            "BTC/USDT",
            bot.positions["BTC/USDT"],
            executed_qty=0.5,
            exit_price=110.0,
            exchange_fee={"cost": 0.055, "currency": "USDT"},
        )

    assert bot.total_pnl == pytest.approx(17.395)
    assert "BTC/USDT" not in bot.positions
    assert bot.pending_orders == {}
    assert bot.recovery_required is False


def test_native_oco_exit_without_reported_fee_keeps_recovery_lock(tmp_path):
    bot = _stateful_bot(tmp_path)
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.positions = {
        "BTC/USDT": {
            "side": "long",
            "quantity": 0.5,
            "entry_price": 100.0,
            "entry_fee_quote": 0.05,
        }
    }

    bot._finalize_exchange_protective_fill(
        "BTC/USDT",
        bot.positions["BTC/USDT"],
        executed_qty=0.5,
        exit_price=110.0,
        exchange_fee=None,
    )

    assert bot.total_pnl == 12.5
    assert "BTC/USDT" in bot.positions
    assert bot.positions["BTC/USDT"]["protection_status"] == "fee_reconciliation_required"
    assert bot.recovery_required is True
