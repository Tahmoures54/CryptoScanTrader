# binance_data_provider.py
"""Market-data universe selection with an explicit, observable fallback chain.

Priority for the market universe:
1. CoinMarketCap public listing endpoint.
2. Binance 24h ticker universe (quote volume, not market cap).
3. CoinGecko public API (no key required).

Technical candles remain Binance data. If Binance candles are unavailable, the
provider fails closed instead of fabricating hourly data from another interval.
"""
from __future__ import annotations

import concurrent.futures
import logging
from typing import Any

import pandas as pd
import requests

from api.api_binance import BinanceClient
from api.api_coingecko import CoinGeckoClient
from analysis.indicators import compute_indicators_from_binance

logger = logging.getLogger(__name__)
CMC_LISTING_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
BLACKLIST = {"USDT", "USDC", "BUSD", "DAI", "UST", "TUSD", "USDP", "FRAX", "USDJ", "USDS", "USDD", "USDX", "GUSD"}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if pd.notna(number) else None
    except (TypeError, ValueError):
        return None


def _get_cmc_list(limit: int = 1000) -> list[dict[str, Any]]:
    """Return a validated CMC listing or an empty list on failure."""
    try:
        response = requests.get(
            f"{CMC_LISTING_URL}?start=1&limit={limit}",
            headers={"User-Agent": "CryptoScanTrader/1.0"},
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        listings = data.get("cryptoCurrencyList", []) if isinstance(data, dict) else []
        coins = []
        for item in listings:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol in BLACKLIST:
                continue
            quotes = item.get("quotes") or []
            quote = quotes[0] if quotes else {}
            coins.append({
                "symbol": symbol,
                "name": item.get("name"),
                "market_cap": _number(quote.get("marketCap")),
                "quote_volume_24h": _number(quote.get("volume24h")),
                "slug": item.get("slug"),
                "tags": item.get("tags") or [],
                "universe_source": "CoinMarketCap",
            })
        return coins
    except Exception as exc:
        logger.warning("CoinMarketCap listing failed: %s", exc)
        return []


def _get_binance_list(limit: int, client: BinanceClient | None = None) -> list[dict[str, Any]]:
    """Use Binance 24h quote volume for ranking; never label it market cap."""
    try:
        client = client or BinanceClient()
        tickers = client.fetch_tickers()
        coins = []
        for ticker in tickers:
            pair = str(ticker.get("symbol") or "").upper()
            if not pair.endswith("USDT"):
                continue
            symbol = pair[:-4]
            if not symbol or symbol in BLACKLIST:
                continue
            coins.append({
                "symbol": symbol,
                "name": symbol,
                "market_cap": None,
                "quote_volume_24h": _number(ticker.get("quoteVolume")),
                "slug": symbol.lower(),
                "tags": [],
                "universe_source": "Binance",
            })
        coins.sort(key=lambda coin: coin["quote_volume_24h"] or 0, reverse=True)
        return coins[:limit]
    except Exception as exc:
        logger.warning("Binance ticker fallback failed: %s", exc)
        return []


def _get_coingecko_list(limit: int, client: CoinGeckoClient | None = None) -> list[dict[str, Any]]:
    """Use CoinGecko's public API as the final universe fallback."""
    try:
        client = client or CoinGeckoClient()
        listings = client.get_all_listings(total=min(max(limit, 1), 500), vs_currency="usd")
        coins = []
        for item in listings or []:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol or symbol in BLACKLIST:
                continue
            coins.append({
                "symbol": symbol,
                "name": item.get("name") or symbol,
                "market_cap": _number(item.get("market_cap")),
                "quote_volume_24h": _number(item.get("total_volume")),
                "coingecko_id": item.get("id"),
                "slug": item.get("id"),
                "tags": item.get("categories") or [],
                "universe_source": "CoinGecko Public API",
            })
        return coins[:limit]
    except Exception as exc:
        logger.warning("CoinGecko public fallback failed: %s", exc)
        return []


def get_market_universe(limit: int = 1000) -> tuple[list[dict[str, Any]], str, list[str]]:
    """Resolve the market universe in priority order and report failed sources."""
    failures: list[str] = []
    for source, loader in (
        ("CoinMarketCap", lambda: _get_cmc_list(limit)),
        ("Binance", lambda: _get_binance_list(limit)),
        ("CoinGecko Public API", lambda: _get_coingecko_list(limit)),
    ):
        coins = loader()
        if coins:
            if failures:
                logger.warning(
                    "Market universe fallback: %s unavailable; using %s.",
                    ", ".join(failures), source,
                )
            return coins, source, failures
        failures.append(source)
    return [], "Unavailable", failures


def _process_coin(coin: dict[str, Any], binance_client: BinanceClient) -> dict | None:
    symbol = coin["symbol"]
    try:
        pair = f"{symbol}USDT"
        df_1h = binance_client.get_klines(pair, interval="1h", limit=200)
        df_1d = binance_client.get_klines(pair, interval="1d", limit=100)
        if df_1h is None or df_1h.empty or df_1d is None or df_1d.empty:
            return None

        indicators = compute_indicators_from_binance(df_1h, df_1d)
        if not indicators:
            return None

        indicators["Symbol"] = symbol
        indicators["Market Cap"] = coin.get("market_cap")
        indicators["Quote Volume (24h)"] = coin.get("quote_volume_24h")
        indicators["Universe Source"] = coin.get("universe_source")
        indicators["Slug"] = coin.get("slug") or coin.get("coingecko_id") or symbol.lower()
        indicators["Tags"] = coin.get("tags") or []
        indicators["Market Data Source"] = "Binance"
        return indicators
    except Exception as exc:
        logger.debug("%s candle retrieval failed: %s", symbol, exc)
        return None


def build_binance_dataframe(limit: int = 1000, max_workers: int = 3) -> pd.DataFrame:
    coins, universe_source, failures = get_market_universe(limit)
    if not coins:
        logger.error("No valid market universe returned by CoinMarketCap, Binance, or CoinGecko.")
        result = pd.DataFrame()
        result.attrs["data_sources"] = {
            "universe": "Unavailable", "candles": "Binance", "failed_sources": failures,
        }
        return result

    binance = BinanceClient()
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_process_coin, coin, binance): coin["symbol"] for coin in coins}
        for future in concurrent.futures.as_completed(futures):
            try:
                row = future.result()
                if row:
                    rows.append(row)
            except Exception as exc:
                logger.debug("%s worker failed: %s", futures[future], exc)

    df = pd.DataFrame(rows)
    df.attrs["data_sources"] = {
        "universe": universe_source,
        "candles": "Binance",
        "failed_sources": failures,
        "rows_returned": len(df),
    }
    if df.empty:
        logger.error(
            "The %s universe was available, but Binance returned no valid candle data.",
            universe_source,
        )
        return df

    if "Spread %" not in df.columns:
        df["Spread %"] = pd.NA
    if "Turnover Ratio (%)" not in df.columns:
        df["Turnover Ratio (%)"] = pd.NA
    if "Tags" not in df.columns:
        df["Tags"] = ""

    logger.info(
        "Data provider built %d rows (universe=%s, candles=Binance).",
        len(df), universe_source,
    )
    return df
