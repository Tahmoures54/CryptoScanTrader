import threading
from types import SimpleNamespace

import pytest

from trading.binance_user_stream import ingest_user_stream_event, new_user_stream_state
from trading.trader import TradingBot


def test_server_shutdown_requires_rest_reconciliation():
    state, result = ingest_user_stream_event(
        new_user_stream_state(),
        {"event": {"e": "serverShutdown", "E": 1700000000100, "T": 1700000000200}},
    )

    assert result["accepted"] is True
    assert result["requires_reconciliation"] is True
    assert state["connected"] is False
    assert state["needs_rest_reconciliation"] is True
    assert state["disconnect_reason"] == "exchange_serverShutdown"


@pytest.mark.parametrize(
    "stream_state",
    [
        {"connected": False, "needs_rest_reconciliation": False},
        {"connected": True, "needs_rest_reconciliation": True},
    ],
)
def test_binance_entry_is_blocked_without_healthy_reconciled_user_stream(stream_state):
    bot = object.__new__(TradingBot)
    bot.lock = threading.RLock()
    bot._order_submission_lock = threading.RLock()
    bot.config = SimpleNamespace(exchange="binance", testnet=True)
    bot.recovery_required = False
    bot.binance_user_stream_state = stream_state
    bot.positions = {}
    bot.pending_orders = {}
    bot.emergency_stop = False
    bot.config.max_open_positions = 3

    with pytest.raises(RuntimeError, match="user stream"):
        bot._submit_order_with_intent("BTC/USDT", "buy", 0.001, "entry")



@pytest.mark.parametrize(
    "positions,pending_orders",
    [
        ({}, {}),
        ({}, {"entry-intent": {"symbol": "BTC/USDT"}}),
        ({"BTC/USDT": {"quantity": 0.01}}, {}),
    ],
)
def test_reconnect_never_clears_stream_gap_without_rest_reconciliation(
    positions, pending_orders
):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(exchange="binance", testnet=True)
    bot.binance_user_stream_state = {
        "connected": False,
        "needs_rest_reconciliation": True,
        "last_error": "temporary disconnect",
    }
    bot.positions = positions
    bot.pending_orders = pending_orders
    bot.recovery_required = False
    bot._persist_state = lambda: None

    bot.mark_binance_user_stream_connected()

    assert bot.binance_user_stream_state["connected"] is True
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert bot.recovery_required is True



def test_disconnect_locks_recovery_even_when_no_local_positions_or_orders_exist():
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(exchange="binance", testnet=False, futures=False)
    bot.binance_user_stream_state = {
        "connected": True,
        "needs_rest_reconciliation": False,
    }
    bot.positions = {}
    bot.pending_orders = {}
    bot.recovery_required = False
    bot._persist_state = lambda: True

    bot.mark_binance_user_stream_disconnected("network_lost")

    assert bot.recovery_required is True
    assert bot.binance_user_stream_state["connected"] is False
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
