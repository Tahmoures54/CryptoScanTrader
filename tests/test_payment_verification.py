"""Regression tests for the documented TronScan USDT payment verifier."""

from datetime import datetime, timezone

import pytest

from core import user_status
from core.config import PLAN_PRICE_MAP, USDT_TOKEN_ID, WALLET_ADDRESS


def _response(tx_hash, months=1, **overrides):
    amount_units = int(PLAN_PRICE_MAP[months] * 1_000_000)
    response = {
        "hash": tx_hash,
        "ownerAddress": "TTestSenderAddress",
        "confirmed": True,
        "revert": False,
        "contractRet": "SUCCESS",
        "confirmations": 1,
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "trc20TransferInfo": [{
            "from_address": "TTestSenderAddress",
            "to_address": WALLET_ADDRESS,
            "contract_address": USDT_TOKEN_ID,
            "amount_str": str(amount_units),
            "decimals": 6,
            "symbol": "USDT",
            "type": "Transfer",
            "tokenType": "trc20",
            "status": 0,
        }],
        # These decoded call fields must never be treated as proof of payment.
        "trigger_info": {
            "contract_address": USDT_TOKEN_ID,
            "parameter": {"_to": WALLET_ADDRESS, "_value": str(amount_units)},
        },
    }
    response.update(overrides)
    return response


@pytest.mark.parametrize("months", [1, 3, 12])
def test_payment_verifier_accepts_documented_successful_transfer(monkeypatch, months):
    device_id = "premium-test-device"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = {
        "device_id": device_id, "plan": "free", "trial_active": False,
        "trial_start": None, "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "last_refresh_date": today,
        "used_tx_hashes": [], "last_system_time": 0,
    }
    saved = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: saved.append(dict(status)))
    tx_hash = "a" * 64
    calls = []

    def fetch_func(url, params, headers):
        calls.append((url, params, headers))
        return _response(tx_hash, months)

    ok, error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=months, fetch_func=fetch_func, device_id=device_id,
    )

    assert ok, error
    assert len(calls) == 1
    assert calls[0][0].endswith("/api/transaction-info")
    assert calls[0][1] == {"hash": tx_hash}
    assert saved[-1]["plan"] == f"{months}months"
    assert tx_hash in saved[-1]["used_tx_hashes"]


@pytest.mark.parametrize("overrides, event_change", [
    ({"confirmed": False}, None),
    ({"confirmed": None}, None),
    ({"revert": True}, None),
    ({"revert": None}, None),
    ({"contractRet": "REVERT"}, None),
    ({"owner_address": "TLegacyFieldOnly"}, None),
    ({"hash": "b" * 64}, None),
    ({}, {"status": 1}),
    ({}, {"status": None}),
    ({}, {"contract_address": "TWrongToken"}),
    ({}, {"symbol": "OTHER"}),
    ({}, {"type": "Approval"}),
    ({}, {"tokenType": "trc10"}),
    ({}, {"to_address": "TWrongRecipient"}),
    ({}, {"decimals": 18}),
    ({}, {"amount_str": "not-a-number"}),
])
def test_payment_verifier_rejects_unverified_or_mismatched_event(
    monkeypatch, overrides, event_change
):
    tx_hash = "c" * 64
    response = _response(tx_hash, **overrides)
    if "owner_address" in overrides:
        response.pop("ownerAddress", None)
    if event_change:
        response["trc20TransferInfo"][0].update(event_change)

    monkeypatch.setattr(user_status, "_read_raw", lambda _did: {
        "device_id": "premium-test-device", "used_tx_hashes": [],
    })
    writes = []
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: writes.append(status))

    ok, _error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=lambda *_args: response,
        device_id="premium-test-device",
    )

    assert not ok
    assert not writes


def test_trigger_info_without_actual_transfer_event_is_rejected(monkeypatch):
    tx_hash = "d" * 64
    response = _response(tx_hash)
    response["trc20TransferInfo"] = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: {
        "device_id": "premium-test-device", "used_tx_hashes": [],
    })
    writes = []
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: writes.append(status))

    ok, _error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=lambda *_args: response,
        device_id="premium-test-device",
    )

    assert not ok
    assert not writes


def test_payment_verifier_rejects_future_timestamp(monkeypatch):
    tx_hash = "e" * 64
    response = _response(tx_hash)
    response["timestamp"] = int((datetime.now(timezone.utc).timestamp() + 3600) * 1000)
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: {
        "device_id": "premium-test-device", "used_tx_hashes": [],
    })
    writes = []
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: writes.append(status))

    ok, _error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=lambda *_args: response,
        device_id="premium-test-device",
    )

    assert not ok
    assert not writes


def test_payment_verifier_requires_valid_hash_and_network_fetcher():
    ok, error = user_status.verify_usdt_transaction(
        tx_hash="not-a-transaction-hash", months=1,
        fetch_func=lambda *_args: {}, device_id="premium-test-device",
    )
    assert not ok
    assert "64 hexadecimal" in error

    ok, error = user_status.verify_usdt_transaction(
        tx_hash="b" * 64, months=1, fetch_func=None,
        device_id="premium-test-device",
    )
    assert not ok
    assert error == "No network function provided."


def test_tronscan_client_uses_public_api_without_key_by_default(monkeypatch):
    from api.api_tronscan import TronscanClient

    client = TronscanClient()
    captured = {}

    def fake_request(url, params=None, headers=None, **kwargs):
        captured.update(url=url, params=params, headers=headers, kwargs=kwargs)
        return {"hash": "f" * 64}

    monkeypatch.setattr(client, "_request", fake_request)
    tx_hash = "f" * 64
    result = client.get_transaction(tx_hash)

    assert result == {"hash": tx_hash}
    assert captured["url"] == "https://apilist.tronscanapi.com/api/transaction-info"
    assert captured["params"] == {"hash": tx_hash}
    assert client.auth_method == "none"
    assert client.api_key is None


def test_tronscan_client_still_supports_optional_api_key():
    from api.api_tronscan import TronscanClient

    client = TronscanClient(api_key="test-tronscan-key")
    assert client.auth_method == "api_key"
    assert client.auth_header == "TRON-PRO-API-KEY"
    assert client.api_key == "test-tronscan-key"


def test_payment_verifier_rejects_underpayment_even_within_old_tolerance(monkeypatch):
    tx_hash = "9" * 64
    response = _response(tx_hash)
    response["trc20TransferInfo"][0]["amount_str"] = "9500000"
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: {
        "device_id": "premium-test-device", "used_tx_hashes": [],
    })
    writes = []
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: writes.append(status))

    ok, error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=lambda *_args: response,
        device_id="premium-test-device",
    )

    assert not ok
    assert "exactly 10.00 USDT" in error
    assert writes == []


def test_payment_replay_history_is_not_pruned_after_500_entries(monkeypatch, tmp_path):
    device_id = "premium-test-device"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    old_hashes = [f"{index:064x}" for index in range(500)]
    state = {
        "device_id": device_id, "plan": "free", "trial_active": False,
        "trial_start": None, "bot_trial_active": False, "bot_trial_start": None,
        "refresh_count": 0, "last_refresh_date": today,
        "used_tx_hashes": old_hashes, "last_system_time": 0,
    }
    tx_hash = "f" * 64
    response = _response(tx_hash)
    saved = []
    monkeypatch.setattr(user_status, "USER_STATUS_FILE", str(tmp_path / "status.enc"))
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(
        user_status, "_write_raw", lambda status, _did: saved.append(dict(status))
    )

    ok, error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash, months=1, fetch_func=lambda *_args: response,
        device_id=device_id,
    )

    assert ok, error
    assert len(saved[-1]["used_tx_hashes"]) == 501
    assert saved[-1]["used_tx_hashes"][:500] == old_hashes
    assert saved[-1]["used_tx_hashes"][-1] == tx_hash
    assert (tmp_path / "status.enc.lock").exists()
