import threading
from types import SimpleNamespace
from unittest.mock import Mock

import trading.trader as trader_module
from trading.trader import TradingBot


def _bot(monkeypatch, fill_qty=1.0, status="closed"):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(
        exchange="binance",
        quote_currency="USDT",
        risk_per_trade=2.0,
        stop_loss_percent=2.0,
        take_profit_percent=5.0,
        position_size_mode="fixed",
        fixed_position_quote=100.0,
        trailing_distance_pct=1.5,
    )
    bot.exchange = SimpleNamespace(
        get_ticker=Mock(return_value={"ask": 100.0}),
        get_balance=Mock(return_value=1000.0),
        place_order=Mock(return_value={
            "order_id": "entry-1",
            "executed_price": 101.0,
            "executed_qty": fill_qty,
            "status": status,
            "fee": {"cost": 0.101, "currency": "USDT"},
        }),
        place_protective_oco=Mock(return_value={"order_list_id": "oco-1"}),
        cancel_order=Mock(return_value={"status": "canceled"}),
        get_order_status=Mock(return_value={
            "order_id": "entry-1",
            "executed_price": 101.0,
            "executed_qty": fill_qty,
            "status": "canceled",
            "fee": {"cost": 0.101, "currency": "USDT"},
        }),
    )
    bot.positions = {}
    bot.pending_orders = {}
    bot.recovery_required = False
    bot.lock = threading.RLock()
    bot._persist_state = Mock(return_value=True)
    bot.trade_log_file = "unused-test-trade-log.json"
    monkeypatch.setattr(trader_module, "calculate_position_size", lambda **kwargs: 1.0)
    monkeypatch.setattr(trader_module, "log_trade", Mock())
    return bot


def test_direct_entry_installs_exchange_protection(monkeypatch):
    bot = _bot(monkeypatch)

    bot._open_position("BTC/USDT", "long", {})

    bot.exchange.place_protective_oco.assert_called_once()
    kwargs = bot.exchange.place_protective_oco.call_args.kwargs
    assert kwargs["quantity"] == 1.0
    assert kwargs["stop_price"] < 101.0 < kwargs["take_profit_price"]
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"


def test_partial_direct_fill_is_protected_while_recovery_lock_stays_active(monkeypatch):
    bot = _bot(monkeypatch, fill_qty=0.4, status="open")

    bot._open_position("BTC/USDT", "long", {})

    bot.exchange.cancel_order.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.get_order_status.assert_called_once_with("BTC/USDT", "entry-1")
    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.exchange.place_protective_oco.call_args.kwargs["quantity"] == 0.4
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"
    assert bot.recovery_required is True


def test_confirmed_entry_installs_exchange_protection(monkeypatch):
    bot = _bot(monkeypatch)
    order = {
        "symbol": "BTC/USDT",
        "stop_loss_price": 98.0,
        "take_profit_price": 105.0,
    }

    bot._execute_confirmed_order(order, 100.0)

    bot.exchange.place_protective_oco.assert_called_once()
    assert bot.positions["BTC/USDT"]["protection_status"] == "active"



def test_fee_conversion_uses_exchange_reported_quote_commission():
    fee = TradingBot._fee_in_quote(
        {"fee": {"cost": 0.25, "currency": "USDT"}},
        "BTC/USDT",
        100.0,
        "USDT",
    )
    assert fee == 0.25


def test_fee_conversion_values_base_asset_commission_at_fill_price():
    fee = TradingBot._fee_in_quote(
        {"fees": [{"cost": 0.001, "currency": "BTC"}]},
        "BTC/USDT",
        100_000.0,
        "USDT",
    )
    assert fee == 100.0


def test_fee_conversion_refuses_unknown_fee_currency_or_missing_fee():
    assert TradingBot._fee_in_quote(
        {"fee": {"cost": 1.0, "currency": "BNB"}},
        "BTC/USDT",
        100.0,
        "USDT",
    ) is None
    assert TradingBot._fee_in_quote({}, "BTC/USDT", 100.0, "USDT") is None
