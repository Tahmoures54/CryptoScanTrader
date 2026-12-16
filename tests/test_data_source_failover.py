from unittest.mock import Mock

import pandas as pd

import binance_data_provider as provider
from api.api_binance import BinanceClient


def test_market_universe_falls_back_to_binance_before_coingecko(monkeypatch):
    cmc = Mock(return_value=[])
    binance = Mock(return_value=[{
        "symbol": "BTC",
        "market_cap": None,
        "quote_volume_24h": 123.0,
        "universe_source": "Binance",
    }])
    coingecko = Mock(return_value=[{"symbol": "ETH"}])

    monkeypatch.setattr(provider, "_get_cmc_list", cmc)
    monkeypatch.setattr(provider, "_get_binance_list", binance)
    monkeypatch.setattr(provider, "_get_coingecko_list", coingecko)

    coins, source, failures = provider.get_market_universe(10)

    assert source == "Binance"
    assert coins[0]["symbol"] == "BTC"
    assert failures == ["CoinMarketCap"]
    coingecko.assert_not_called()


def test_market_universe_uses_public_coingecko_as_third_source(monkeypatch):
    monkeypatch.setattr(provider, "_get_cmc_list", Mock(return_value=[]))
    monkeypatch.setattr(provider, "_get_binance_list", Mock(return_value=[]))
    monkeypatch.setattr(
        provider,
        "_get_coingecko_list",
        Mock(return_value=[{
            "symbol": "ETH",
            "market_cap": 1000.0,
            "quote_volume_24h": 20.0,
            "universe_source": "CoinGecko Public API",
        }]),
    )

    coins, source, failures = provider.get_market_universe(10)

    assert source == "CoinGecko Public API"
    assert coins[0]["symbol"] == "ETH"
    assert failures == ["CoinMarketCap", "Binance"]


def test_market_universe_fails_closed_when_all_sources_fail(monkeypatch):
    monkeypatch.setattr(provider, "_get_cmc_list", Mock(return_value=[]))
    monkeypatch.setattr(provider, "_get_binance_list", Mock(return_value=[]))
    monkeypatch.setattr(provider, "_get_coingecko_list", Mock(return_value=[]))

    coins, source, failures = provider.get_market_universe(10)

    assert coins == []
    assert source == "Unavailable"
    assert failures == ["CoinMarketCap", "Binance", "CoinGecko Public API"]


def test_binance_fallback_does_not_mislabel_quote_volume_as_market_cap():
    client = object.__new__(BinanceClient)
    client.fetch_tickers = Mock(return_value=[
        {"symbol": "BTCUSDT", "quoteVolume": "2500000"},
        {"symbol": "ETHUSDT", "quoteVolume": "1200000"},
        {"symbol": "USDCUSDT", "quoteVolume": "900000"},
    ])

    coins = provider._get_binance_list(10, client=client)

    assert [coin["symbol"] for coin in coins] == ["BTC", "ETH"]
    assert coins[0]["market_cap"] is None
    assert coins[0]["quote_volume_24h"] == 2500000.0


def test_binance_ticker_client_returns_only_valid_ticker_records(monkeypatch):
    client = object.__new__(BinanceClient)
    client._request = Mock(return_value=[
        {"symbol": "BTCUSDT", "quoteVolume": "100"},
        {"symbol": "ETHUSDT", "quoteVolume": "50"},
        None,
        {"quoteVolume": "10"},
    ])

    result = client.fetch_tickers()

    assert result == [
        {"symbol": "BTCUSDT", "quoteVolume": "100"},
        {"symbol": "ETHUSDT", "quoteVolume": "50"},
    ]
    client._request.assert_called_once_with(
        "https://api.binance.com/api/v3/ticker/24hr"
    )


def test_coin_universe_metadata_survives_empty_candle_result(monkeypatch):
    monkeypatch.setattr(
        provider,
        "get_market_universe",
        Mock(return_value=(
            [{"symbol": "BTC", "market_cap": 1.0, "universe_source": "CoinMarketCap"}],
            "CoinMarketCap",
            [],
        )),
    )
    client = Mock()
    client.get_klines.return_value = pd.DataFrame()
    monkeypatch.setattr(provider, "BinanceClient", Mock(return_value=client))

    result = provider.build_binance_dataframe(limit=1, max_workers=1)

    assert result.empty
    assert result.attrs["data_sources"]["universe"] == "CoinMarketCap"
    assert result.attrs["data_sources"]["candles"] == "Binance"
