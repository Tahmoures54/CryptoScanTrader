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



def test_reconnect_clears_stream_gap_only_without_tracked_exposure():
    empty_bot = object.__new__(TradingBot)
    empty_bot.config = SimpleNamespace(exchange="binance", testnet=True)
    empty_bot.binance_user_stream_state = {
        "connected": False,
        "needs_rest_reconciliation": True,
        "last_error": "temporary disconnect",
    }
    empty_bot.positions = {}
    empty_bot.pending_orders = {}
    empty_bot.recovery_required = False
    empty_bot._persist_state = lambda: None

    empty_bot.mark_binance_user_stream_connected()

    assert empty_bot.binance_user_stream_state["connected"] is True
    assert empty_bot.binance_user_stream_state["needs_rest_reconciliation"] is False

    exposed_bot = object.__new__(TradingBot)
    exposed_bot.config = SimpleNamespace(exchange="binance", testnet=True)
    exposed_bot.binance_user_stream_state = {
        "connected": False,
        "needs_rest_reconciliation": True,
        "last_error": "temporary disconnect",
    }
    exposed_bot.positions = {"BTC/USDT": {"quantity": 0.01}}
    exposed_bot.pending_orders = {}
    exposed_bot.recovery_required = True
    exposed_bot._persist_state = lambda: None

    exposed_bot.mark_binance_user_stream_connected()

    assert exposed_bot.binance_user_stream_state["connected"] is True
    assert exposed_bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert exposed_bot.recovery_required is True
