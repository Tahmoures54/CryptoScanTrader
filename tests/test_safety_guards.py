import threading

import pytest

from trading.trader import TradingBot


def test_stop_preserves_open_positions_and_pending_orders():
    bot = object.__new__(TradingBot)
    bot.lock = threading.RLock()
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


def test_live_exchange_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("CRYPTOSCANNER_ALLOW_LIVE_TRADING", raising=False)
    bot = object.__new__(TradingBot)

    class Config:
        exchange = "binance"
        quote_currency = "USDT"
        testnet = False

    bot.config = Config()

    with pytest.raises(RuntimeError, match="Live trading is disabled by default"):
        bot._init_exchange()
