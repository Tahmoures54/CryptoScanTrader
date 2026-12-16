# binance_data_provider.py
import time
import pandas as pd
import concurrent.futures
import requests
import logging
from api.api_binance import BinanceClient
from analysis.indicators import compute_indicators_from_binance

logger = logging.getLogger(__name__)
CMC_LISTING_URL = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
BLACKLIST = {"USDT", "USDC", "BUSD", "DAI", "UST", "TUSD", "USDP", "FRAX", "USDJ", "USDS", "USDD", "USDX", "GUSD"}

def _get_cmc_list(limit: int = 1000) -> list[dict]:
    """Retrieve top cryptocurrencies, with fallback to Binance only if CMC fails."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    try:
        resp = requests.get(f"{CMC_LISTING_URL}?start=1&limit={limit}", headers=headers, timeout=10)
        resp.raise_for_status()
        data = resp.json().get("data", {}).get("cryptoCurrencyList", [])
        coins = []
        for c in data:
            sym = c.get("symbol", "").strip().upper()
            if not sym or sym in BLACKLIST: continue
            quote = c.get("quotes", [{}])[0]
            coins.append({"symbol": sym, "market_cap": quote.get("marketCap", 0.0)})
        if coins: return coins
    except Exception as e:
        logger.warning("CMC API failed (%s). Falling back to Binance top volume.", e)
    
    # Fallback: Get top USDT pairs by volume from Binance
    try:
        bc = BinanceClient()
        ticker_data = bc.fetch_tickers()
        # Filter USDT pairs, sort by quote volume
        usdt_pairs = [
            {"symbol": s["symbol"].replace("USDT", ""), "market_cap": float(s.get("quoteVolume", 0))}
            for s in ticker_data if s["symbol"].endswith("USDT") and not s["symbol"].replace("USDT", "") in BLACKLIST
        ]
        usdt_pairs = sorted(usdt_pairs, key=lambda x: x["market_cap"], reverse=True)[:limit]
        return usdt_pairs
    except Exception as e:
        logger.error("Binance fallback failed: %s", e)
        return []

def _process_coin(symbol: str, market_cap: float, binance_client: BinanceClient) -> dict | None:
    try:
        bin_sym = symbol + "USDT"
        df_1h = binance_client.get_klines(bin_sym, interval="1h", limit=200)
        df_1d = binance_client.get_klines(bin_sym, interval="1d", limit=100)
        if df_1h is None or df_1h.empty or df_1d is None or df_1d.empty: return None

        indicators = compute_indicators_from_binance(df_1h, df_1d)
        if not indicators: return None

        indicators["Symbol"] = symbol
        indicators["Market Cap"] = market_cap
        return indicators
    except Exception as exc:
        logger.debug(f"✗ {symbol}: {exc}")
        return None

def build_binance_dataframe(limit: int = 1000, max_workers: int = 3) -> pd.DataFrame:
    coins = _get_cmc_list(limit)
    if not coins:
        logger.error("No coins retrieved from CMC or Binance.")
        return pd.DataFrame()

    binance = BinanceClient()
    rows = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_sym = {executor.submit(_process_coin, c["symbol"], c["market_cap"], binance): c["symbol"] for c in coins}
        for future in concurrent.futures.as_completed(future_to_sym):
            sym = future_to_sym[future]
            try:
                result = future.result()
                if result: rows.append(result)
            except Exception as exc:
                logger.debug(f"✗ {sym} (thread error): {exc}")

    df = pd.DataFrame(rows)
    if df.empty: return df

    # Ensure expected columns exist
    if "Spread %" not in df.columns: df["Spread %"] = 0.5
    if "Turnover Ratio (%)" not in df.columns: df["Turnover Ratio (%)"] = 0.5
    if "Tags" not in df.columns: df["Tags"] = ""
    
    logger.info(f"Data provider built {len(df)} rows.")
    return df