"""Regression coverage for fail-closed core user-status persistence."""

import time
from datetime import datetime, timezone

from core import user_status


def test_corrupt_status_does_not_regrant_trial_or_overwrite_file(tmp_path, monkeypatch):
    path = tmp_path / "user_status.enc"
    original = b"corrupted-ciphertext"
    path.write_bytes(original)
    monkeypatch.setattr(user_status, "USER_STATUS_FILE", str(path))

    status = user_status.load_user_status("device-a")

    assert status["trial_active"] is False
    assert status["bot_trial_active"] is False
    assert status["refresh_count"] == 0
    assert status["status_integrity_error"] is True
    assert path.read_bytes() == original


def test_corrupt_status_denies_refresh_consumption(tmp_path, monkeypatch):
    path = tmp_path / "user_status.enc"
    path.write_bytes(b"not-a-valid-encrypted-status")
    monkeypatch.setattr(user_status, "USER_STATUS_FILE", str(path))

    assert user_status.consume_refresh("device-a") is False
    assert path.read_bytes() == b"not-a-valid-encrypted-status"


def test_free_scan_does_not_depend_on_legacy_credit_persistence(monkeypatch):
    state = {
        "device_id": "device-a", "plan": "free", "trial_active": False,
        "trial_start": None, "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "used_tx_hashes": [],
    }
    writes = []
    monkeypatch.setattr(user_status, "load_user_status", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda *args: writes.append(args))

    # Daily scan credits are retired; the legacy counter must not block scans
    # or trigger persistence writes, even when storage is unavailable.
    assert user_status.consume_refresh("device-a") is True
    assert writes == []


def test_status_read_does_not_rewrite_unchanged_timestamp(monkeypatch):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    saved_timestamp = time.time() - 30
    state = {
        "device_id": "device-a", "plan": "free", "trial_active": False,
        "trial_start": None, "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "last_refresh_date": today, "used_tx_hashes": [],
        "last_system_time": saved_timestamp,
    }
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    writes = []
    monkeypatch.setattr(user_status, "_write_raw", lambda *args: writes.append(args))

    result = user_status.load_user_status("device-a")

    assert result["last_system_time"] == saved_timestamp
    assert writes == []


def test_direct_premium_activation_is_disabled():
    import pytest

    with pytest.raises(PermissionError, match="verify_usdt_transaction"):
        user_status.activate_premium_plan(1, device_id="device-a")


def test_save_does_not_overwrite_existing_corrupt_status(tmp_path, monkeypatch):
    import pytest

    path = tmp_path / "user_status.enc"
    original = b"corrupt-existing-state"
    path.write_bytes(original)
    monkeypatch.setattr(user_status, "USER_STATUS_FILE", str(path))

    with pytest.raises(user_status.StatusIntegrityError):
        user_status.save_user_status({
            "device_id": "device-a", "plan": "free", "trial_active": True,
            "trial_start": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        }, "device-a")

    assert path.read_bytes() == original
