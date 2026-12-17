"""Premium activation must fail closed until a central ledger is deployed."""

from datetime import datetime, timezone

from core import user_status


def test_valid_chain_response_never_activates_or_writes_local_state(monkeypatch):
    tx_hash = "a" * 64
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = {
        "device_id": "premium-test-device", "plan": "free",
        "trial_active": False, "trial_start": None,
        "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "last_refresh_date": today,
        "used_tx_hashes": [], "last_system_time": 0,
    }
    writes = []
    calls = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda *args: writes.append(args))

    def fake_fetch(*args):
        calls.append(args)
        return {"hash": tx_hash, "confirmed": True}

    ok, error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=fake_fetch,
        device_id="premium-test-device",
    )

    assert not ok
    assert "Central Premium verification is not configured" in error
    assert calls == []
    assert writes == []


def test_local_plan_field_never_grants_premium():
    forged = {"plan": "12months", "plan_expiry": "2099-12-31"}
    assert user_status.is_premium_active(status=forged) is False
    assert user_status.has_bot_access(status=forged) is False


def test_direct_local_activation_is_rejected():
    import pytest

    with pytest.raises(PermissionError):
        user_status.activate_premium_plan(1, device_id="premium-test-device")


def test_verifier_rejects_bad_hash_and_plan_before_service_gate():
    ok, error = user_status.verify_usdt_transaction(
        tx_hash="bad", months=1, fetch_func=lambda *_: {},
        device_id="premium-test-device",
    )
    assert not ok
    assert "64 hexadecimal" in error

    ok, error = user_status.verify_usdt_transaction(
        tx_hash="b" * 64, months=2, fetch_func=lambda *_: {},
        device_id="premium-test-device",
    )
    assert not ok
    assert "Invalid months" in error
