"""Premium payment verification and local replay-ledger regression tests."""

from datetime import datetime, timedelta, timezone

import pytest

from core import user_status


TX_HASH = "a" * 64


def _valid_response(tx_hash=TX_HASH, **overrides):
    response = {
        "hash": tx_hash,
        "confirmed": True,
        "revert": False,
        "contractRet": "SUCCESS",
        "contract_type": "trc20",
        "confirmations": 20,
        "ownerAddress": "TExampleSender",
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "trc20TransferInfo": [{
            "status": 0,
            "contract_address": user_status.USDT_TOKEN_ID,
            "symbol": "USDT",
            "type": "Transfer",
            "to_address": user_status.WALLET_ADDRESS,
            "decimals": 6,
            "amount_str": str(int(user_status._PLAN_PRICE_MAP[1] * 1_000_000)),
        }],
    }
    response.update(overrides)
    return response


def _state():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "device_id": "premium-test-device",
        "plan": "free",
        "trial_active": False,
        "trial_start": None,
        "bot_trial_active": False,
        "bot_trial_start": None,
        "refresh_count": 0,
        "last_refresh_date": today,
        "used_tx_hashes": [],
        "last_system_time": 0,
    }


def test_valid_confirmed_transfer_grants_and_records_hash_once(monkeypatch):
    state = _state()
    writes = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(
        user_status, "_write_raw",
        lambda value, _did: (writes.append(dict(value)), state.update(value)),
    )
    monkeypatch.setattr(user_status, "load_user_status", lambda _did=None: dict(state))

    ok, message = user_status.verify_usdt_transaction(
        TX_HASH, 1, fetch_func=lambda requested: _valid_response(requested),
        device_id="premium-test-device",
    )

    assert ok, message
    assert state["plan"] == "1months"
    assert state["plan_expiry"]
    assert TX_HASH in state["used_tx_hashes"]
    assert user_status.is_premium_active(status=state)
    assert len(writes) == 1


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(confirmed=False),
    lambda r: r.update(revert=True),
    lambda r: r.update(contractRet="REVERT"),
    lambda r: r.update(contract_type="trc10"),
    lambda r: r.update(hash="b" * 64),
    lambda r: r.update(timestamp=int((datetime.now(timezone.utc) - timedelta(hours=49)).timestamp() * 1000)),
    lambda r: r["trc20TransferInfo"][0].update(status=1),
    lambda r: r["trc20TransferInfo"][0].update(contract_address="TWrongContract"),
    lambda r: r["trc20TransferInfo"][0].update(to_address="TWrongRecipient"),
    lambda r: r["trc20TransferInfo"][0].update(symbol="FAKE"),
    lambda r: r["trc20TransferInfo"][0].update(type="Approval"),
    lambda r: r["trc20TransferInfo"][0].update(amount_str="1"),
    lambda r: r["trc20TransferInfo"][0].update(decimals=18),
])
def test_invalid_or_non_payment_transactions_are_rejected(mutation):
    response = _valid_response()
    mutation(response)
    ok, reason = user_status._validate_tx_response(
        response, user_status._PLAN_PRICE_MAP[1], TX_HASH
    )
    assert not ok
    assert reason


def test_decoded_call_without_successful_event_status_is_rejected():
    response = _valid_response()
    response["trc20TransferInfo"][0].pop("status")
    ok, reason = user_status._validate_tx_response(
        response, user_status._PLAN_PRICE_MAP[1], TX_HASH
    )
    assert not ok
    assert "successful USDT transfer" in reason


def test_replayed_hash_is_rejected_before_network_request(monkeypatch):
    state = _state()
    state["used_tx_hashes"] = [TX_HASH]
    calls = []
    monkeypatch.setattr(user_status, "load_user_status", lambda _did=None: dict(state))
    ok, reason = user_status.verify_usdt_transaction(
        TX_HASH, 1, fetch_func=lambda requested: calls.append(requested) or _valid_response(requested),
        device_id="premium-test-device",
    )
    assert not ok
    assert "already been used" in reason
    assert calls == []


def test_save_user_status_preserves_replay_history_from_stale_snapshot(monkeypatch):
    existing = _state()
    existing["used_tx_hashes"] = ["a" * 64]
    writes = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(existing))
    monkeypatch.setattr(user_status, "_write_raw", lambda value, _did: writes.append(dict(value)))

    stale = _state()
    stale["used_tx_hashes"] = ["B" * 64]
    user_status.save_user_status(stale, "premium-test-device")

    assert writes[0]["used_tx_hashes"] == ["a" * 64, "b" * 64]


def test_local_plan_expiry_is_checked_and_integrity_errors_fail_closed():
    assert user_status.is_premium_active(status={
        "plan": "12months", "plan_expiry": "2099-12-31"
    })
    assert not user_status.is_premium_active(status={
        "plan": "12months", "plan_expiry": "2000-01-01"
    })
    assert not user_status.is_premium_active(status={
        "plan": "12months", "plan_expiry": "2099-12-31",
        "status_integrity_error": True,
    })


def test_direct_local_activation_is_rejected():
    with pytest.raises(PermissionError):
        user_status.activate_premium_plan(1, device_id="premium-test-device", tx_hash=TX_HASH)


def test_verifier_rejects_bad_hash_and_plan_before_network():
    calls = []
    ok, reason = user_status.verify_usdt_transaction(
        "bad", 1, fetch_func=lambda *_: calls.append(True),
        device_id="premium-test-device",
    )
    assert not ok and "64 hexadecimal" in reason
    ok, reason = user_status.verify_usdt_transaction(
        "b" * 64, 2, fetch_func=lambda *_: calls.append(True),
        device_id="premium-test-device",
    )
    assert not ok and "Invalid months" in reason
    assert calls == []
