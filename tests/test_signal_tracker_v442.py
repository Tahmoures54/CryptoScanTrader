import sqlite3

import pytest

from signal_tracker import SignalTracker


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    db_path = tmp_path / "tracker.sqlite3"
    monkeypatch.setattr("signal_tracker._DB_PATH", str(db_path))
    monkeypatch.setattr("signal_tracker._CONFIG_PATH", str(tmp_path / "cfg.json"))
    instance = SignalTracker(account_balance=10_000.0, risk_per_trade_pct=2.0)
    instance.auto_trading_enabled = True
    return instance


def test_fee_is_counted_once_in_realized_pnl():
    result = SignalTracker._evaluate_trade(
        side="long",
        entry=100.0,
        cur_price=110.0,
        stop=None,
        extreme=None,
        signal="",
        params={
            "stop_loss_pct": 3.0,
            "take_profit_pct": 7.0,
            "trailing_stop_enabled": False,
            "reverse_signal_exit_enabled": False,
            "trading_fee_pct": 0.1,
        },
        size=100.0,
    )
    assert result["should_close"] is True
    # Entry fee is deducted from cash at entry; this value subtracts only exit fee.
    assert result["pnl_amount"] == pytest.approx(689.3)
    assert result["exit_fee"] == pytest.approx(10.7)


def test_open_trades_are_managed_even_when_new_entries_are_halted(tracker):
    with tracker._get_conn() as conn:
        conn.execute(
            """
            INSERT INTO trades (
                trade_uid, asset_key, symbol, side, entry_time, entry_price,
                entry_signal, status, current_stop_loss, position_size,
                sl_pct, tp_pct, trail_activation_pct, trail_distance_pct,
                max_hold_minutes, be_locked, fees_paid
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "halted-open-trade", "sym:BTC", "BTC", "long",
                "2026-12-16 10:00:00", 100.0, "Buy Signal", "open",
                97.0, 100.0, 3.0, 7.0, 2.5, 1.0, 7200, 0, 0.1,
            ),
        )
        conn.commit()

    tracker.trading_halted = True
    stats = tracker.process_cycle([
        {"Symbol": "BTC", "Price": 95.0, "Signal": "Neutral"}
    ])

    assert stats["closed"] == 1
    assert stats["halted"] == 1
    with tracker._get_conn() as conn:
        statuses = conn.execute("SELECT status FROM trades").fetchall()
    assert statuses == [("closed",)]


def test_user_chase_cap_is_preserved(tracker):
    tracker.max_chase_pct = 1.0
    tracker.base_confirmation_pct = 0.8
    tracker._validate_config_ranges()
    assert tracker.max_chase_pct == pytest.approx(1.0)


def test_export_journal_exports_closed_trades(tracker, tmp_path):
    with tracker._get_conn() as conn:
        conn.execute(
            """
            INSERT INTO trades (
                trade_uid, asset_key, symbol, side, entry_time, entry_price,
                entry_signal, status, exit_time, exit_price, pnl_pct_net,
                pnl_amount, exit_reason, result, position_size, fees_paid
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "journal-trade-1", "sym:BTC", "BTC", "long",
                "2026-12-16 10:00:00", 100.0, "Buy Signal", "closed",
                "2026-12-16 11:00:00", 110.0, 9.79, 989.0,
                "Take Profit", "win", 100.0, 0.1,
            ),
        )
        conn.commit()

    output = tmp_path / "journal.csv"
    count = tracker.export_journal(output)

    assert count == 1
    assert output.exists()
    assert "journal-trade-1" in output.read_text(encoding="utf-8")



def test_legacy_config_and_database_are_migrated_without_overwrite(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    appdata = tmp_path / "appdata"
    legacy.mkdir()
    appdata.mkdir()
    legacy_db = legacy / "signal_log.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute("CREATE TABLE legacy_marker (value TEXT)")
        conn.execute("INSERT INTO legacy_marker VALUES ('preserve-me')")
    (legacy / "bot_config.json").write_text(
        '{"max_open_positions": 4}', encoding="utf-8"
    )

    target_db = appdata / "signal_log.db"
    target_config = appdata / "bot_config.json"
    monkeypatch.setattr("signal_tracker._LEGACY_DATA_DIR", legacy)
    monkeypatch.setattr("signal_tracker._DB_PATH", str(target_db))
    monkeypatch.setattr("signal_tracker._CONFIG_PATH", str(target_config))
    monkeypatch.setattr("signal_tracker.APPDATA_DIR", str(appdata))

    instance = SignalTracker()
    assert instance.max_open_trades == 4
    assert target_config.exists()
    with sqlite3.connect(target_db) as conn:
        row = conn.execute("SELECT value FROM legacy_marker").fetchone()
    assert row == ("preserve-me",)
    assert legacy_db.exists()



def test_disabled_paper_engine_records_signal_as_unexecuted(tracker):
    tracker.auto_trading_enabled = False
    tracker.process_cycle([
        {"Symbol": "BTC", "Price": 100.0, "Signal": "Buy Signal"}
    ])
    assert tracker.last_signal_decisions["BTC"] == "paper_trading_disabled"
