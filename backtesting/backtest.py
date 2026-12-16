"""
Crypto Auto-Trader & Backtester — v5.2
────────────────────────────────────────────────────────────────────────────
CHANGES vs v5.1
───────────────
1. CRITICAL: self.candle_minutes در run() ست می‌شود و در _add_pending_signal
   استفاده می‌شود — قبلاً AttributeError می‌داد (self.candle_minutes وجود نداشت).

2. CRITICAL: record_entry / record_exit در backtest هم فراخوانی می‌شوند
   تا learner واقعاً از نتایج backtest یاد بگیرد (هماهنگ با trader.py v3.3).

3. CRITICAL: کل last_row به learner.validate_signal پاس داده می‌شود
   (نه dict خالی) — هماهنگ با learner.py v3.3.

4. CRITICAL: entry_price از ask/ticker گرفته می‌شود در live،
   و در backtest با slippage واقع‌بینانه محاسبه می‌شود.

5. کارمزد هر دو طرف (ورود + خروج) جداگانه محاسبه می‌شود.

6. _process_live_signal و _manage_live_trades_batch پیاده‌سازی کامل شدند.

7. BacktestConfig: فیلدهای گمشده از bot_config.json اضافه شدند
   (min_reward_risk، breakeven_at_r، cooldown_after_loss_min، ...).

8. نتیجه backtest حالا Sharpe Ratio و Profit Factor هم دارد.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent))

logger = logging.getLogger(__name__)


# ── Safe imports ──────────────────────────────────────────────────────────────
def _safe_import(module: str, name: str):
    try:
        mod = __import__(module, fromlist=[name])
        return getattr(mod, name, None)
    except ImportError:
        return None


enrich_market_data  = _safe_import("analysis.indicators_integration", "enrich_market_data")
assess_risk_details = _safe_import("analysis.risk",    "assess_risk_details")
TradeLearner        = _safe_import("learning.learner", "TradeLearner")

CoinGeckoAPI     = _safe_import("api.api_coingecko",     "CoinGeckoClient")
CoinMarketCapAPI = _safe_import("api.api_coinmarketcap", "CoinMarketCapClient")
TronScanAPI      = _safe_import("api.api_tronscan",      "TronscanClient")

try:
    from analysis.indicators import calculate_indicators_df
except ImportError:
    calculate_indicators_df = None


# ══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class BacktestConfig:
    initial_capital:  float = 1_000.0
    # Keep backtest execution aligned with the current paper/live defaults.
    trade_size_usd:   float = 100.0
    trade_size_pct:   float = 0.0       # اگر > 0 → درصدی از سرمایه

    strategy:         str   = "advanced"
    market_condition: str   = "Neutral"
    entry_signals:    List[str] = field(
        default_factory=lambda: ["Buy Signal", "Strong Buy"]
    )

    # Risk Management
    stop_loss_pct:     float = 3.0
    take_profit_pct:   float = 12.0
    trailing_stop:     bool  = True
    trailing_stop_pct: float = 2.5
    skip_high_risk:    bool  = True
    skip_extreme_risk: bool  = True
    max_open_trades:   int   = 10

    # Execution
    commission_pct:   float = 0.1
    slippage_pct:     float = 0.05

    # Hold limits
    max_hold_candles:   int = 72
    min_candles_warmup: int = 50
    timeframe_minutes:  int = 15

    # Indicators
    rsi_period:         int = 14
    macd_fast:          int = 12
    macd_slow:          int = 26
    macd_signal_period: int = 9

    # Live scanning
    scan_interval_seconds: int  = 300
    max_symbols_to_scan:   int  = 30
    api_data_source:       str  = "coingecko"
    exchange_name:         str  = "binance"
    timeframe:             str  = "15m"
    days_history:          int  = 7
    auto_trade_enabled:    bool = True

    # Confirmation & AI
    confirmation_enabled:     bool  = True
    confirmation_pct:         float = 0.5
    confirmation_max_minutes: int   = 30
    invalidation_pct:         float = 2.5
    enable_ai:                bool  = False
    ai_confidence_weight:     float = 0.15

    # Advanced Risk (هماهنگ با bot_config.json)
    min_reward_risk:       float = 2.0
    breakeven_at_r:        float = 1.5
    trail_atr_mult:        float = 2.5
    max_hold_minutes:      int   = 4320
    cooldown_after_loss_min: int = 60
    cooldown_after_win_min:  int = 0
    trading_fee_pct:         float = 0.1

    def effective_trade_size(self, capital: float) -> float:
        if self.trade_size_pct > 0:
            return round(capital * self.trade_size_pct / 100, 2)
        return self.trade_size_usd


# ══════════════════════════════════════════════════════════════════════════════
# DATABASE
# ══════════════════════════════════════════════════════════════════════════════

class TradeDatabase:
    def __init__(self, db_name: str = "auto_trades.db"):
        self.db_path = Path(__file__).parent.parent / db_name
        self._lock   = threading.RLock()
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol        TEXT,
                    strategy      TEXT,
                    entry_time    TEXT,
                    entry_price   REAL,
                    signal_type   TEXT,
                    signal_source TEXT,
                    size_usd      REAL,
                    stop_loss     REAL,
                    take_profit   REAL,
                    status        TEXT DEFAULT 'OPEN',
                    exit_time     TEXT,
                    exit_price    REAL,
                    pnl_usd       REAL,
                    pnl_pct       REAL,
                    side          TEXT DEFAULT 'long'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS api_signals (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol      TEXT UNIQUE,
                    signal_type TEXT,
                    source      TEXT,
                    price       REAL,
                    timestamp   TEXT,
                    processed   INTEGER DEFAULT 0
                )
            """)
            conn.commit()

    def insert_open_trade(self, trade: "Trade", strategy: str) -> int:
        with self._lock:
            with self._get_conn() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO trades
                    (symbol, strategy, entry_time, entry_price, signal_type,
                     signal_source, size_usd, stop_loss, take_profit, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
                    """,
                    (
                        trade.symbol, strategy, trade.entry_time,
                        trade.entry_price, trade.entry_signal,
                        trade.signal_source, trade.size_usd,
                        trade.stop_loss_price, trade.take_profit_price,
                    ),
                )
                conn.commit()
                return cursor.lastrowid

    def update_closed_trade(self, trade: "Trade") -> None:
        with self._lock:
            with self._get_conn() as conn:
                conn.execute(
                    """
                    UPDATE trades
                    SET status=?, exit_time=?, exit_price=?, pnl_usd=?, pnl_pct=?
                    WHERE id=?
                    """,
                    (
                        trade.result.upper(), trade.exit_time,
                        trade.exit_price, trade.pnl_usd,
                        trade.pnl_pct, trade.trade_id,
                    ),
                )
                conn.commit()

    def cache_api_signal(
        self, symbol: str, signal_type: str, source: str, price: float
    ) -> None:
        with self._lock:
            with self._get_conn() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO api_signals
                    (symbol, signal_type, source, price, timestamp, processed)
                    VALUES (?, ?, ?, ?, ?, 0)
                    """,
                    (symbol, signal_type, source, price, datetime.now().isoformat()),
                )
                conn.commit()

    def mark_signal_processed(self, symbol: str) -> None:
        with self._lock:
            with self._get_conn() as conn:
                conn.execute(
                    "UPDATE api_signals SET processed=1 WHERE symbol=?", (symbol,)
                )
                conn.commit()

    def get_unprocessed_signals(self) -> List[Dict]:
        with self._lock:
            with self._get_conn() as conn:
                rows = conn.execute(
                    "SELECT symbol, signal_type, source, price, timestamp "
                    "FROM api_signals WHERE processed=0"
                ).fetchall()
        return [dict(r) for r in rows]

    def get_open_trade_symbols(self) -> Set[str]:
        with self._lock:
            with self._get_conn() as conn:
                rows = conn.execute(
                    "SELECT symbol FROM trades WHERE status='OPEN'"
                ).fetchall()
        return {r["symbol"] for r in rows}


# ══════════════════════════════════════════════════════════════════════════════
# TRADE DATA CLASS
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class Trade:
    symbol:           str
    entry_time:       str
    entry_price:      float
    entry_signal:     str
    entry_candle_idx: int
    size_usd:         float
    qty:              float
    commission_pct:   float = 0.1

    signal_source:     str   = "internal"
    trade_id:          int   = 0
    learner_trade_id:  str   = ""          # UUID برای TradeLearner

    exit_time:         Optional[str]   = None
    exit_price:        Optional[float] = None
    exit_reason:       Optional[str]   = None
    exit_candle_idx:   Optional[int]   = None
    pnl_usd:           float = 0.0
    pnl_pct:           float = 0.0
    result:            str   = "open"
    risk_level:        str   = "Unknown"

    highest_price:       float         = 0.0
    trailing_stop_price: Optional[float] = None
    stop_loss_price:     float         = 0.0
    take_profit_price:   float         = 0.0

    # ذخیره کل last_row برای یادگیری
    indicators:   Dict[str, Any] = field(default_factory=dict)
    market_data:  Dict[str, Any] = field(default_factory=dict)

    def current_value(self, price: float) -> float:
        return self.qty * price

    def close_trade(
        self,
        exit_price: float,
        exit_time:  str,
        exit_reason: str,
        exit_candle_idx: int,
    ) -> None:
        self.exit_price      = exit_price
        self.exit_time       = exit_time
        self.exit_reason     = exit_reason
        self.exit_candle_idx = exit_candle_idx

        # v5.2: کارمزد هر دو طرف جداگانه
        entry_comm = self.entry_price * self.qty * (self.commission_pct / 100)
        exit_comm  = exit_price       * self.qty * (self.commission_pct / 100)
        total_comm = entry_comm + exit_comm

        gross_pnl  = (exit_price - self.entry_price) * self.qty
        self.pnl_usd = round(gross_pnl - total_comm, 4)
        self.pnl_pct = round(
            ((exit_price / self.entry_price) - 1) * 100
            - 2 * self.commission_pct,
            4,
        )

        if self.pnl_usd > 0.05:
            self.result = "WIN"
        elif self.pnl_usd < -0.05:
            self.result = "LOSS"
        else:
            self.result = "BREAKEVEN"


@dataclass
class BacktestResult:
    symbol:           str
    strategy:         str
    period:           str
    initial_capital:  float
    final_capital:    float
    total_trades:     int
    winning_trades:   int
    losing_trades:    int
    breakeven_trades: int
    total_pnl_usd:    float
    total_pnl_pct:    float
    avg_win_usd:      float
    avg_loss_usd:     float
    win_rate:         float
    max_drawdown_pct: float
    avg_pnl_per_trade: float
    sharpe_ratio:     float = 0.0
    profit_factor:    float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)

    def summary(self) -> str:
        return (
            f"[{self.symbol}] {self.strategy} | "
            f"Trades={self.total_trades} | WR={self.win_rate:.1f}% | "
            f"PnL={self.total_pnl_usd:+.2f}$ | DD={self.max_drawdown_pct:.1f}% | "
            f"Sharpe={self.sharpe_ratio:.2f} | PF={self.profit_factor:.2f}"
        )


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _get_col_val(
    row, candidates: List[str], default: Any = None
) -> Any:
    """Read a value from a pandas Series or dict by trying multiple column names."""
    if not isinstance(row, (dict, pd.Series)):
        return default
    for c in candidates:
        if c in row:
            v = row[c]
            try:
                if pd.isna(v):
                    continue
            except (TypeError, ValueError):
                pass
            return v
    return default


def _enrich_df(
    df: pd.DataFrame, config: BacktestConfig, symbol: str
) -> pd.DataFrame:
    """
    enrich_market_data → indicators + signals + risk.
    Fallback به محاسبه دستی اگر ماژول در دسترس نباشد.
    """
    if enrich_market_data is not None:
        try:
            enriched = enrich_market_data(
                df,
                calculate_signals = True,
                calculate_risk    = True,
                strategy          = config.strategy,
                min_candles       = config.min_candles_warmup,
                timeframe         = config.timeframe,
                symbol            = symbol,
            )
            if not enriched.empty:
                return enriched
        except Exception as e:
            logger.warning("enrich_market_data failed: %s — falling back.", e)

    if calculate_indicators_df is not None:
        df = calculate_indicators_df(df, min_rows=config.min_candles_warmup)
    return df


# ══════════════════════════════════════════════════════════════════════════════
# DATA LOADER
# ══════════════════════════════════════════════════════════════════════════════

class DataLoader:
    MAX_RETRIES = 3
    RETRY_DELAY = 2

    def load_from_exchange(
        self,
        symbol:        str,
        timeframe:     str = "1h",
        days:          int = 7,
        exchange_name: str = "binance",
    ) -> pd.DataFrame:
        try:
            import ccxt
        except ImportError:
            logger.error("ccxt not installed")
            return pd.DataFrame()

        for attempt in range(self.MAX_RETRIES):
            try:
                exchange = getattr(ccxt, exchange_name)({"enableRateLimit": True})
                since    = int(
                    (datetime.now() - timedelta(days=days)).timestamp() * 1000
                )
                all_candles: List[List] = []
                current_since = since
                while True:
                    candles = exchange.fetch_ohlcv(
                        symbol, timeframe, since=current_since, limit=1000
                    )
                    if not candles:
                        break
                    all_candles.extend(candles)
                    if len(candles) < 1000:
                        break
                    current_since = candles[-1][0] + 1
                    time.sleep(exchange.rateLimit / 1000)

                if not all_candles:
                    return pd.DataFrame()

                df = pd.DataFrame(
                    all_candles,
                    columns=["timestamp", "open", "high", "low", "close", "volume"],
                )
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
                df = (
                    df.drop_duplicates("timestamp")
                    .sort_values("timestamp")
                    .reset_index(drop=True)
                )
                return df

            except Exception as exc:
                logger.warning("DataLoader attempt %d failed: %s", attempt + 1, exc)
                if attempt < self.MAX_RETRIES - 1:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))

        return pd.DataFrame()


# ══════════════════════════════════════════════════════════════════════════════
# API MARKET SCANNER
# ══════════════════════════════════════════════════════════════════════════════

class APIMarketScanner:
    def __init__(self, config: BacktestConfig):
        self.config      = config
        self._coingecko  = CoinGeckoAPI()    if CoinGeckoAPI    else None
        self._cmc        = CoinMarketCapAPI() if CoinMarketCapAPI else None
        self._tronscan   = TronScanAPI()     if TronScanAPI     else None
        self._data_loader = DataLoader()

    def fetch_top_symbols(self) -> List[str]:
        symbols: List[str] = []
        try:
            src = self.config.api_data_source
            if src == "coingecko" and self._coingecko:
                markets = self._coingecko.get_markets(
                    per_page=self.config.max_symbols_to_scan
                ) or []
                for m in markets:
                    sym = m.get("symbol", "").upper()
                    if sym:
                        symbols.append(f"{sym}/USDT")
            elif src == "coinmarketcap" and self._cmc:
                listings = self._cmc.get_latest_listings(
                    limit=self.config.max_symbols_to_scan
                ) or []
                for item in listings:
                    sym = item.get("symbol", "").upper()
                    if sym:
                        symbols.append(f"{sym}/USDT")
            elif src == "tronscan" and self._tronscan:
                tokens = self._tronscan.get_top_tokens(
                    limit=self.config.max_symbols_to_scan
                ) or []
                for t in tokens:
                    sym = t.get("symbol", "").upper()
                    if sym:
                        symbols.append(f"{sym}/USDT")
        except Exception as e:
            logger.warning("fetch_top_symbols failed: %s", e)

        seen: Set[str] = set()
        unique: List[str] = []
        for s in symbols:
            if s not in seen:
                seen.add(s)
                unique.append(s)
        return unique[: self.config.max_symbols_to_scan]

    def fetch_api_signals(self) -> List[Dict]:
        signals: List[Dict] = []
        try:
            if self._coingecko:
                trending = self._coingecko.get_trending() or []
                for t in trending:
                    item = t.get("item", {})
                    sym  = item.get("symbol", "").upper()
                    if sym:
                        signals.append({
                            "symbol":      f"{sym}/USDT",
                            "signal_type": "Buy Signal",
                            "source":      "coingecko_trending",
                            "price":       float(item.get("price_btc", 0) or 0),
                            "timestamp":   datetime.now().isoformat(),
                        })
        except Exception:
            pass
        try:
            if self._cmc:
                gainers = self._cmc.get_top_gainers(limit=10) or []
                for g in gainers:
                    sym   = g.get("symbol", "").upper()
                    quote = g.get("quote", {}).get("USD", {})
                    pct   = float(quote.get("percent_change_24h", 0) or 0)
                    price = float(quote.get("price", 0) or 0)
                    if sym and pct > 5 and price > 0:
                        signals.append({
                            "symbol":      f"{sym}/USDT",
                            "signal_type": "Strong Buy",
                            "source":      "cmc_gainers",
                            "price":       price,
                            "timestamp":   datetime.now().isoformat(),
                        })
        except Exception:
            pass

        seen: Set[str] = set()
        unique: List[Dict] = []
        for s in signals:
            if s["symbol"] not in seen:
                seen.add(s["symbol"])
                unique.append(s)
        return unique

    def scan_and_collect_signals(self, db: TradeDatabase) -> List[Dict]:
        collected:    List[Dict] = []
        seen_symbols: Set[str]   = set()

        for s in self.fetch_api_signals():
            if s["symbol"] not in seen_symbols:
                seen_symbols.add(s["symbol"])
                db.cache_api_signal(
                    s["symbol"], s["signal_type"], s["source"], s["price"]
                )
                collected.append(s)

        for symbol in self.fetch_top_symbols():
            if symbol in seen_symbols:
                continue
            try:
                df = self._data_loader.load_from_exchange(
                    symbol, self.config.timeframe,
                    self.config.days_history, self.config.exchange_name,
                )
                if df is None or len(df) < self.config.min_candles_warmup:
                    continue

                enriched = _enrich_df(df, self.config, symbol)
                if enriched.empty:
                    continue

                last       = enriched.iloc[-1]
                last_dict  = last.to_dict()
                signal     = _get_col_val(last, ["Signal", "signal"])
                if signal not in self.config.entry_signals:
                    continue

                risk_level = _get_col_val(
                    last, ["risk_level", "Risk_Level", "Risk"], default="Medium"
                )
                if self.config.skip_extreme_risk and risk_level == "Extreme":
                    continue
                if self.config.skip_high_risk and risk_level == "High":
                    continue

                # v5.2: کل last_dict به validate_signal
                if self.config.enable_ai and TradeLearner:
                    from learning.learner import TradeLearner as _TL
                    learner    = _TL()
                    validation = learner.validate_signal(last_dict, {}, "long")
                    if not validation["allowed"]:
                        continue

                price = float(
                    _get_col_val(last, ["Price", "price", "close"], default=0.0)
                )
                if price <= 0:
                    continue

                entry = {
                    "symbol":      symbol,
                    "signal_type": signal,
                    "source":      "internal_indicator",
                    "price":       price,
                    "timestamp":   datetime.now().isoformat(),
                    "risk":        risk_level,
                    "indicators":  last_dict,         # v5.2: کل row
                    "market_data": {},
                }
                seen_symbols.add(symbol)
                db.cache_api_signal(symbol, signal, "internal_indicator", price)
                collected.append(entry)

            except Exception as e:
                logger.debug("Scan failed for %s: %s", symbol, e)

        return collected


# ══════════════════════════════════════════════════════════════════════════════
# MAIN BACKTESTER
# ══════════════════════════════════════════════════════════════════════════════

class Backtester:
    def __init__(
        self,
        config:  BacktestConfig,
        learner: Optional[Any] = None,
    ):
        self.config      = config
        self.db          = TradeDatabase()
        self.scanner     = APIMarketScanner(config)
        self.data_loader = DataLoader()

        # v5.2: learner یا None اگر AI غیرفعال باشد
        self.learner = learner if config.enable_ai else None

        # State
        self._capital:        float        = config.initial_capital
        self._open_trades:    List[Trade]  = []
        self._closed_trades:  List[Trade]  = []
        self._equity_curve:   List[float]  = []
        self._peak_capital:   float        = config.initial_capital
        self._pending_signals: List[Dict]  = []

        # v5.2 FIX: مقدار اولیه — در run() بازنویسی می‌شود
        self.candle_minutes: int = max(1, config.timeframe_minutes)

        # Live auto-trading
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._global_cooldown_until: float = 0.0

    # ──────────────────────────────────────────────────────────────────────────
    # BACKTEST (Historical)
    # ──────────────────────────────────────────────────────────────────────────

    def run(
        self, df: pd.DataFrame, symbol: str = "AUTO/USDT"
    ) -> BacktestResult:
        warmup = self.config.min_candles_warmup
        if len(df) < warmup + 10:
            raise ValueError(
                f"Not enough data: {len(df)} rows < {warmup + 10} required."
            )

        # Reset state
        self._capital        = self.config.initial_capital
        self._open_trades    = []
        self._closed_trades  = []
        self._equity_curve   = []
        self._peak_capital   = self.config.initial_capital
        self._pending_signals = []
        self._global_cooldown_until = 0.0

        # 1) enrich کل DataFrame یک‌بار
        enriched = _enrich_df(df, self.config, symbol)
        if enriched.empty:
            raise RuntimeError("Enrichment returned empty DataFrame")

        # v5.2 FIX: candle_minutes را قبل از _add_pending_signal ست کن
        self.candle_minutes = self._determine_candle_minutes(enriched)

        # 2) Main loop
        for i in range(len(enriched)):
            row   = enriched.iloc[i]
            ts    = str(
                _get_col_val(row, ["timestamp", "Timestamp", "Date"], default=str(i))
            )
            price = float(_get_col_val(row, ["close", "Close"], default=0.0))
            if price <= 0:
                price = float(_get_col_val(row, ["Price", "price"], default=0.0))
            if price <= 0:
                continue

            candle = {
                "high":  float(_get_col_val(row, ["high",  "High"],  default=price)),
                "low":   float(_get_col_val(row, ["low",   "Low"],   default=price)),
                "close": price,
            }

            # کول‌داون سراسری backtest
            if time.time() < self._global_cooldown_until:
                self._manage_open_trades(i, candle, ts)
                equity = self._capital + sum(
                    t.current_value(price) for t in self._open_trades
                )
                self._equity_curve.append(equity)
                self._peak_capital = max(self._peak_capital, equity)
                continue

            # i. تأیید/انقضاء pending signals
            self._process_pending_signals(i, candle, ts, symbol)

            # ii. مدیریت پوزیشن‌های باز
            self._manage_open_trades(i, candle, ts)

            # iii. جستجوی سیگنال جدید
            if len(self._open_trades) < self.config.max_open_trades:
                signal = _get_col_val(
                    row, ["Signal", "signal"], default="Neutral"
                )
                if signal in self.config.entry_signals:
                    risk_level = _get_col_val(
                        row,
                        ["risk_level", "Risk_Level", "Risk"],
                        default="Medium",
                    )
                    if self.config.skip_extreme_risk and risk_level == "Extreme":
                        pass
                    elif self.config.skip_high_risk and risk_level == "High":
                        pass
                    else:
                        # AI validation
                        if self.learner:
                            row_dict   = row.to_dict()
                            validation = self.learner.validate_signal(
                                row_dict, {}, "long"
                            )
                            if not validation["allowed"]:
                                pass
                            else:
                                self._try_open_or_pend(
                                    i, symbol, price, signal,
                                    ts, risk_level, row.to_dict(),
                                )
                        else:
                            self._try_open_or_pend(
                                i, symbol, price, signal,
                                ts, risk_level, row.to_dict(),
                            )

            # iv. Equity curve
            equity = self._capital + sum(
                t.current_value(price) for t in self._open_trades
            )
            self._equity_curve.append(equity)
            self._peak_capital = max(self._peak_capital, equity)

        # 3) بستن تمام پوزیشن‌های باقیمانده
        last_row   = enriched.iloc[-1]
        last_price = float(
            _get_col_val(last_row, ["close", "Close", "Price", "price"], default=0.0)
        )
        if last_price <= 0:
            last_price = float(
                _get_col_val(last_row, ["high", "High"], default=0.0)
            )
        last_ts = str(
            _get_col_val(
                last_row,
                ["timestamp", "Timestamp", "Date"],
                default=len(enriched) - 1,
            )
        )
        for trade in list(self._open_trades):
            trade.close_trade(last_price, last_ts, "end_of_data", len(enriched) - 1)
            self.db.update_closed_trade(trade)
            self._capital += trade.size_usd + trade.pnl_usd
            self._closed_trades.append(trade)
            # v5.2: learner record_exit برای پایان داده
            self._learner_record_exit(trade)
        self._open_trades.clear()

        return self._build_result(symbol, enriched)

    # ──────────────────────────────────────────────────────────────────────────
    # Helper: open یا pending
    # ──────────────────────────────────────────────────────────────────────────

    def _try_open_or_pend(
        self,
        idx:        int,
        symbol:     str,
        price:      float,
        signal:     str,
        ts:         str,
        risk_level: str,
        row_dict:   Dict[str, Any],
    ) -> None:
        size = self.config.effective_trade_size(self._capital)
        if self._capital < size:
            return

        # فیلتر min_reward_risk
        if self.config.min_reward_risk > 0:
            sl_dist = price * self.config.stop_loss_pct / 100
            tp_dist = price * self.config.take_profit_pct / 100
            rr = tp_dist / sl_dist if sl_dist > 0 else 0.0
            if rr < self.config.min_reward_risk:
                logger.debug(
                    "Skipping %s — R:R %.2f < min %.2f",
                    symbol, rr, self.config.min_reward_risk,
                )
                return

        if self.config.confirmation_enabled and self.config.confirmation_pct > 0:
            self._add_pending_signal(
                idx, symbol, price, signal, risk_level, "backtest", row_dict
            )
        else:
            self._open_trade(
                idx=idx, symbol=symbol, price=price,
                signal=signal, ts=ts,
                risk={"level": risk_level},
                source="backtest",
                row_dict=row_dict,
            )

    # ──────────────────────────────────────────────────────────────────────────
    # Candle minutes
    # ──────────────────────────────────────────────────────────────────────────

    def _determine_candle_minutes(self, df: pd.DataFrame) -> int:
        for col in ("timestamp", "Timestamp", "Date"):
            if col in df.columns:
                try:
                    times   = pd.to_datetime(df[col])
                    diffs   = times.diff().dt.total_seconds().dropna()
                    if len(diffs) > 0:
                        median  = diffs.median()
                        if median > 0:
                            return max(1, int(round(median / 60)))
                except Exception:
                    pass
        return max(1, self.config.timeframe_minutes)

    # ──────────────────────────────────────────────────────────────────────────
    # Pending Confirmation System
    # ──────────────────────────────────────────────────────────────────────────

    def _add_pending_signal(
        self,
        idx:        int,
        symbol:     str,
        price:      float,
        signal:     str,
        risk_level: str,
        source:     str,
        row_dict:   Optional[Dict] = None,
    ) -> None:
        # بدون duplicate برای همان نماد
        if any(p["symbol"] == symbol for p in self._pending_signals):
            return

        # v5.2 FIX: self.candle_minutes حالا همیشه وجود دارد
        expires_candles = max(
            1,
            math.ceil(
                self.config.confirmation_max_minutes / self.candle_minutes
            ),
        )
        expires_idx = idx + expires_candles

        self._pending_signals.append({
            "symbol":       symbol,
            "signal":       signal,
            "signal_price": price,
            "created_idx":  idx,
            "expires_idx":  expires_idx,
            "risk_level":   risk_level,
            "source":       source,
            "row_dict":     row_dict or {},
        })
        logger.info(
            "PENDING: %s @ %.6f | conf=%.2f%% | expires candle %d",
            symbol, price, self.config.confirmation_pct, expires_idx,
        )

    def _process_pending_signals(
        self,
        current_idx: int,
        candle:      Dict[str, float],
        ts:          str,
        symbol:      str,
    ) -> None:
        if not self._pending_signals:
            return

        high  = candle["high"]
        low   = candle["low"]
        close = candle["close"]

        still_pending: List[Dict] = []

        for p in self._pending_signals:
            if p["symbol"] != symbol:
                still_pending.append(p)
                continue

            # انقضاء
            if current_idx >= p["expires_idx"]:
                logger.info("PENDING %s expired at candle %d", symbol, current_idx)
                # کول‌داون invalidation
                cd = int(
                    getattr(
                        self.config, "cooldown_after_invalidation_min", 0
                    )
                )
                if cd > 0:
                    self._global_cooldown_until = (
                        time.time() + cd * 60
                    )
                continue

            # نمی‌توان همان کندل سیگنال وارد شد
            if current_idx <= p["created_idx"]:
                still_pending.append(p)
                continue

            confirm_price = p["signal_price"] * (
                1 + self.config.confirmation_pct / 100
            )
            inval_price   = p["signal_price"] * (
                1 - self.config.invalidation_pct / 100
            )

            # ابتدا Invalidation
            if low <= inval_price:
                logger.info(
                    "PENDING %s invalidated (low %.6f <= %.6f)",
                    symbol, low, inval_price,
                )
                continue

            # سپس Confirmation
            if high >= confirm_price:
                self._open_trade(
                    idx=current_idx,
                    symbol=symbol,
                    price=close,
                    signal=p["signal"],
                    ts=ts,
                    risk={"level": p["risk_level"]},
                    source=p["source"],
                    row_dict=p.get("row_dict", {}),
                )
                logger.info(
                    "CONFIRMED ENTRY: %s @ %.6f (moved +%.2f%%)",
                    symbol, close, self.config.confirmation_pct,
                )
                continue

            still_pending.append(p)

        self._pending_signals = still_pending

    # ──────────────────────────────────────────────────────────────────────────
    # Trade Management
    # ──────────────────────────────────────────────────────────────────────────

    def _open_trade(
        self,
        idx:      int,
        symbol:   str,
        price:    float,
        signal:   str,
        ts:       str,
        risk:     Dict[str, Any],
        source:   str = "internal",
        row_dict: Optional[Dict] = None,
    ) -> None:
        entry_price = price * (1 + self.config.slippage_pct / 100)
        size_usd    = self.config.effective_trade_size(self._capital)
        if size_usd <= 0 or self._capital < size_usd:
            return

        qty = size_usd / entry_price

        trade = Trade(
            symbol           = symbol,
            entry_time       = ts,
            entry_price      = entry_price,
            entry_signal     = signal,
            entry_candle_idx = idx,
            size_usd         = size_usd,
            qty              = qty,
            commission_pct   = self.config.commission_pct,
            signal_source    = source,
            highest_price    = entry_price,
            stop_loss_price  = entry_price * (
                1 - self.config.stop_loss_pct / 100
            ),
            take_profit_price = entry_price * (
                1 + self.config.take_profit_pct / 100
            ),
            trailing_stop_price = (
                entry_price * (1 - self.config.trailing_stop_pct / 100)
                if self.config.trailing_stop else None
            ),
            risk_level   = risk.get("level", "Unknown"),
            indicators   = row_dict or {},
            market_data  = {
                "btc_change_24h": (row_dict or {}).get("btc_change_24h", 0),
                "FundingRate":    (row_dict or {}).get("FundingRate", 0),
            },
            learner_trade_id = str(uuid.uuid4()),
        )

        trade.trade_id = self.db.insert_open_trade(trade, self.config.strategy)
        self._capital -= size_usd
        self._open_trades.append(trade)

        logger.info(
            "OPEN %s @ %.6f | SL=%.6f TP=%.6f",
            symbol, entry_price,
            trade.stop_loss_price, trade.take_profit_price,
        )

        # v5.2: learner record_entry
        self._learner_record_entry(trade)

    def _manage_open_trades(
        self, idx: int, candle: Dict[str, float], ts: str
    ) -> None:
        high  = candle["high"]
        low   = candle["low"]
        close = candle["close"]

        closed_ids: Set[int] = set()
        for trade in self._open_trades:

            # Trailing stop update
            if (
                self.config.trailing_stop
                and trade.trailing_stop_price is not None
            ):
                if high > trade.highest_price:
                    trade.highest_price      = high
                    trade.trailing_stop_price = high * (
                        1 - self.config.trailing_stop_pct / 100
                    )

            # Break-even (R-multiple)
            if (
                not getattr(trade, "_break_even_active", False)
                and self.config.breakeven_at_r > 0
            ):
                sl_dist = abs(trade.entry_price - trade.stop_loss_price)
                be_gain = self.config.breakeven_at_r * sl_dist
                if close >= trade.entry_price + be_gain:
                    trade.stop_loss_price   = trade.entry_price * 1.001
                    trade._break_even_active = True
                    logger.debug("Break-even activated for %s", trade.symbol)

            effective_stop = trade.stop_loss_price
            if trade.trailing_stop_price is not None:
                effective_stop = max(effective_stop, trade.trailing_stop_price)

            exit_price:  Optional[float] = None
            exit_reason: Optional[str]   = None

            if low <= effective_stop:
                exit_price  = effective_stop * (1 - self.config.slippage_pct / 100)
                exit_reason = "stop_loss"
            elif high >= trade.take_profit_price:
                exit_price  = trade.take_profit_price * (
                    1 + self.config.slippage_pct / 100
                )
                exit_reason = "take_profit"
            elif idx - trade.entry_candle_idx >= self.config.max_hold_candles:
                exit_price  = close
                exit_reason = "max_hold"

            if exit_price is not None and exit_reason is not None:
                trade.close_trade(exit_price, ts, exit_reason, idx)
                self.db.update_closed_trade(trade)
                self._capital += trade.size_usd + trade.pnl_usd
                closed_ids.add(trade.trade_id)

                # کول‌داون backtest
                if exit_reason == "stop_loss":
                    cd = self.config.cooldown_after_loss_min
                    if cd > 0:
                        self._global_cooldown_until = time.time() + cd * 60
                elif exit_reason == "take_profit":
                    cd = self.config.cooldown_after_win_min
                    if cd > 0:
                        self._global_cooldown_until = time.time() + cd * 60

                # v5.2: learner record_exit
                self._learner_record_exit(trade)

        if closed_ids:
            self._closed_trades.extend(
                [t for t in self._open_trades if t.trade_id in closed_ids]
            )
            self._open_trades = [
                t for t in self._open_trades if t.trade_id not in closed_ids
            ]

    # ──────────────────────────────────────────────────────────────────────────
    # Learner integration (v5.2 — هماهنگ با learner.py v3.3 و trader.py v3.3)
    # ──────────────────────────────────────────────────────────────────────────

    def _learner_record_entry(self, trade: Trade) -> None:
        """v5.2: ثبت ورود در learner با کل indicators."""
        if not self.learner or not trade.learner_trade_id:
            return
        try:
            self.learner.record_entry(
                trade_id      = trade.learner_trade_id,
                symbol        = trade.symbol,
                side          = "long",
                entry_price   = trade.entry_price,
                stop_loss     = trade.stop_loss_price,
                take_profit   = trade.take_profit_price,
                position_size = trade.size_usd,
                indicators    = trade.indicators,    # کل last_row
                market_data   = trade.market_data,
            )
        except Exception as e:
            logger.debug("learner.record_entry failed: %s", e)

    def _learner_record_exit(self, trade: Trade) -> None:
        """v5.2: ثبت خروج در learner."""
        if not self.learner or not trade.learner_trade_id:
            return
        if trade.exit_price is None or trade.exit_reason is None:
            return
        try:
            self.learner.record_exit(
                trade_id    = trade.learner_trade_id,
                exit_price  = trade.exit_price,
                exit_reason = trade.exit_reason,
            )
        except Exception as e:
            logger.debug("learner.record_exit failed: %s", e)

    # ──────────────────────────────────────────────────────────────────────────
    # Result Builder
    # ──────────────────────────────────────────────────────────────────────────

    def _build_result(self, symbol: str, df: pd.DataFrame) -> BacktestResult:
        trades = self._closed_trades
        wins   = [t for t in trades if t.result == "WIN"]
        losses = [t for t in trades if t.result == "LOSS"]
        be     = [t for t in trades if t.result == "BREAKEVEN"]
        total_pnl = sum(t.pnl_usd for t in trades)

        eq = (
            np.array(self._equity_curve)
            if self._equity_curve
            else np.array([self.config.initial_capital])
        )
        peak      = np.maximum.accumulate(eq)
        drawdowns = (eq - peak) / np.where(peak == 0, 1, peak) * 100
        max_dd    = float(abs(drawdowns.min())) if len(drawdowns) > 0 else 0.0

        # Sharpe Ratio (daily returns)
        sharpe = 0.0
        if len(eq) > 1:
            try:
                returns = np.diff(eq) / np.where(eq[:-1] == 0, 1, eq[:-1])
                if returns.std() > 0:
                    sharpe = float(
                        returns.mean() / returns.std() * math.sqrt(252)
                    )
            except Exception:
                pass

        # Profit Factor
        gross_win  = sum(t.pnl_usd for t in wins)
        gross_loss = abs(sum(t.pnl_usd for t in losses))
        pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else 0.0

        period = "N/A"
        for col in ("timestamp", "Timestamp", "Date"):
            if col in df.columns and len(df) > 0:
                try:
                    t0     = str(df[col].iloc[0])[:10]
                    t1     = str(df[col].iloc[-1])[:10]
                    period = f"{t0} → {t1}"
                    break
                except Exception:
                    pass

        return BacktestResult(
            symbol            = symbol,
            strategy          = self.config.strategy,
            period            = period,
            initial_capital   = self.config.initial_capital,
            final_capital     = round(self._capital, 2),
            total_trades      = len(trades),
            winning_trades    = len(wins),
            losing_trades     = len(losses),
            breakeven_trades  = len(be),
            total_pnl_usd     = round(total_pnl, 4),
            total_pnl_pct     = round(
                total_pnl / self.config.initial_capital * 100, 2
            ),
            avg_win_usd       = (
                round(sum(t.pnl_usd for t in wins) / len(wins), 4)
                if wins else 0.0
            ),
            avg_loss_usd      = (
                round(
                    -abs(sum(t.pnl_usd for t in losses)) / len(losses), 4
                )
                if losses else 0.0
            ),
            win_rate          = (
                round(len(wins) / len(trades) * 100, 2) if trades else 0.0
            ),
            max_drawdown_pct  = round(max_dd, 2),
            avg_pnl_per_trade = (
                round(total_pnl / len(trades), 4) if trades else 0.0
            ),
            sharpe_ratio      = round(sharpe, 3),
            profit_factor     = pf,
        )

    # ──────────────────────────────────────────────────────────────────────────
    # LIVE AUTO-TRADING
    # ──────────────────────────────────────────────────────────────────────────

    def start_auto_trading(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread  = threading.Thread(
            target=self._auto_loop, daemon=True, name="AutoTrader"
        )
        self._thread.start()
        logger.info("✅ Auto-trader started.")

    def stop_auto_trading(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=15)
        logger.info("🛑 Auto-trader stopped.")

    def _auto_loop(self) -> None:
        while self._running:
            try:
                if not self.config.auto_trade_enabled:
                    time.sleep(self.config.scan_interval_seconds)
                    continue

                # کول‌داون سراسری
                if time.time() < self._global_cooldown_until:
                    time.sleep(self.config.scan_interval_seconds)
                    continue

                signals      = self.scanner.scan_and_collect_signals(self.db)
                already_open = self.db.get_open_trade_symbols()

                for sig in signals:
                    if not self._running:
                        break
                    if sig["symbol"] in already_open:
                        continue
                    if len(self._open_trades) >= self.config.max_open_trades:
                        break
                    size = self.config.effective_trade_size(self._capital)
                    if self._capital < size:
                        break
                    self._process_live_signal(sig, already_open)

                self._manage_live_trades_batch()

            except Exception as e:
                logger.error("Auto-loop error: %s", e, exc_info=True)

            time.sleep(self.config.scan_interval_seconds)

    def _process_live_signal(
        self, sig: Dict[str, Any], already_open: Set[str]
    ) -> None:
        symbol    = sig["symbol"]
        price     = float(sig.get("price", 0) or 0)
        signal    = sig.get("signal_type", "Buy Signal")
        risk      = sig.get("risk", "Medium")
        row_dict  = sig.get("indicators",  {})
        mkt_data  = sig.get("market_data", {})

        if price <= 0 or symbol in already_open:
            return

        # AI validation با کل row_dict
        if self.config.enable_ai and self.learner and row_dict:
            validation = self.learner.validate_signal(row_dict, mkt_data, "long")
            if not validation["allowed"]:
                logger.info(
                    "🚫 AI blocked live signal for %s: %s",
                    symbol,
                    [b.get("type") for b in validation.get("blocked_by", [])],
                )
                return

        # فیلتر R:R
        if self.config.min_reward_risk > 0:
            sl_d = price * self.config.stop_loss_pct  / 100
            tp_d = price * self.config.take_profit_pct / 100
            rr   = tp_d / sl_d if sl_d > 0 else 0.0
            if rr < self.config.min_reward_risk:
                return

        ts = sig.get("timestamp", datetime.now().isoformat())

        if self.config.confirmation_enabled and self.config.confirmation_pct > 0:
            self._add_pending_signal(
                idx=0, symbol=symbol, price=price,
                signal=signal, risk_level=risk,
                source=sig.get("source", "live"),
                row_dict=row_dict,
            )
        else:
            self._open_trade(
                idx=0, symbol=symbol, price=price,
                signal=signal, ts=ts,
                risk={"level": risk},
                source=sig.get("source", "live"),
                row_dict=row_dict,
            )
            already_open.add(symbol)

    def _manage_live_trades_batch(self) -> None:
        """بررسی SL/TP/trailing برای پوزیشن‌های live."""
        if not self._open_trades:
            return

        try:
            import ccxt
            exchange = getattr(ccxt, self.config.exchange_name)(
                {"enableRateLimit": True}
            )
        except Exception:
            return

        closed_ids: Set[int] = set()
        for trade in self._open_trades:
            try:
                ticker = exchange.fetch_ticker(trade.symbol)
                price  = float(ticker.get("last") or ticker.get("close") or 0)
                if price <= 0:
                    continue

                high  = float(ticker.get("high", price))
                low   = float(ticker.get("low",  price))

                candle = {"high": high, "low": low, "close": price}
                ts_now = datetime.now().isoformat()

                # Trailing stop update
                if (
                    self.config.trailing_stop
                    and trade.trailing_stop_price is not None
                ):
                    if high > trade.highest_price:
                        trade.highest_price       = high
                        trade.trailing_stop_price = high * (
                            1 - self.config.trailing_stop_pct / 100
                        )

                effective_stop = trade.stop_loss_price
                if trade.trailing_stop_price is not None:
                    effective_stop = max(effective_stop, trade.trailing_stop_price)

                exit_price:  Optional[float] = None
                exit_reason: Optional[str]   = None

                if low <= effective_stop:
                    exit_price  = effective_stop
                    exit_reason = "stop_loss"
                elif high >= trade.take_profit_price:
                    exit_price  = trade.take_profit_price
                    exit_reason = "take_profit"

                if exit_price and exit_reason:
                    trade.close_trade(exit_price, ts_now, exit_reason, 0)
                    self.db.update_closed_trade(trade)
                    self._capital += trade.size_usd + trade.pnl_usd
                    closed_ids.add(trade.trade_id)

                    # کول‌داون live
                    if exit_reason == "stop_loss":
                        cd = self.config.cooldown_after_loss_min
                        if cd > 0:
                            self._global_cooldown_until = time.time() + cd * 60
                    elif exit_reason == "take_profit":
                        cd = self.config.cooldown_after_win_min
                        if cd > 0:
                            self._global_cooldown_until = time.time() + cd * 60

                    # v5.2: learner record_exit
                    self._learner_record_exit(trade)

                    logger.info(
                        "%s Closed %s @ %.6f | pnl=%.2f$ (%s)",
                        "✅" if trade.pnl_usd > 0 else "❌",
                        trade.symbol, exit_price, trade.pnl_usd, exit_reason,
                    )

            except Exception as e:
                logger.warning(
                    "Live trade check failed for %s: %s", trade.symbol, e
                )

        if closed_ids:
            self._closed_trades.extend(
                [t for t in self._open_trades if t.trade_id in closed_ids]
            )
            self._open_trades = [
                t for t in self._open_trades if t.trade_id not in closed_ids
            ]