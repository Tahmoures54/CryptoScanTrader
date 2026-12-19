import threading
from types import SimpleNamespace

import pytest

from trading.trader import TradingBot
from trading.binance_user_stream import new_user_stream_state
from trading.binance_user_stream_journal import (
    BinanceUserStreamJournal,
    JournalIntegrityError,
)


def _bot(tmp_path):
    bot = object.__new__(TradingBot)
    bot.config = SimpleNamespace(exchange="binance", testnet=True, futures=False)
    bot.lock = threading.RLock()
    bot.binance_user_stream_state = new_user_stream_state()
    bot.state_file = tmp_path / "trading_state.json"
    bot.binance_user_stream_journal = BinanceUserStreamJournal(
        tmp_path / "events.jsonl"
    )
    bot.binance_user_stream_journal_ack_seq = 0
    bot.binance_user_stream_journal_ack_hash = ""
    bot.positions = {}
    bot.pending_orders = {}
    bot.current_balance = 0.0
    bot.total_pnl = 0.0
    bot.emergency_stop = False
    bot.emergency_stop_reason = ""
    bot.daily_risk_date = None
    bot.daily_start_equity = None
    bot.recovery_required = False
    return bot


def test_stream_event_is_journaled_before_reducer_accepts_it(tmp_path):
    bot = _bot(tmp_path)
    event = {"e": "balanceUpdate", "E": 1700000000100, "a": "USDT", "d": "1"}

    result = bot.handle_binance_user_stream_event(event)

    assert result["accepted"] is True
    assert bot.binance_user_stream_journal.read_verified() == [event]
    assert bot.binance_user_stream_state["last_event_time"] == 1700000000100
    assert bot.recovery_required is True


def test_journal_failure_blocks_reducer_and_sets_recovery_lock(tmp_path, monkeypatch):
    bot = _bot(tmp_path)

    def fail_append(_event):
        raise JournalIntegrityError("simulated disk failure")

    monkeypatch.setattr(bot.binance_user_stream_journal, "append", fail_append)
    original_state = dict(bot.binance_user_stream_state)

    with pytest.raises(RuntimeError, match="journal append failed"):
        bot.handle_binance_user_stream_event(
            {"e": "balanceUpdate", "E": 1700000000100, "a": "USDT", "d": "1"}
        )

    assert bot.binance_user_stream_state["last_event_time"] is None
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert bot.recovery_required is True



def test_startup_requires_reconciliation_when_journal_has_events(tmp_path):
    bot = _bot(tmp_path)
    bot.binance_user_stream_journal.append(
        {"e": "balanceUpdate", "E": 1700000000100, "a": "USDT", "d": "1"}
    )

    bot._load_persistent_state()

    assert bot.recovery_required is True
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True


def test_startup_fails_closed_when_journal_is_corrupt(tmp_path):
    bot = _bot(tmp_path)
    bot.binance_user_stream_journal.path.parent.mkdir(parents=True, exist_ok=True)
    bot.binance_user_stream_journal.path.write_bytes(b'{"broken":')

    bot._load_persistent_state()

    assert bot.recovery_required is True
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is True
    assert "integrity_failure" in bot.binance_user_stream_state["last_error"]



def test_production_user_stream_callbacks_share_durable_journal_and_reducer(tmp_path):
    bot = _bot(tmp_path)
    bot.config.testnet = False

    bot.mark_binance_user_stream_connected()
    assert bot.binance_user_stream_state["connected"] is True

    payload = {
        "subscriptionId": 42,
        "event": {
            "e": "balanceUpdate",
            "E": 1700000000200,
            "a": "USDT",
            "d": "2",
        },
    }
    result = bot.handle_binance_user_stream_event(payload)

    assert result["accepted"] is True
    assert bot.binance_user_stream_journal.read_verified() == [payload]
    assert bot.binance_user_stream_state["last_event_time"] == 1700000000200
    assert bot.recovery_required is True


def test_production_user_stream_rejects_non_binance_or_futures_callbacks(tmp_path):
    bot = _bot(tmp_path)
    bot.config.exchange = "other"

    with pytest.raises(RuntimeError, match="Binance Spot only"):
        bot.mark_binance_user_stream_connected()

    bot.config.exchange = "binance"
    bot.config.futures = True
    with pytest.raises(RuntimeError, match="Binance Spot only"):
        bot.handle_binance_user_stream_event(
            {"e": "balanceUpdate", "E": 1700000000200, "a": "USDT", "d": "2"}
        )



def test_recovery_requires_connected_stream_and_clean_rest_snapshot_then_explicit_ack(tmp_path):
    bot = _bot(tmp_path)
    bot.recovery_required = True
    bot.binance_user_stream_state["connected"] = True
    bot.binance_user_stream_state["connected_at"] = "2026-12-19T08:00:00"
    bot.binance_user_stream_state["needs_rest_reconciliation"] = True
    bot.exchange = SimpleNamespace(
        get_balance_snapshot=lambda: {"free": {}, "used": {}, "total": {}},
        get_open_orders=lambda: [],
        get_open_protective_ocos=lambda: [],
    )
    bot.binance_user_stream_journal.append(
        {"e": "balanceUpdate", "E": 1700000000300, "a": "USDT", "d": "1"}
    )

    report = bot.inspect_recovery()

    assert report["complete"] is True
    assert report["stream_gap_reconciled_by_rest_snapshot"] is True
    with pytest.raises(ValueError, match="confirmation phrase"):
        bot.acknowledge_recovery("operator", "checked account", "yes")

    result = bot.acknowledge_recovery(
        "operator",
        "Compared balances, open orders and recent order history with the Binance account.",
        "I HAVE VERIFIED THE EXCHANGE STATE",
    )

    assert result["trading_unlocked"] is True
    assert bot.recovery_required is False
    assert bot.binance_user_stream_state["needs_rest_reconciliation"] is False
    assert bot.binance_user_stream_journal_ack_seq == 1
    assert bot.binance_user_stream_journal_ack_hash == report["journal_latest_hash"]


def test_recovery_ack_refuses_journal_changes_after_rest_snapshot(tmp_path):
    bot = _bot(tmp_path)
    bot.recovery_required = True
    bot.binance_user_stream_state["connected"] = True
    bot.binance_user_stream_state["connected_at"] = "2026-12-19T08:00:00"
    bot.binance_user_stream_state["needs_rest_reconciliation"] = True
    bot.exchange = SimpleNamespace(
        get_balance_snapshot=lambda: {"free": {}, "used": {}, "total": {}},
        get_open_orders=lambda: [],
        get_open_protective_ocos=lambda: [],
    )
    bot.binance_user_stream_journal.append(
        {"e": "balanceUpdate", "E": 1700000000400, "a": "USDT", "d": "1"}
    )
    report = bot.inspect_recovery()
    assert report["complete"] is True

    bot.binance_user_stream_journal.append(
        {"e": "balanceUpdate", "E": 1700000000500, "a": "USDT", "d": "2"}
    )

    with pytest.raises(RuntimeError, match="journal changed"):
        bot.acknowledge_recovery(
            "operator", "checked", "I HAVE VERIFIED THE EXCHANGE STATE"
        )
    assert bot.recovery_required is True


def test_restart_after_acknowledged_journal_still_requires_fresh_stream_reconciliation(tmp_path):
    bot = _bot(tmp_path)
    bot.recovery_required = True
    bot.binance_user_stream_state["connected"] = True
    bot.binance_user_stream_state["connected_at"] = "2026-12-19T08:00:00"
    bot.binance_user_stream_state["needs_rest_reconciliation"] = True
    bot.exchange = SimpleNamespace(
        get_balance_snapshot=lambda: {"free": {}, "used": {}, "total": {}},
        get_open_orders=lambda: [],
        get_open_protective_ocos=lambda: [],
    )
    bot.binance_user_stream_journal.append(
        {"e": "balanceUpdate", "E": 1700000000600, "a": "USDT", "d": "1"}
    )
    bot.inspect_recovery()
    bot.acknowledge_recovery(
        "operator", "verified", "I HAVE VERIFIED THE EXCHANGE STATE"
    )

    restored = _bot(tmp_path)
    restored._load_persistent_state()

    assert restored.binance_user_stream_journal_ack_seq == 1
    assert restored.recovery_required is True
    assert restored.binance_user_stream_state["connected"] is False
    assert restored.binance_user_stream_state["needs_rest_reconciliation"] is True



def test_recovery_monitor_selects_production_transport_without_starting_trading(tmp_path, monkeypatch):
    bot = _bot(tmp_path)
    bot.config.testnet = False
    bot.config.api_key = "test-key"
    bot.config.api_secret = "test-secret"
    bot.recovery_required = True
    bot.running = False
    bot._binance_user_stream_client = None
    fake_client = SimpleNamespace(start=lambda: setattr(fake_client, "started", True))
    fake_client.started = False

    class FakeProductionStream:
        def __init__(self, **kwargs):
            fake_client.kwargs = kwargs

        def start(self):
            fake_client.start()

    monkeypatch.setattr(
        "trading.trader.BinanceSpotProductionUserStream", FakeProductionStream
    )

    assert bot.start_recovery_monitor() is True
    assert fake_client.started is True
    assert bot.running is not True
    assert bot.recovery_required is True
