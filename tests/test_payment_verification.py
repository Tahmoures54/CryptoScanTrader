"""Regression tests for the local USDT subscription verifier."""

from datetime import datetime, timezone

import pytest

from core import user_status
from core.config import PLAN_PRICE_MAP, USDT_TOKEN_ID, WALLET_ADDRESS


@pytest.mark.parametrize("months", [1, 3, 12])
def test_payment_verifier_accepts_configured_plan_amount(monkeypatch, months):
    device_id = "premium-test-device"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = {
        "device_id": device_id,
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
    saved = []
    monkeypatch.setattr(user_status, "_read_raw", lambda _did: dict(state))
    monkeypatch.setattr(user_status, "_write_raw", lambda status, _did: saved.append(dict(status)))

    tx_hash = "a" * 64
    expected_units = int(PLAN_PRICE_MAP[months] * 1_000_000)
    response = {
        "contractRet": "SUCCESS",
        "confirmed": True,
        "confirmations": 1,
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "owner_address": "TTestSenderAddress",
        "trigger_info": {
            "contract_address": USDT_TOKEN_ID,
            "parameter": {
                "_to": WALLET_ADDRESS,
                "_value": str(expected_units),
            },
        },
    }
    calls = []

    def fetch_func(url, params, headers):
        calls.append((url, params, headers))
        return response

    ok, error = user_status.verify_usdt_transaction(
        tx_hash=tx_hash,
        months=months,
        fetch_func=fetch_func,
        device_id=device_id,
    )

    assert ok, error
    assert len(calls) == 1
    assert "transaction-info" in calls[0][0]
    assert saved
    assert saved[-1]["plan"] == f"{months}months"
    assert tx_hash in saved[-1]["used_tx_hashes"]


def test_payment_verifier_requires_network_fetcher():
    ok, error = user_status.verify_usdt_transaction(
        tx_hash="b" * 64,
        months=1,
        fetch_func=None,
        device_id="premium-test-device",
    )

    assert not ok
    assert error == "No network function provided."
