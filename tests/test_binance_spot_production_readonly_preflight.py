import pytest

from scripts.binance_spot_production_readonly_preflight import (
    has_binance_spot_production_api_url,
    validate_spot_account_permissions,
)


def test_accepts_only_official_binance_spot_production_hosts():
    assert has_binance_spot_production_api_url({
        "api": {
            "public": "https://api.binance.com/api/v3",
            "private": "https://api.binance.com/api/v3",
        }
    })


@pytest.mark.parametrize(
    "urls",
    [
        {"api": {"public": "https://testnet.binance.vision/api"}},
        {"api": {"public": "https://fapi.binance.com/fapi/v1"}},
        {"api": {"public": "https://example.com/api"}},
        {"public": "https://api.binance.com/api/v3"},
        {"api": {
            "public": "https://api.binance.com/api/v3",
            "private": "https://testnet.binance.vision/api",
        }},
    ],
)
def test_rejects_non_production_or_mixed_api_hosts(urls):
    assert not has_binance_spot_production_api_url(urls)


def test_accepts_spot_trade_permission_with_withdrawals_disabled():
    assert validate_spot_account_permissions({
        "accountType": "SPOT",
        "canTrade": True,
        "canWithdraw": False,
        "balances": [],
    }) == 0


@pytest.mark.parametrize(
    "account",
    [
        None,
        {},
        {"accountType": "MARGIN", "canTrade": True, "canWithdraw": False, "balances": []},
        {"accountType": "SPOT", "canTrade": False, "canWithdraw": False, "balances": []},
        {"accountType": "SPOT", "canTrade": True, "canWithdraw": True, "balances": []},
        {"accountType": "SPOT", "canTrade": True, "balances": []},
        {"accountType": "SPOT", "canTrade": True, "canWithdraw": False, "balances": None},
    ],
)
def test_rejects_unsafe_or_unverifiable_account_permissions(account):
    with pytest.raises(RuntimeError):
        validate_spot_account_permissions(account)
