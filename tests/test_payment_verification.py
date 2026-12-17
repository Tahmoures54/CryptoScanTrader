"""Local Premium verification: real transfer parsing plus device-local replay protection."""

from datetime import datetime, timezone

from core import user_status


def _valid_response(tx_hash):
    return {
        "hash": tx_hash,
        "confirmed": True,
        "revert": False,
        "contractRet": "SUCCESS",
        "confirmations": 20,
        "ownerAddress": "TExampleSender",
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "trc20TransferInfo": [{
            "status": 0,
            "contract_address": user_status.USDT_TOKEN_ID,
            "symbol": "USDT",
            "type": "Transfer",
            "tokenType": "trc20",
            "to_address": user_status.WALLET_ADDRESS,
            "decimals": 6,
            "amount_str": str(int(user_status._PLAN_PRICE_MAP[1] * 1_000_000)),
        }],
    }


def _state():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "device_id": "premium-test-device", "plan": "free",
        "trial_active": False, "trial_start": None,
        "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "last_refresh_date": today,
        "used_tx_hashes": [], "last_system_time": 0,
    }


def test_valid_chain_response_activates_and_records_hash_once(monkeypatch):
    tx_hash = "a" * 64
    state = _state()
    writes = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda st, _did: (writes.append(dict(st)), state.update(st)))
    monkeypatch.setattr(user_status, "load_user_status", lambda _did=None: dict(state))

    ok, message = user_status.verify_usdt_transaction(
        tx_hash, 1, fetch_func=lambda requested: _valid_response(requested),
        device_id="premium-test-device",
    )

    assert ok, message
    assert state["plan"] == "1months"
    assert state["plan_expiry"]
    assert tx_hash in state["used_tx_hashes"]
    assert user_status.is_premium_active(status=state)
    assert len(writes) == 1


def test_replayed_hash_is_rejected_without_second_grant(monkeypatch):
    tx_hash = "b" * 64
    state = _state()
    state["used_tx_hashes"] = [tx_hash]
    calls = []
    monkeypatch.setattr(user_status, "load_user_status", lambda _did=None: dict(state))
    ok, error = user_status.verify_usdt_transaction(
        tx_hash, 1, fetch_func=lambda requested: calls.append(requested) or _valid_response(requested),
        device_id="premium-test-device",
    )
    assert not ok
    assert "already been used" in error
    assert calls == []


def test_wrong_recipient_or_amount_is_rejected():
    tx_hash = "c" * 64
    response = _valid_response(tx_hash)
    response["trc20TransferInfo"][0]["to_address"] = "TWrongRecipient"
    ok, error = user_status._validate_tx_response(response, user_status._PLAN_PRICE_MAP[1], tx_hash)
    assert not ok
    assert "configured wallet" in error


def test_local_plan_expiry_is_checked():
    assert user_status.is_premium_active(status={
        "plan": "12months", "plan_expiry": "2099-12-31"
    })
    assert not user_status.is_premium_active(status={
        "plan": "12months", "plan_expiry": "2000-01-01"
    })


def test_direct_local_activation_is_rejected():
    import pytest
    with pytest.raises(PermissionError):
        user_status.activate_premium_plan(1, device_id="premium-test-device", tx_hash="d" * 64)


def test_verifier_rejects_bad_hash_and_plan_before_network():
    ok, error = user_status.verify_usdt_transaction(
        tx_hash="bad", months=1, fetch_func=lambda *_: {},
        device_id="premium-test-device",
    )
    assert not ok
    assert "64 hexadecimal" in error
    ok, error = user_status.verify_usdt_transaction(
        tx_hash="e" * 64, months=2, fetch_func=lambda *_: {},
        device_id="premium-test-device",
    )
    assert not ok
    assert "Invalid months" in error
