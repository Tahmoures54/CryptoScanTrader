# tests/test_signal_tracker_v442.py
import pytest, sqlite3, os
from signal_tracker import SignalTracker

@pytest.fixture
def tracker(tmp_path, monkeypatch):
    monkeypatch.setattr("signal_tracker._DB_PATH", str(tmp_path/"t.db"))
    monkeypatch.setattr("signal_tracker._CONFIG_PATH", str(tmp_path/"cfg.json"))
    t = SignalTracker(account_balance=10_000.0, risk_per_trade_pct=2.0)
    t.auto_trading_enabled = True
    return t

def test_fee_not_double_counted(tracker):
    """بستن یک معامله‌ی ساده: fee باید فقط یک‌بار برای ورود کسر شود."""
    # ساخت یک پوزیشن باز دستی
    # بستن آن
    # بررسی: cash = initial - notional - entry_fee + notional + gross - exit_fee
    ...

def test_open_trades_managed_when_halted(tracker):
    """وقتی halt=True، open trades همچنان باید evaluate شوند."""
    tracker.trading_halted = True
    # وارد کردن یک پوزیشن باز با SL=3%
    # قیمت را 5% پایین بیاوریم
    # باید بسته شود با reason=Stop Loss
    stats = tracker.process_cycle([...])
    assert stats["closed"] == 1
    assert stats["halted"] == 1

def test_chase_limit_respects_user_cap(tracker):
    tracker.max_chase_pct = 1.0
    tracker.base_confirmation_pct = 0.8
    # move > 1.0 باید cancell شود
    ...

def test_export_journal(tracker, tmp_path):
    # چند معامله باز و بسته کن
    n = tracker.export_journal(tmp_path/"journal.csv")
    assert n > 0
    assert (tmp_path/"journal.csv").exists()