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
    bot.config = SimpleNamespace(exchange="binance", testnet=True)
    bot.binance_user_stream_state = new_user_stream_state()
    bot.binance_user_stream_journal = BinanceUserStreamJournal(
        tmp_path / "events.jsonl"
    )
    bot.positions = {}
    bot.pending_orders = {}
    bot.recovery_required = False
    bot._persist_state = lambda: True
    return bot


def test_stream_event_is_journaled_before_reducer_accepts_it(tmp_path):
    bot = _bot(tmp_path)
    event = {"e": "balanceUpdate", "E": 1700000000100, "a": "USDT", "d": "1"}

    result = bot.handle_binance_user_stream_event(event)

    assert result["accepted"] is True
    assert bot.binance_user_stream_journal.read_verified() == [event]
    assert bot.binance_user_stream_state["last_event_time"] == 1700000000100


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
