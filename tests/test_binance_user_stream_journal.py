import json

import pytest

from trading.binance_user_stream_journal import (
    BinanceUserStreamJournal,
    JournalIntegrityError,
)


def test_journal_appends_and_verifies_hash_chained_events(tmp_path):
    journal = BinanceUserStreamJournal(tmp_path / "events.jsonl")
    first = {"e": "executionReport", "s": "BTCUSDT", "i": 7, "z": "0.1"}
    second = {"e": "listStatus", "s": "BTCUSDT", "g": 9}

    seq1, hash1 = journal.append(first)
    seq2, hash2 = journal.append(second)

    assert seq1 == 1
    assert seq2 == 2
    assert hash1 != hash2
    assert journal.read_verified() == [first, second]


def test_journal_detects_tampered_event(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = BinanceUserStreamJournal(path)
    journal.append({"e": "balanceUpdate", "a": "USDT"})
    record = json.loads(path.read_text(encoding="utf-8"))
    record["event"]["a"] = "BTC"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")

    with pytest.raises(JournalIntegrityError, match="integrity"):
        journal.read_verified()


def test_journal_rejects_truncated_final_record(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = BinanceUserStreamJournal(path)
    journal.append({"e": "balanceUpdate"})
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    with pytest.raises(JournalIntegrityError, match="incomplete"):
        journal.read_verified()


def test_journal_refuses_to_append_after_corruption(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = BinanceUserStreamJournal(path)
    journal.append({"e": "balanceUpdate"})
    path.write_text("{broken}\n", encoding="utf-8")

    with pytest.raises(JournalIntegrityError):
        journal.append({"e": "executionReport"})


def test_journal_enforces_size_limit_without_truncating_history(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = BinanceUserStreamJournal(path, max_bytes=100)
    with pytest.raises(JournalIntegrityError, match="size limit"):
        journal.append({"e": "executionReport", "payload": "x" * 200})
    assert not path.exists() or path.stat().st_size == 0


def test_journal_rejects_non_json_event_before_file_write(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = BinanceUserStreamJournal(path)
    with pytest.raises(JournalIntegrityError, match="valid finite JSON"):
        journal.append({"e": "executionReport", "bad": object()})
    assert not path.exists()
