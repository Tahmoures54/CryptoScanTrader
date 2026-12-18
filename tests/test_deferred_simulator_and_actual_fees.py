from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import trading.trader as trader_module
from trading.exchange_simulator import SimulatorClient
from trading.trader import TradingBot


def _simulator(state_file=None):
    return SimulatorClient(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 100.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        fee_rate=0.002,
        state_file=str(state_file) if state_file else None,
    )


def test_simulator_restores_balances_fills_history_and_clock(tmp_path):
    state_file = tmp_path / "paper-state.json"
    first = _simulator(state_file)
    order = first.place_order("BTC/USDT", "buy", "market", 1.0)
    first.force_update_prices()
    expected_balances = first.get_balances()
    expected_time = first.current_time
    expected_history = first.get_klines("BTC/USDT", "1m", 3)

    restored = SimulatorClient(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 999.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        fee_rate=0.002,
        state_file=str(state_file),
    )

    assert restored.get_balances() == expected_balances
    assert restored.current_time == expected_time
    assert restored.get_order_status("BTC/USDT", order["order_id"])["status"] == "filled"
    assert restored.get_order_history("BTC/USDT", 1)[0]["fee"] == order["fee"]
    assert restored.get_klines("BTC/USDT", "1m", 3) == expected_history


def test_simulator_restores_open_limit_orders_and_can_cancel_them(tmp_path):
    state_file = tmp_path / "paper-state.json"
    kwargs = dict(
        initial_balances={"USDT": 1_000.0},
        symbols=["BTCUSDT"],
        initial_prices={"BTCUSDT": 100.0},
        spread_percent=0.0,
        history_interval="1m",
        history_seed_candles=3,
        state_file=str(state_file),
    )
    first = SimulatorClient(**kwargs)
    order = first.place_order("BTC/USDT", "buy", "limit", 0.1, price=1.0)

    restored = SimulatorClient(**kwargs)
    assert restored.get_open_orders("BTC/USDT")[0]["order_id"] == order["order_id"]
    assert restored.cancel_order("BTC/USDT", order["order_id"])["status"] == "canceled"


def test_corrupt_simulator_state_fails_closed(tmp_path):
    state_file = tmp_path / "paper-state.json"
    state_file.write_text("{broken", encoding="utf-8")
    with pytest.raises(RuntimeError, match="could not be restored safely"):
        _simulator(state_file)


def _bot_for_close(tmp_path, position, exit_order):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(exchange="simulator", quote_currency="USDT")
    bot.positions = {"BTC/USDT": position}
    bot.pending_orders = {"close-intent": {"status": "submitting"}}
    bot.recovery_required = False
    bot.lock = __import__("threading").RLock()
    bot.total_pnl = 0.0
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot._persist_state = Mock()
    bot._submit_order_with_intent = Mock(return_value=(exit_order, "close-intent"))
    bot._install_exchange_protection = Mock()
    return bot


def test_fee_conversion_uses_reported_quote_or_base_commission():
    assert TradingBot._fee_in_quote(
        {"fee": [{"cost": 0.1, "currency": "USDT"}, {"cost": 0.0002, "currency": "BTC"}]},
        "BTC/USDT", 50_000.0, "USDT",
    ) == pytest.approx(10.1)
    assert TradingBot._fee_in_quote(
        {"fee": {"cost": 0.2, "currency": "BNB"}},
        "BTC/USDT", 50_000.0, "USDT",
    ) is None


def test_realized_pnl_uses_actual_entry_and_exit_commissions(tmp_path):
    bot = _bot_for_close(
        tmp_path,
        {
            "side": "long", "quantity": 1.0, "entry_price": 100.0,
            "entry_fee_quote": 0.10, "stop_loss": 98.0, "take_profit": 110.0,
            "trade_id": "actual-fee",
        },
        {
            "order_id": "exit-1", "status": "closed", "executed_qty": 1.0,
            "executed_price": 110.0, "fee": {"cost": 0.11, "currency": "USDT"},
        },
    )
    with patch.object(trader_module, "log_trade"):
        bot._close_position_serialized("BTC/USDT", reason="manual")
    assert bot.total_pnl == pytest.approx(9.79)
    assert "BTC/USDT" not in bot.positions
    assert bot.recovery_required is False


def test_partial_close_allocates_entry_commission_proportionally(tmp_path):
    bot = _bot_for_close(
        tmp_path,
        {
            "side": "long", "quantity": 1.0, "entry_price": 100.0,
            "entry_fee_quote": 0.10, "stop_loss": 98.0, "take_profit": 110.0,
            "trade_id": "partial-fee",
        },
        {
            "order_id": "exit-partial", "status": "closed", "executed_qty": 0.4,
            "executed_price": 110.0, "fee": {"cost": 0.044, "currency": "USDT"},
        },
    )
    with patch.object(trader_module, "log_trade"):
        bot._close_position_serialized("BTC/USDT", reason="manual")
    assert bot.total_pnl == pytest.approx(3.916)
    assert bot.positions["BTC/USDT"]["quantity"] == pytest.approx(0.6)
    assert bot.positions["BTC/USDT"]["entry_fee_quote"] == pytest.approx(0.06)
    assert bot.recovery_required is True


def test_missing_actual_exit_fee_never_estimates_realized_pnl(tmp_path):
    bot = _bot_for_close(
        tmp_path,
        {
            "side": "long", "quantity": 1.0, "entry_price": 100.0,
            "entry_fee_quote": 0.10, "stop_loss": 98.0, "take_profit": 110.0,
            "trade_id": "missing-fee",
        },
        {
            "order_id": "exit-no-fee", "status": "closed", "executed_qty": 1.0,
            "executed_price": 110.0,
        },
    )
    with patch.object(trader_module, "log_trade"):
        bot._close_position_serialized("BTC/USDT", reason="manual")
    assert bot.total_pnl == 0.0
    assert "BTC/USDT" not in bot.positions
    assert bot.pending_orders["close-intent"]["status"] == "fee_reconciliation_required"
    assert bot.recovery_required is True


def test_ccxt_parser_extracts_commissions_from_binance_fill_payload():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    parsed = client._parse_order({
        "id": "42",
        "symbol": "BTC/USDT",
        "filled": 0.01,
        "average": 50_000,
        "status": "closed",
        "info": {
            "fills": [
                {"commission": "0.000005", "commissionAsset": "BTC"},
                {"commission": "0.20", "commissionAsset": "USDT"},
            ]
        },
    })
    assert parsed["fee"] == [
        {"cost": 0.000005, "currency": "BTC"},
        {"cost": 0.2, "currency": "USDT"},
    ]


def test_ccxt_parser_never_uses_order_or_last_price_as_fill_price():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    parsed = client._parse_order({
        "id": "limit-1",
        "symbol": "BTC/USDT",
        "amount": 1.0,
        "filled": 0.5,
        "price": 100.0,
        "last": 105.0,
        "status": "closed",
    })
    assert parsed["executed_price"] is None


def test_ccxt_parser_derives_fill_price_from_reported_quote_cost():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    parsed = client._parse_order({
        "id": "market-1",
        "symbol": "BTC/USDT",
        "executedQty": "0.4",
        "price": "999.0",
        "info": {"cummulativeQuoteQty": "402.0"},
        "status": "closed",
    })
    assert parsed["executed_qty"] == "0.4"
    assert parsed["executed_price"] == pytest.approx(1005.0)


def test_ccxt_parser_derives_weighted_fill_price_from_exchange_fills():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    parsed = client._parse_order({
        "id": "market-2",
        "symbol": "BTC/USDT",
        "filled": 0.5,
        "price": 999.0,
        "info": {"fills": [
            {"price": "100.0", "qty": "0.2"},
            {"price": "102.0", "qty": "0.3"},
        ]},
        "status": "closed",
    })
    assert parsed["executed_price"] == pytest.approx(101.2)


def test_ccxt_recovers_missing_order_fee_from_matching_trades():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    client.exchange = SimpleNamespace(fetch_my_trades=Mock(return_value=[
        {"order": "other", "fee": {"cost": 9.0, "currency": "USDT"}},
        {"order": "42", "fee": {"cost": 0.1, "currency": "USDT"}},
        {"order": "42", "fee": {"cost": 0.00001, "currency": "BTC"}},
    ]))
    client._call = Mock(side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs))
    parsed = client._enrich_order_fee_from_trades({
        "order_id": "42", "symbol": "BTC/USDT", "fee": None,
    })
    assert parsed["fee"] == [
        {"cost": 0.1, "currency": "USDT"},
        {"cost": 0.00001, "currency": "BTC"},
    ]
    client.exchange.fetch_my_trades.assert_called_once_with("BTC/USDT", None, 1000)


def test_get_order_status_recovers_missing_commission_from_fills():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._ensure_recv_window = Mock(side_effect=lambda params: params)
    client.exchange = SimpleNamespace(
        fetch_order=Mock(return_value={
            "id": "status-42", "symbol": "BTC/USDT", "filled": 0.2,
            "average": 100.0, "status": "closed",
        }),
        fetch_my_trades=Mock(return_value=[
            {"order": "status-42", "fee": {"cost": 0.02, "currency": "USDT"}},
        ]),
    )
    client._call = Mock(side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs))

    result = client.get_order_status("BTC/USDT", "status-42")

    assert result["fee"] == {"cost": 0.02, "currency": "USDT"}
    client.exchange.fetch_my_trades.assert_called_once_with("BTC/USDT", None, 1000)


def test_get_order_history_recovers_missing_commissions_in_one_symbol_batch():
    from trading.exchange_ccxt import CCXTClient

    client = object.__new__(CCXTClient)
    client.resolve_symbol = Mock(return_value="BTC/USDT")
    client._ensure_recv_window = Mock(side_effect=lambda params: params)
    client.exchange = SimpleNamespace(
        fetch_closed_orders=Mock(return_value=[
            {"id": "history-1", "symbol": "BTC/USDT", "filled": 0.1, "average": 100.0, "status": "closed"},
            {"id": "history-2", "symbol": "BTC/USDT", "filled": 0.2, "average": 101.0, "status": "closed"},
        ]),
        fetch_my_trades=Mock(return_value=[
            {"order": "history-1", "fee": {"cost": 0.01, "currency": "USDT"}},
            {"order": "history-2", "fee": {"cost": 0.02, "currency": "USDT"}},
        ]),
    )
    client._call = Mock(side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs))

    result = client.get_order_history("BTC/USDT", 100)

    assert [order["fee"] for order in result] == [
        {"cost": 0.01, "currency": "USDT"},
        {"cost": 0.02, "currency": "USDT"},
    ]
    client.exchange.fetch_my_trades.assert_called_once_with("BTC/USDT", None, 1000)


def test_confirmed_native_oco_exit_records_net_pnl_from_actual_fees(tmp_path):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(quote_currency="USDT")
    bot.positions = {
        "BTC/USDT": {
            "side": "long", "quantity": 1.0, "entry_price": 100.0,
            "entry_fee_quote": 0.10, "trade_id": "oco-fee",
        }
    }
    bot.pending_orders = {
        "oco-1": {"kind": "binance_spot_oco", "symbol": "BTC/USDT"}
    }
    bot.lock = __import__("threading").RLock()
    bot.total_pnl = 0.0
    bot.recovery_required = True
    bot.trade_log_file = str(Path(tmp_path) / "trades.json")
    bot._persist_state = Mock()

    with patch.object(trader_module, "log_trade"):
        bot._finalize_exchange_protective_fill(
            "BTC/USDT", bot.positions["BTC/USDT"], 1.0, 110.0,
            {"cost": 0.11, "currency": "USDT"},
        )

    assert bot.total_pnl == pytest.approx(9.79)
    assert bot.positions == {}
    assert bot.pending_orders == {}
    assert bot.recovery_required is False
