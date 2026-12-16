"""Regression tests for key-file integrity and UserManager cache safety."""

import os

import pytest
from cryptography.fernet import Fernet

from core import encryption
from core.user_manager import UserManager


def test_key_file_is_created_once_and_reused(tmp_path):
    key_path = tmp_path / "status_key.key"

    first = encryption._load_or_create_key_file(str(key_path))
    second = encryption._load_or_create_key_file(str(key_path))

    assert first == second
    assert key_path.read_bytes() == first
    Fernet(first)


def test_corrupt_existing_key_is_preserved_and_fails_closed(tmp_path):
    key_path = tmp_path / "status_key.key"
    corrupt = b"not-a-valid-fernet-key"
    key_path.write_bytes(corrupt)

    with pytest.raises(RuntimeError, match="refusing to replace"):
        encryption._load_or_create_key_file(str(key_path))

    assert key_path.read_bytes() == corrupt


def test_key_file_permissions_are_restrictive_on_posix(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX permission bits are not available on this platform")

    key_path = tmp_path / "status_key.key"
    encryption._load_or_create_key_file(str(key_path))

    assert key_path.stat().st_mode & 0o777 == 0o600


def test_user_manager_status_returns_a_deep_copy():
    manager = UserManager.__new__(UserManager)
    manager._status = {
        "plan": "free",
        "used_tx_hashes": ["first"],
        "metadata": {"source": "local"},
    }

    snapshot = manager.status
    snapshot["used_tx_hashes"].append("injected")
    snapshot["metadata"]["source"] = "modified"

    assert manager._status["used_tx_hashes"] == ["first"]
    assert manager._status["metadata"]["source"] == "local"


def test_context_manager_exit_does_not_save_stale_cache(monkeypatch):
    manager = UserManager.__new__(UserManager)
    calls = []
    monkeypatch.setattr(manager, "_save", lambda: calls.append("saved"))

    manager.__exit__(None, None, None)

    assert calls == []


def test_unexpected_status_load_failure_is_marked_as_integrity_error(monkeypatch):
    manager = UserManager.__new__(UserManager)
    manager.device_id = "device-test"

    def fail_load(_device_id):
        raise OSError("status storage unavailable")

    monkeypatch.setattr("core.user_manager._us.load_user_status", fail_load)
    manager._load()

    assert manager._status["status_integrity_error"] is True
    assert manager._status["trial_active"] is False
    assert manager._status["bot_trial_active"] is False
    assert manager._status["refresh_count"] == 0


def test_corrupt_scan_limit_key_denies_allowance_without_resetting(tmp_path, monkeypatch):
    key_path = tmp_path / "limit_key.key"
    limit_path = tmp_path / "scan_limit.enc"
    key_path.write_bytes(b"damaged-key")

    monkeypatch.setattr(encryption, "APPDATA_DIR", str(tmp_path))
    monkeypatch.setattr(encryption, "ENCRYPTED_LIMIT_FILE", str(limit_path))

    assert encryption.init_scan_limit() == 0
    assert key_path.read_bytes() == b"damaged-key"
    assert not limit_path.exists()
