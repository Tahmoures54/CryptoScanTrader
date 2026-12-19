"""Mocked end-to-end Binance Spot entry/protection/restart recovery test.

No network calls or exchange orders are made. The fake exchange models the
read-only response surface needed to verify the persisted OCO lifecycle.
"""
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from trading.trader import TradingBot
from trading.binance_user_stream import new_user_stream_state
from trading.binance_user_stream_journal import BinanceUserStreamJournal


def _bot(tmp_path):
    bot = object.__new__(TradingBot)
    bot.lock = threading.RLock()
    bot._order_submission_lock = threading.RLock()
    bot.state_file = Path(tmp_path) / "trading_state.json"
    bot.binance_user_stream_journal = BinanceUserStreamJournal(
        Path(tmp_path) / "binance_user_stream_events.jsonl"
    )
    bot.binance_user_stream_state = new_user_stream_state()
    bot.positions = {}
    bot.pending_orders = {}
    bot.current_balance = 250.0
    bot.total_pnl = 0.0
    bot.recovery_required = False
    bot.config = SimpleNamespace(
        exchange="binance",
        quote_currency="USDT",
        risk_per_trade=1.0,
        position_size_mode="fixed",
        fixed_position_quote=100.0,
        trailing_distance_pct=1.5,
    )
    bot.learning_enabled = False
    bot.learner = None
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot.exchange = Mock()
    return bot


def test_binance_entry_oco_persistence_and_restart_reconciliation(tmp_path):
    """A confirmed entry is protected, persisted, and verifiable after restart."""
    exchange = Mock()
    exchange.get_open_orders.return_value = []
    exchange.get_balance.return_value = 2000.0
    exchange.get_ticker.return_value = {"ask": 65000.0, "last": 65000.0}
    exchange.place_order.return_value = {
        "order_id": "testnet-entry-001",
        "status": "closed",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
        "fee": {"cost": 1.30, "currency": "USDT"},
    }
    exchange.place_protective_oco.return_value = {
        "order_list_id": "testnet-oco-001",
        "client_order_id": "cs-oco-testnet-001",
        "status": "EXECUTING",
    }
    exchange.get_protective_oco_status.return_value = {
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [
            {"order_id": "11", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            {"order_id": "12", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
        ],
    }

    first = _bot(tmp_path)
    first.config.max_order_quote = 2000.0
    first.config.max_total_exposure_quote = 2000.0
    first.binance_user_stream_state["connected"] = True
    first.binance_user_stream_state["connected_at"] = "2026-12-19T08:00:00"
    first.exchange = exchange
    order = {
        "symbol": "BTC/USDT",
        "stop_loss_price": 63000.0,
        "take_profit_price": 70000.0,
    }

    with patch("trading.trader.calculate_position_size", return_value=0.02), patch(
        "trading.trader.log_trade"
    ):
        first._execute_confirmed_order(order, current_price=65000.0)

    position = first.positions["BTC/USDT"]
    assert position["quantity"] == 0.02
    assert position["entry_price"] == 65000.0
    assert position["protection_status"] == "active"
    assert position["protection_order_list_id"] == "testnet-oco-001"
    assert first.pending_orders == {}
    assert first.recovery_required is False
    exchange.place_protective_oco.assert_called_once_with(
        symbol="BTC/USDT",
        quantity=0.02,
        stop_price=63000.0,
        take_profit_price=70000.0,
        client_order_id=position["protection_client_order_id"],
    )

    persisted = json.loads(first.state_file.read_text(encoding="utf-8"))
    assert persisted["positions"]["BTC/USDT"]["protection_order_list_id"] == "testnet-oco-001"

    # A restart must lock trading and require a fresh, read-only exchange check.
    restored = _bot(tmp_path)
    restored.exchange = exchange
    restored._load_persistent_state()
    assert restored.recovery_required is True
    # Recovery must re-authenticate the stream after restart before a fresh
    # REST snapshot can be acknowledged by the operator.
    restored.mark_binance_user_stream_connected()
    assert restored.positions["BTC/USDT"]["protection_order_list_id"] == "testnet-oco-001"

    exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.0, "USDT": 800.0},
        "used": {"BTC": 0.02, "USDT": 0.0},
        "total": {"BTC": 0.02, "USDT": 800.0},
    }
    exchange.get_open_orders.return_value = []
    exchange.get_order_history.return_value = [{
        "order_id": "testnet-entry-001",
        "symbol": "BTC/USDT",
        "side": "buy",
        "status": "closed",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
    }]
    exchange.get_open_protective_ocos.return_value = [{
        "orderListId": "testnet-oco-001",
        "listOrderStatus": "EXECUTING",
    }]
    exchange.get_protective_oco_status.return_value = {
        "orderListId": "testnet-oco-001",
        "listOrderStatus": "EXECUTING",
        "orders": [{"orderId": 11}, {"orderId": 12}],
        "child_order_statuses": [
            {"order_id": "11", "symbol": "BTCUSDT", "status": "NEW"},
            {"order_id": "12", "symbol": "BTCUSDT", "status": "NEW"},
        ],
    }

    report = restored.inspect_recovery()

    assert report["complete"] is True
    assert report["automatic_clear"] is False
    assert report["protective_order_lists_available"] is True
    assert report["positions"][0]["protective_oco"]["active"] is True
    assert report["positions"][0]["protective_oco"]["verified"] is True
    assert report["positions"][0]["balance_is_attributable_to_bot"] is False
    assert restored.recovery_required is True


def test_direct_entry_persists_exchange_identity_for_restart_recovery(tmp_path):
    """Direct entries retain order identity needed by read-only recovery."""
    bot = _bot(tmp_path)
    bot.config.stop_loss_percent = 2.0
    bot.config.take_profit_percent = 5.0
    bot.exchange.get_ticker.return_value = {"ask": 65000.0}
    bot.exchange.get_balance.return_value = 1000.0
    bot._submit_order_with_intent = Mock(return_value=({
        "order_id": "testnet-direct-entry-007",
        "client_order_id": "cs-direct-entry-007",
        "status": "closed",
        "executed_qty": 0.015,
        "executed_price": 65000.0,
        "fee": {"cost": 0.975, "currency": "USDT"},
    }, "entry-intent"))
    bot._cancel_unfilled_entry_remainder = Mock(side_effect=lambda symbol, order, key: order)
    bot._fee_in_quote = Mock(return_value=0.975)
    bot._install_exchange_protection = Mock()

    with patch("trading.trader.calculate_position_size", return_value=0.015):
        bot._open_position("BTC/USDT", "long", {})

    position = bot.positions["BTC/USDT"]
    assert position["entry_order_id"] == "testnet-direct-entry-007"
    assert position["entry_client_order_id"] == "cs-direct-entry-007"
    assert position["entry_executed_qty"] == 0.015

    persisted = json.loads(bot.state_file.read_text(encoding="utf-8"))
    restored = _bot(tmp_path)
    restored._load_persistent_state()
    assert restored.positions["BTC/USDT"]["entry_order_id"] == "testnet-direct-entry-007"
    assert restored.positions["BTC/USDT"]["entry_client_order_id"] == "cs-direct-entry-007"
    assert persisted["positions"]["BTC/USDT"]["entry_executed_qty"] == 0.015


def test_production_recovery_uses_only_readonly_production_oco_readers(tmp_path):
    """Production recovery selects pinned read-only methods, never Testnet OCO APIs."""
    bot = _bot(tmp_path)
    bot.config.testnet = False
    bot.recovery_required = True
    bot.positions = {
        "BTC/USDT": {
            "quantity": 0.02,
            "entry_order_id": "prod-entry-1",
            "entry_client_order_id": "prod-entry-client-1",
            "entry_executed_qty": 0.02,
            "protection_order_list_id": "987",
        }
    }
    bot.exchange.get_balance_snapshot.return_value = {
        "free": {"BTC": 0.0, "USDT": 800.0},
        "used": {"BTC": 0.02, "USDT": 0.0},
        "total": {"BTC": 0.02, "USDT": 800.0},
    }
    bot.exchange.get_open_orders.return_value = []
    bot.exchange.get_order_history.return_value = [{
        "order_id": "prod-entry-1",
        "symbol": "BTC/USDT",
        "side": "buy",
        "status": "closed",
        "executed_qty": 0.02,
        "executed_price": 65000.0,
    }]
    bot.exchange.get_open_production_protective_ocos_readonly.return_value = [{
        "orderListId": "987",
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
    }]
    bot.exchange.get_production_protective_oco_status_readonly.return_value = {
        "orderListId": "987",
        "symbol": "BTCUSDT",
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [
            {"order_id": "501", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            {"order_id": "502", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
        ],
    }

    report = bot.inspect_recovery()

    bot.exchange.get_open_production_protective_ocos_readonly.assert_called_once_with()
    bot.exchange.get_production_protective_oco_status_readonly.assert_called_once_with(
        "BTC/USDT", "987"
    )
    bot.exchange.get_open_protective_ocos.assert_not_called()
    bot.exchange.get_protective_oco_status.assert_not_called()
    assert report["recovery_required"] is True
    assert report["automatic_clear"] is False



def test_binance_entry_quote_risk_accepts_order_within_caps_and_free_balance(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 150.0
    bot.exchange.get_ticker.return_value = {"ask": 100.0, "last": 99.0}
    bot.exchange.get_balance.return_value = 100.0

    result = bot._validate_entry_quote_risk("BTC/USDT", 0.25)

    assert result["requested_quote"] == 25.0
    assert result["free_quote_balance"] == 100.0


def test_binance_entry_quote_risk_rejects_order_above_per_order_cap(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 20.0
    bot.config.max_total_exposure_quote = 150.0
    bot.exchange.get_ticker.return_value = {"ask": 100.0}

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.25)
    except RuntimeError as exc:
        assert "per-order cap" in str(exc)
    else:
        raise AssertionError("Entry above the per-order cap was accepted")


def test_binance_entry_quote_risk_rejects_total_exposure_over_cap(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 40.0
    bot.positions = {
        "ETH/USDT": {"quantity": 0.2, "entry_price": 100.0}
    }
    bot.exchange.get_ticker.return_value = {"ask": 100.0, "bid": 100.0}

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.25)
    except RuntimeError as exc:
        assert "Total quote exposure" in str(exc)
    else:
        raise AssertionError("Entry above the total exposure cap was accepted")


def test_binance_entry_quote_risk_rejects_insufficient_free_quote_balance(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 150.0
    bot.exchange.get_ticker.return_value = {"ask": 100.0}
    bot.exchange.get_balance.return_value = 10.0

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.25)
    except RuntimeError as exc:
        assert "Insufficient free USDT" in str(exc)
    else:
        raise AssertionError("Entry without enough free quote balance was accepted")



def test_binance_entry_quote_risk_rejects_symbol_outside_configured_allowlist(tmp_path):
    bot = _bot(tmp_path)
    bot.config.trading_pairs = ["BTCUSDT", "ETHUSDT"]
    bot.exchange.get_ticker.return_value = {"ask": 100.0}

    try:
        bot._validate_entry_quote_risk("SOL/USDT", 0.1)
    except RuntimeError as exc:
        assert "allowlist" in str(exc)
    else:
        raise AssertionError("Unconfigured symbol was accepted for entry")
    bot.exchange.get_ticker.assert_not_called()



def test_binance_entry_quote_risk_rejects_pair_with_wrong_quote_currency(tmp_path):
    bot = _bot(tmp_path)
    bot.config.quote_currency = "USDT"
    bot.exchange.get_ticker.return_value = {"ask": 100.0}

    try:
        bot._validate_entry_quote_risk("BTC/USDC", 0.1)
    except RuntimeError as exc:
        assert "quote asset does not match" in str(exc)
    else:
        raise AssertionError("Entry using a different quote asset was accepted")
    bot.exchange.get_ticker.assert_not_called()



def test_binance_entry_quote_risk_uses_highest_available_market_reference(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 150.0
    bot.exchange.get_ticker.return_value = {
        "ask": 100.0,
        "last": 200.0,
        "close": 150.0,
    }

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.3)
    except RuntimeError as exc:
        assert "per-order cap" in str(exc)
    else:
        raise AssertionError("Entry cap used a lower reference price and accepted excess notional")
    bot.exchange.get_balance.assert_not_called()


def test_first_binance_startup_requires_account_baseline_before_auto_start(tmp_path, monkeypatch):
    from trading import trader as trader_module

    monkeypatch.setenv("CRYPTOSCANNER_APPDATA", str(tmp_path))
    config = SimpleNamespace(
        exchange="binance",
        testnet=True,
        futures=False,
        api_key="test-key",
        api_secret="test-secret",
        trading_pairs=[],
        enable_learning=False,
        trade_log_file=str(Path(tmp_path) / "trades.json"),
    )
    observed = {}

    def inspect(self):
        observed["recovery_required_during_inspection"] = self.recovery_required
        self.recovery_report = {"complete": False, "errors": ["baseline not yet verified"]}

    bot = object.__new__(TradingBot)
    with patch.object(trader_module, "validate_config", return_value=[]), \
         patch.object(trader_module, "load_trade_history", return_value=[]), \
         patch.object(TradingBot, "_init_exchange", lambda self: setattr(self, "exchange", Mock())), \
         patch.object(TradingBot, "inspect_recovery", inspect), \
         patch.object(TradingBot, "start") as start:
        bot._initialize(config=config, auto_start=True)

    assert bot.recovery_required is True
    assert observed["recovery_required_during_inspection"] is True
    start.assert_not_called()



def test_production_position_protection_routes_to_guarded_production_oco_methods(tmp_path):
    """The dormant Production path selects only Production OCO methods."""
    bot = _bot(tmp_path)
    bot.config.testnet = False
    bot.exchange.place_production_protective_oco.return_value = {
        "order_list_id": "prod-oco-901",
        "status": "EXECUTING",
    }
    bot.exchange.get_production_protective_oco_status_readonly.return_value = {
        "orderListId": "prod-oco-901",
        "listOrderStatus": "EXECUTING",
        "child_order_statuses": [
            {"order_id": "9011", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
            {"order_id": "9012", "symbol": "BTCUSDT", "status": "NEW", "executed_qty": 0.0},
        ],
    }
    position = {
        "quantity": 0.01,
        "stop_loss": 62000.0,
        "take_profit": 70000.0,
    }

    bot._install_exchange_protection("BTC/USDT", position)

    bot.exchange.place_production_protective_oco.assert_called_once()
    bot.exchange.get_production_protective_oco_status_readonly.assert_called_once_with(
        "BTC/USDT", "prod-oco-901"
    )
    bot.exchange.place_protective_oco.assert_not_called()
    bot.exchange.get_protective_oco_status.assert_not_called()
    assert position["protection_status"] == "active"
    assert position["protection_order_list_id"] == "prod-oco-901"


def test_binance_entry_risk_counts_pending_entry_exposure_conservatively(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 30.0
    bot.pending_orders = {
        "pending-entry": {
            "symbol": "ETH/USDT",
            "side": "buy",
            "requested_qty": 0.2,
            "requested_quote": 25.0,
        }
    }
    bot.exchange.get_ticker.return_value = {"ask": 100.0, "last": 99.0}
    bot.exchange.get_balance.return_value = 100.0

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.1)
    except RuntimeError as exc:
        assert "Total quote exposure" in str(exc)
    else:
        raise AssertionError("Pending buy exposure was omitted from the aggregate cap")


def test_binance_entry_risk_reserves_configured_fee_from_free_quote_balance(tmp_path):
    bot = _bot(tmp_path)
    bot.config.max_order_quote = 50.0
    bot.config.max_total_exposure_quote = 150.0
    bot.config.trading_fee_pct = 0.1
    bot.exchange.get_ticker.return_value = {"ask": 100.0}
    bot.exchange.get_balance.return_value = 25.01

    try:
        bot._validate_entry_quote_risk("BTC/USDT", 0.25)
    except RuntimeError as exc:
        assert "Insufficient free USDT" in str(exc)
    else:
        raise AssertionError("Entry ignored the configured fee reserve")
