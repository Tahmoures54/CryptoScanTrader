"""Free market scanning is unlimited and independent of Premium entitlements."""

from datetime import datetime, timezone

from core import user_status


def _free_status(**overrides):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    status = {
        "device_id": "device-a",
        "plan": "free",
        "trial_active": False,
        "trial_start": None,
        "bot_trial_active": False,
        "bot_trial_start": None,
        "refresh_count": 0,
        "last_refresh_date": today,
        "used_tx_hashes": [],\n        "last_system_time": 0,
    }
    status.update(overrides)
    return status


def test_free_scanning_is_allowed_with_zero_legacy_credits():
    assert user_status.can_refresh(status=_free_status(refresh_count=0)) is True


def test_free_scanning_is_allowed_with_negative_legacy_credit_value():
    # A stale/corrupt legacy counter must not become a commercial scan gate.
    assert user_status.can_refresh(status=_free_status(refresh_count=-1)) is True


def test_scan_consumption_is_a_backward_compatible_noop(tmp_path, monkeypatch):
    state = _free_status()
    writes = []
    monkeypatch.setattr(user_status, "USER_STATUS_FILE", str(tmp_path / "status.enc"))
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda *args: writes.append(args))

    assert user_status.consume_refresh("device-a") is True
    assert writes == []


def test_unverifiable_status_still_fails_closed():
    assert user_status.can_refresh(status={"status_integrity_error": True}) is False
