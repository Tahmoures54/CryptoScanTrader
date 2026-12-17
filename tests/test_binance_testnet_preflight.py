from scripts.binance_spot_testnet_preflight import has_binance_spot_testnet_api_url


def test_preflight_accepts_binance_spot_testnet_api_url():
    urls = {
        "api": {
            "public": "https://testnet.binance.vision/api/v3",
            "private": "https://testnet.binance.vision/api/v3",
        }
    }
    assert has_binance_spot_testnet_api_url(urls)


def test_preflight_rejects_binance_production_api_url():
    urls = {"api": {"public": "https://api.binance.com/api/v3"}}
    assert not has_binance_spot_testnet_api_url(urls)


def test_preflight_rejects_unrelated_testnet_host():
    urls = {"api": {"public": "https://testnet.example.com"}}
    assert not has_binance_spot_testnet_api_url(urls)


def test_preflight_rejects_missing_api_urls():
    assert not has_binance_spot_testnet_api_url({})
