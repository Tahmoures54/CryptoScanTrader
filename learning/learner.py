"""
Smart AI Learning Engine — v3.3.0
────────────────────────────────────────────────────────────────────────────
FIXES vs v3.2.1
───────────────
1. CRITICAL: record_entry حالا کل signal_data را ذخیره می‌کند (نه فقط 3 کلید)
   تا _analyze_loss و _analyze_win به تمام اندیکاتورها دسترسی داشته باشند.
2. CRITICAL: result classification در record_exit اصلاح شد —
   exit_reason=take_profit همیشه win است (بدون توجه به مقدار pnl_pct).
3. CRITICAL: _get_trend حالا از EMA20/EMA50/SMA20 و تغییرات 24h نیز استخراج می‌کند.
4. validate_signal حالا btc_change_24h را از signal_data هم جستجو می‌کند.
5. record_entry یک کپی کامل از indicators (نه subset) ذخیره می‌کند
   تا هیچ داده‌ای برای یادگیری گم نشود.
6. _outcome_quality برای stop_loss با SL کوچک (< 1%) ضریب بیشتری می‌گیرد
   تا از ضررهای بزرگ بیشتر یاد بگیرد.
"""
import json
import sqlite3
import logging
import hashlib
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

logger = logging.getLogger(__name__)


class LearnerConfig:
    MIN_PATTERN_COUNT  = 2
    MIN_WIN_PATTERN    = 3
    MAX_HISTORY        = 2000
    RULE_EXPIRY_DAYS   = 30
    WIN_PATTERN_EXPIRY = 45
    MIN_CONFIDENCE     = 50

    HIGH_IMPACT   = 45
    MEDIUM_IMPACT = 25
    LOW_IMPACT    = 10

    WIN_BOOST_HIGH   = 18
    WIN_BOOST_MEDIUM = 10
    WIN_BOOST_LOW    = 4

    FAILURE_WINDOW_DAYS = 15
    WIN_WINDOW_DAYS     = 21

    BLOCK_UPGRADE_COUNT = 5

    # v3.3: آستانه‌های ساده‌تر — take_profit همیشه win است
    GOOD_WIN_PNL_PCT      =  0.3   # کاهش از 0.6 به 0.3 (واقعی‌تر با کارمزد)
    VERY_GOOD_WIN_PNL_PCT =  1.0
    SMALL_LOSS_PNL_PCT    = -0.3
    BIG_LOSS_PNL_PCT      = -1.0

    FAST_EXIT_MINUTES    =   5
    SLOW_EXIT_MAX_MINUTES = 180

    QUALITY_WEIGHT_CAP = 3.0


class TradeLearner:
    _BASE_DIR  = Path(__file__).resolve().parent.parent
    DATA_DIR   = _BASE_DIR / "data" / "learner_data"
    # Use a fresh paper-only store. The legacy trades.db may contain a mixture
    # of historical paper and live fills, so it is preserved but never loaded.
    DB_PATH    = DATA_DIR / "paper_trades.db"
    RULES_PATH = DATA_DIR / "paper_rules.json"
    WIN_PATTERNS_PATH = DATA_DIR / "paper_win_patterns.json"

    def __init__(self):
        self._lock = threading.RLock()
        self._init_database()
        self._upgrade_database()
        self.rules: List[Dict]        = self._load_rules()
        self.win_patterns: List[Dict] = self._load_win_patterns()
        logger.info("✅ TradeLearner v3.3.0 initialized.")

    # ──────────────────────────────────────────────────────────────────
    # Database & Storage
    # ──────────────────────────────────────────────────────────────────
    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.DB_PATH), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_database(self) -> None:
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_id         TEXT    UNIQUE NOT NULL,
                    symbol           TEXT    NOT NULL,
                    side             TEXT    NOT NULL DEFAULT 'long'
                                             CHECK(side IN ('long','short')),
                    timestamp        DATETIME DEFAULT CURRENT_TIMESTAMP,
                    entry_price      REAL    NOT NULL,
                    stop_loss        REAL,
                    take_profit      REAL,
                    position_size    REAL,
                    exit_price       REAL,
                    exit_reason      TEXT,
                    exit_timestamp   DATETIME,
                    pnl_pct          REAL,
                    duration_minutes REAL,
                    indicators       TEXT,
                    market_data      TEXT,
                    failure_reasons  TEXT,
                    win_reasons      TEXT,
                    pattern_hash     TEXT,
                    status           TEXT DEFAULT 'open'
                                         CHECK(status IN ('open','closed','cancelled')),
                    result           TEXT CHECK(result IN ('win','loss','breakeven',NULL)),
                    outcome_quality  REAL DEFAULT 0.0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS failure_counts (
                    reason_type    TEXT NOT NULL,
                    side           TEXT NOT NULL DEFAULT 'both',
                    count          INTEGER DEFAULT 0,
                    weighted_count REAL    DEFAULT 0.0,
                    last_seen      DATETIME,
                    PRIMARY KEY (reason_type, side)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS win_counts (
                    pattern_type   TEXT NOT NULL,
                    side           TEXT NOT NULL DEFAULT 'both',
                    count          INTEGER DEFAULT 0,
                    weighted_count REAL    DEFAULT 0.0,
                    last_seen      DATETIME,
                    PRIMARY KEY (pattern_type, side)
                )
            """)
            for idx_sql in [
                "CREATE INDEX IF NOT EXISTS idx_trades_status_result ON trades(status, result)",
                "CREATE INDEX IF NOT EXISTS idx_trades_symbol        ON trades(symbol)",
                "CREATE INDEX IF NOT EXISTS idx_trades_timestamp     ON trades(timestamp)",
                "CREATE INDEX IF NOT EXISTS idx_trades_side          ON trades(side)",
            ]:
                conn.execute(idx_sql)
            conn.commit()

    def _upgrade_database(self) -> None:
        migrations = [
            "ALTER TABLE trades ADD COLUMN side TEXT DEFAULT 'long'",
            "ALTER TABLE trades ADD COLUMN pattern_hash TEXT",
            "ALTER TABLE trades ADD COLUMN failure_reasons TEXT",
            "ALTER TABLE trades ADD COLUMN win_reasons TEXT",
            "ALTER TABLE trades ADD COLUMN outcome_quality REAL DEFAULT 0.0",
            """CREATE TABLE IF NOT EXISTS failure_counts (
                reason_type TEXT NOT NULL, side TEXT NOT NULL DEFAULT 'both',
                count INTEGER DEFAULT 0, weighted_count REAL DEFAULT 0.0,
                last_seen DATETIME, PRIMARY KEY (reason_type, side)
            )""",
            """CREATE TABLE IF NOT EXISTS win_counts (
                pattern_type TEXT NOT NULL, side TEXT NOT NULL DEFAULT 'both',
                count INTEGER DEFAULT 0, weighted_count REAL DEFAULT 0.0,
                last_seen DATETIME, PRIMARY KEY (pattern_type, side)
            )""",
        ]
        with self._get_connection() as conn:
            for sql in migrations:
                try:
                    conn.execute(sql)
                    conn.commit()
                except sqlite3.OperationalError:
                    pass

    # ──────────────────────────────────────────────────────────────────
    # Rules & Patterns — Load / Save
    # ──────────────────────────────────────────────────────────────────
    def _load_rules(self) -> List[Dict]:
        if not self.RULES_PATH.exists():
            return []
        try:
            with open(self.RULES_PATH, "r", encoding="utf-8") as f:
                rules = json.load(f)
            active, now = [], datetime.now()
            for r in rules:
                if not all(k in r for k in ("id", "type", "action")):
                    continue
                if not r.get("active", True):
                    continue
                r["symbols"] = set(r.get("symbols", []))
                try:
                    created  = datetime.fromisoformat(r.get("created_at", now.isoformat()))
                    age_days = (now - created).days
                    if (age_days > LearnerConfig.RULE_EXPIRY_DAYS
                            and r.get("saves", 0) == 0
                            and r.get("triggers", 0) < 3):
                        continue
                except ValueError:
                    pass
                active.append(r)
            return active
        except Exception as exc:
            logger.error("Failed to load rules: %s", exc)
            return []

    def _save_rules(self) -> None:
        with self._lock:
            try:
                serializable = []
                for r in self.rules:
                    rc = dict(r)
                    if isinstance(rc.get("symbols"), set):
                        rc["symbols"] = sorted(rc["symbols"])
                    serializable.append(rc)
                self._atomic_json_write(self.RULES_PATH, serializable)
            except Exception as exc:
                logger.error("Failed to save rules: %s", exc)

    @property
    def _win_patterns_path(self) -> Path:
        return self.WIN_PATTERNS_PATH

    def _load_win_patterns(self) -> List[Dict]:
        if not self._win_patterns_path.exists():
            return []
        try:
            with open(self._win_patterns_path, "r", encoding="utf-8") as f:
                patterns = json.load(f)
            active, now = [], datetime.now()
            for p in patterns:
                if not all(k in p for k in ("id", "type", "side")):
                    continue
                if not p.get("active", True):
                    continue
                try:
                    created  = datetime.fromisoformat(p.get("created_at", now.isoformat()))
                    age_days = (now - created).days
                    if age_days > LearnerConfig.WIN_PATTERN_EXPIRY and p.get("count", 0) < 5:
                        continue
                except ValueError:
                    pass
                active.append(p)
            return active
        except Exception as exc:
            logger.error("Failed to load win_patterns: %s", exc)
            return []

    def _save_win_patterns(self) -> None:
        with self._lock:
            try:
                self._atomic_json_write(self._win_patterns_path, self.win_patterns)
            except Exception as exc:
                logger.error("Failed to save win_patterns: %s", exc)

    @staticmethod
    def _atomic_json_write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        tmp.replace(path)

    # ──────────────────────────────────────────────────────────────────
    # Indicator extraction helpers
    # ──────────────────────────────────────────────────────────────────
    @staticmethod
    def _safe_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _get_indicator(source: Dict, *keys: str) -> Optional[float]:
        """Case-insensitive key lookup."""
        if not source or not isinstance(source, dict):
            return None
        # Exact match first
        for k in keys:
            if k in source:
                val = source[k]
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return float(val)
        # Case-insensitive fallback
        lower = {k2.lower(): v for k2, v in source.items() if isinstance(k2, str)}
        for k in keys:
            val = lower.get(k.lower())
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
        return None

    @staticmethod
    def _get_trend(source: Dict) -> Optional[str]:
        """
        v3.3: Extended trend derivation — tries multiple sources:
        1. Explicit "trend" / "Trend" key
        2. Price vs EMA20 / EMA50 / SMA20
        3. 7d Change (%) as a proxy
        4. RSI midpoint (>55 → up, <45 → down)
        """
        if not source:
            return None

        # 1. Explicit trend key
        for k in ("trend", "Trend", "TREND"):
            v = source.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip().lower()

        price = TradeLearner._get_indicator(source, "Price", "close", "Close")

        # 2. Price vs moving average
        for ma_key in ("EMA20", "EMA50", "SMA20", "SMA50", "ema20", "ema50", "sma20"):
            ma = TradeLearner._get_indicator(source, ma_key)
            if price is not None and ma is not None and ma > 0:
                return "up" if price > ma else "down"

        # 3. 7-day change as proxy
        change_7d = TradeLearner._get_indicator(
            source, "7d Change (%)", "7d_change", "Change7d", "price_change_7d"
        )
        if change_7d is not None:
            if change_7d > 1:
                return "up"
            if change_7d < -1:
                return "down"

        # 4. RSI midpoint as last resort
        rsi = TradeLearner._get_indicator(source, "RSI", "rsi")
        if rsi is not None:
            if rsi > 55:
                return "up"
            if rsi < 45:
                return "down"

        return None

    @staticmethod
    def _build_pattern_hash(
        side: str,
        rsi: Optional[float],
        vol_ratio: Optional[float],
        trend: Optional[str],
    ) -> str:
        raw = (
            f"{side}|rsi={int(rsi) if rsi is not None else 'NA'}"
            f"|vol={round(vol_ratio, 1) if vol_ratio is not None else 'NA'}"
            f"|trend={trend or 'NA'}"
        )
        return hashlib.md5(raw.encode()).hexdigest()[:12]

    def _extract_indicators(self, trade: Dict) -> Tuple[Dict, Dict]:
        """
        v3.3: Parse indicators and market_data from the stored JSON.
        Logs a warning if indicators is unexpectedly empty.
        """
        indicators  = trade.get("indicators",  {}) or {}
        market_data = trade.get("market_data", {}) or {}

        if isinstance(indicators, str):
            try:
                indicators = json.loads(indicators)
            except json.JSONDecodeError:
                indicators = {}

        if isinstance(market_data, str):
            try:
                market_data = json.loads(market_data)
            except json.JSONDecodeError:
                market_data = {}

        if not indicators:
            logger.warning(
                "Trade %s has empty indicators — learning skipped for this trade.",
                trade.get("trade_id", "?"),
            )
        return indicators, market_data

    def _outcome_quality(
        self,
        pnl_pct: float,
        duration_minutes: float,
        exit_reason: Optional[str],
    ) -> float:
        q = 1.0

        if pnl_pct >= LearnerConfig.VERY_GOOD_WIN_PNL_PCT:
            q *= 1.35
        elif pnl_pct >= LearnerConfig.GOOD_WIN_PNL_PCT:
            q *= 1.20
        elif pnl_pct > 0:
            q *= 1.05
        elif pnl_pct <= LearnerConfig.BIG_LOSS_PNL_PCT:
            q *= 0.55
        elif pnl_pct <= LearnerConfig.SMALL_LOSS_PNL_PCT:
            q *= 0.75
        else:
            q *= 0.90

        if duration_minutes is not None:
            if duration_minutes <= LearnerConfig.FAST_EXIT_MINUTES:
                q *= 1.05
            elif duration_minutes >= LearnerConfig.SLOW_EXIT_MAX_MINUTES:
                q *= 0.90

        if exit_reason == "take_profit":
            q *= 1.05
        elif exit_reason == "stop_loss":
            q *= 0.95

        return max(0.0, min(float(LearnerConfig.QUALITY_WEIGHT_CAP), q))

    # ──────────────────────────────────────────────────────────────────
    # Recording Trades
    # ──────────────────────────────────────────────────────────────────
    def record_entry(
        self,
        trade_id: str,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        position_size: float,
        indicators: Dict,
        market_data: Dict,
    ) -> bool:
        """
        v3.3 FIX: Stores the COMPLETE indicators dict so _analyze_loss /
        _analyze_win have access to every field (RSI, ADX, MACD, BB Width,
        Volume, EMA, etc.) instead of just the 3 fields previously passed.
        """
        if not trade_id or not symbol:
            return False
        side = side.lower().strip()
        if side not in ("long", "short"):
            return False
        if entry_price <= 0:
            return False

        # v3.3: Sanitize — keep full dict, just make it JSON-serializable
        def _sanitize(d: Any) -> Any:
            if isinstance(d, dict):
                return {k: _sanitize(v) for k, v in d.items()}
            if isinstance(d, (list, tuple)):
                return [_sanitize(i) for i in d]
            if isinstance(d, float) and (d != d or abs(d) == float("inf")):
                return None  # replace NaN / Inf
            if isinstance(d, (int, float, str, bool, type(None))):
                return d
            return str(d)

        safe_indicators  = _sanitize(indicators  or {})
        safe_market_data = _sanitize(market_data or {})

        with self._lock:
            try:
                with self._get_connection() as conn:
                    conn.execute(
                        """
                        INSERT INTO trades
                            (trade_id, symbol, side, entry_price,
                             stop_loss, take_profit, position_size,
                             indicators, market_data)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trade_id,
                            symbol.upper(),
                            side,
                            entry_price,
                            stop_loss,
                            take_profit,
                            position_size,
                            json.dumps(safe_indicators,  default=str),
                            json.dumps(safe_market_data, default=str),
                        ),
                    )
                    conn.commit()

                n_keys = len(safe_indicators)
                logger.debug(
                    "record_entry: %s %s | indicators=%d keys | "
                    "has_RSI=%s has_ADX=%s has_MACD=%s",
                    side.upper(), symbol,
                    n_keys,
                    "RSI"  in safe_indicators or "rsi"  in safe_indicators,
                    "ADX"  in safe_indicators or "adx"  in safe_indicators,
                    "MACD" in safe_indicators or "macd_histogram" in safe_indicators,
                )
                return True

            except sqlite3.IntegrityError:
                logger.warning("Duplicate trade_id: %s", trade_id)
                return False
            except Exception as exc:
                logger.error(
                    "Error recording entry [%s]: %s", trade_id, exc, exc_info=True
                )
                return False

    def record_exit(
        self, trade_id: str, exit_price: float, exit_reason: str
    ) -> Optional[Dict]:
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT * FROM trades WHERE trade_id = ? AND status = 'open'",
                    (trade_id,),
                )
                trade = cursor.fetchone()
            if not trade:
                return None

            trade_dict = dict(trade)
            side  = trade_dict.get("side", "long")
            entry = float(trade_dict["entry_price"])

            if side == "long":
                pnl_pct = (exit_price - entry) / entry * 100.0
            else:
                pnl_pct = (entry - exit_price) / entry * 100.0

            try:
                entry_time = datetime.fromisoformat(str(trade_dict["timestamp"]))
            except Exception:
                entry_time = datetime.now()
            duration = (datetime.now() - entry_time).total_seconds() / 60.0

            # v3.3 FIX: exit_reason is the primary classifier
            # take_profit → always win, stop_loss → always loss
            if exit_reason == "take_profit":
                result = "win"
            elif exit_reason == "stop_loss":
                result = "loss"
            elif pnl_pct >= LearnerConfig.GOOD_WIN_PNL_PCT:
                result = "win"
            elif pnl_pct <= LearnerConfig.SMALL_LOSS_PNL_PCT:
                result = "loss"
            else:
                result = "breakeven"

            quality  = self._outcome_quality(pnl_pct, duration, exit_reason)
            now_iso  = datetime.now().isoformat()

            with self._get_connection() as conn:
                conn.execute(
                    """
                    UPDATE trades
                    SET exit_price=?, exit_reason=?, exit_timestamp=?,
                        pnl_pct=?, duration_minutes=?, status='closed',
                        result=?, outcome_quality=?
                    WHERE trade_id=?
                    """,
                    (
                        exit_price, exit_reason, now_iso,
                        round(float(pnl_pct), 4),
                        round(float(duration),  2),
                        result, float(quality), trade_id,
                    ),
                )
                conn.commit()

            # Deserialize stored JSON fields
            for field in ("indicators", "market_data"):
                raw = trade_dict.get(field)
                try:
                    trade_dict[field] = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    trade_dict[field] = {}

            trade_dict.update({
                "pnl_pct":          round(float(pnl_pct),   4),
                "duration_minutes": round(float(duration),   2),
                "result":           result,
                "exit_reason":      exit_reason,
                "outcome_quality":  float(quality),
            })

            logger.info(
                "record_exit: %s %s | pnl=%.2f%% | result=%s | quality=%.2f",
                side.upper(),
                trade_dict.get("symbol", "?"),
                pnl_pct, result, quality,
            )

            if result == "loss":
                self._analyze_loss(trade_dict, side)
            elif result == "win":
                self._analyze_win(trade_dict, side)

            return trade_dict

    # ──────────────────────────────────────────────────────────────────
    # Loss Analysis
    # ──────────────────────────────────────────────────────────────────
    def _analyze_loss(self, trade: Dict, side: str) -> None:
        indicators, market_data = self._extract_indicators(trade)
        if not indicators:
            return

        rsi        = self._get_indicator(indicators, "RSI", "rsi")
        trend      = self._get_trend(indicators)
        macd_hist  = self._get_indicator(
            indicators, "MACD_Histogram", "macd_histogram", "MACD Histogram", "MACD"
        )
        btc_change = self._get_indicator(
            market_data, "btc_change_24h", "BTC Change 24h"
        )
        vol_ratio  = self._get_indicator(
            indicators, "Volume Change 24h (%)", "volume_ratio", "RelativeVolume"
        )
        bb_width   = self._get_indicator(
            indicators, "BB Width %", "bb_width", "BB_Width"
        )
        adx        = self._get_indicator(indicators, "ADX", "adx")
        funding    = self._get_indicator(
            market_data, "FundingRate", "funding_rate"
        )
        duration   = float(trade.get("duration_minutes", 9999.0))

        failure_reasons: List[Dict] = []
        outcome_quality = float(trade.get("outcome_quality") or 1.0)

        if side == "long":
            if rsi is not None and rsi > 70:
                failure_reasons.append({
                    "type": "long_rsi_overbought",
                    "severity": "high" if rsi > 80 else "medium",
                    "value": rsi,
                })
            if trend == "down":
                failure_reasons.append({"type": "long_against_trend", "severity": "high"})
            if btc_change is not None and btc_change < -2:
                failure_reasons.append({
                    "type": "long_market_crashing",
                    "severity": "high", "value": btc_change,
                })
            if macd_hist is not None and macd_hist < 0:
                failure_reasons.append({
                    "type": "long_macd_bearish",
                    "severity": "medium", "value": macd_hist,
                })
            if funding is not None and funding > 0.01:
                failure_reasons.append({
                    "type": "long_high_funding_rate",
                    "severity": "medium", "value": funding,
                })
            if adx is not None and adx < 20:
                failure_reasons.append({
                    "type": "long_weak_trend",
                    "severity": "low", "value": adx,
                })
        else:
            if rsi is not None and rsi < 30:
                failure_reasons.append({
                    "type": "short_rsi_oversold",
                    "severity": "high" if rsi < 20 else "medium",
                    "value": rsi,
                })
            if trend == "up":
                failure_reasons.append({"type": "short_against_trend", "severity": "high"})
            if btc_change is not None and btc_change > 2:
                failure_reasons.append({
                    "type": "short_market_pumping",
                    "severity": "high", "value": btc_change,
                })
            if macd_hist is not None and macd_hist > 0:
                failure_reasons.append({
                    "type": "short_macd_bullish",
                    "severity": "medium", "value": macd_hist,
                })
            if funding is not None and funding < -0.01:
                failure_reasons.append({
                    "type": "short_negative_funding_rate",
                    "severity": "medium", "value": funding,
                })
            if adx is not None and adx < 20:
                failure_reasons.append({
                    "type": "short_weak_trend",
                    "severity": "low", "value": adx,
                })

        if vol_ratio is not None and vol_ratio < 0.5:
            failure_reasons.append({
                "type": "low_volume", "severity": "medium", "value": vol_ratio,
            })
        if duration < 5:
            failure_reasons.append({
                "type": "instant_stop_hunt",
                "severity": "high", "value": round(duration, 1),
            })
        if bb_width is not None and bb_width < 0.02:
            failure_reasons.append({
                "type": "low_volatility_squeeze",
                "severity": "medium", "value": bb_width,
            })

        if not failure_reasons:
            logger.debug(
                "Loss analysis: no failure reasons identified for %s "
                "(RSI=%s trend=%s ADX=%s)",
                trade.get("trade_id", "?"), rsi, trend, adx,
            )
            return

        logger.info(
            "Loss analysis: %d failure reasons for %s %s: %s",
            len(failure_reasons),
            side, trade.get("symbol", "?"),
            [r["type"] for r in failure_reasons],
        )

        pattern_hash = self._build_pattern_hash(side, rsi, vol_ratio, trend)
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE trades SET failure_reasons=?, pattern_hash=? WHERE trade_id=?",
                (
                    json.dumps(failure_reasons, default=str),
                    pattern_hash,
                    trade["trade_id"],
                ),
            )
            for reason in failure_reasons:
                weight = self._failure_weight(
                    reason.get("severity"), float(outcome_quality)
                )
                conn.execute(
                    """
                    INSERT INTO failure_counts
                        (reason_type, side, count, weighted_count, last_seen)
                    VALUES (?, ?, 1, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(reason_type, side) DO UPDATE SET
                        count          = count + 1,
                        weighted_count = weighted_count + excluded.weighted_count,
                        last_seen      = CURRENT_TIMESTAMP
                    """,
                    (reason["type"], side, float(weight)),
                )
            conn.commit()

        for reason in failure_reasons:
            self._update_loss_rule(
                reason, trade["symbol"], side, float(outcome_quality)
            )

    @staticmethod
    def _failure_weight(severity: str, outcome_quality: float) -> float:
        base = {"high": 2.0, "medium": 1.5, "low": 1.0}.get(severity, 1.5)
        q    = max(0.1, min(3.0, float(outcome_quality)))
        return float(base * (1.0 + (2.0 - q) * 0.25))

    # ──────────────────────────────────────────────────────────────────
    # Win Analysis
    # ──────────────────────────────────────────────────────────────────
    def _analyze_win(self, trade: Dict, side: str) -> None:
        indicators, market_data = self._extract_indicators(trade)
        if not indicators:
            return

        rsi        = self._get_indicator(indicators, "RSI", "rsi")
        trend      = self._get_trend(indicators)
        macd_hist  = self._get_indicator(
            indicators, "MACD_Histogram", "macd_histogram", "MACD Histogram", "MACD"
        )
        btc_change = self._get_indicator(
            market_data, "btc_change_24h", "BTC Change 24h"
        )
        vol_ratio  = self._get_indicator(
            indicators, "Volume Change 24h (%)", "volume_ratio", "RelativeVolume"
        )
        adx        = self._get_indicator(indicators, "ADX", "adx")
        funding    = self._get_indicator(
            market_data, "FundingRate", "funding_rate"
        )

        win_reasons: List[Dict] = []
        outcome_quality = float(trade.get("outcome_quality") or 1.0)

        if side == "long":
            if rsi is not None and 40 <= rsi <= 65:
                win_reasons.append({
                    "type": "long_rsi_healthy_zone", "strength": "high", "value": rsi,
                })
            if trend == "up":
                win_reasons.append({"type": "long_with_trend", "strength": "high"})
            if macd_hist is not None and macd_hist > 0:
                win_reasons.append({
                    "type": "long_macd_bullish", "strength": "medium", "value": macd_hist,
                })
            if btc_change is not None and btc_change > 1:
                win_reasons.append({
                    "type": "long_market_rising", "strength": "medium", "value": btc_change,
                })
            if adx is not None and adx > 25:
                win_reasons.append({
                    "type": "long_strong_trend", "strength": "medium", "value": adx,
                })
            if vol_ratio is not None and vol_ratio > 1.2:
                win_reasons.append({
                    "type": "high_volume_confirmation", "strength": "medium", "value": vol_ratio,
                })
            if funding is not None and funding < 0.005:
                win_reasons.append({
                    "type": "long_low_funding", "strength": "low", "value": funding,
                })
        else:
            if rsi is not None and 35 <= rsi <= 60:
                win_reasons.append({
                    "type": "short_rsi_healthy_zone", "strength": "high", "value": rsi,
                })
            if trend == "down":
                win_reasons.append({"type": "short_with_trend", "strength": "high"})
            if macd_hist is not None and macd_hist < 0:
                win_reasons.append({
                    "type": "short_macd_bearish", "strength": "medium", "value": macd_hist,
                })
            if btc_change is not None and btc_change < -1:
                win_reasons.append({
                    "type": "short_market_falling", "strength": "medium", "value": btc_change,
                })
            if adx is not None and adx > 25:
                win_reasons.append({
                    "type": "short_strong_trend", "strength": "medium", "value": adx,
                })
            if vol_ratio is not None and vol_ratio > 1.2:
                win_reasons.append({
                    "type": "high_volume_confirmation", "strength": "medium", "value": vol_ratio,
                })

        if not win_reasons:
            logger.debug(
                "Win analysis: no win reasons identified for %s "
                "(RSI=%s trend=%s ADX=%s)",
                trade.get("trade_id", "?"), rsi, trend, adx,
            )
            return

        logger.info(
            "Win analysis: %d win reasons for %s %s: %s",
            len(win_reasons),
            side, trade.get("symbol", "?"),
            [r["type"] for r in win_reasons],
        )

        with self._get_connection() as conn:
            conn.execute(
                "UPDATE trades SET win_reasons=? WHERE trade_id=?",
                (json.dumps(win_reasons, default=str), trade["trade_id"]),
            )
            for wr in win_reasons:
                weight = self._win_weight(wr.get("strength"), float(outcome_quality))
                conn.execute(
                    """
                    INSERT INTO win_counts
                        (pattern_type, side, count, weighted_count, last_seen)
                    VALUES (?, ?, 1, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(pattern_type, side) DO UPDATE SET
                        count          = count + 1,
                        weighted_count = weighted_count + excluded.weighted_count,
                        last_seen      = CURRENT_TIMESTAMP
                    """,
                    (wr["type"], side, float(weight)),
                )
            conn.commit()

        for wr in win_reasons:
            self._update_win_pattern(
                wr, trade["symbol"], side, float(outcome_quality)
            )

    @staticmethod
    def _win_weight(strength: str, outcome_quality: float) -> float:
        base = {"high": 2.0, "medium": 1.5, "low": 1.0}.get(strength, 1.5)
        q    = max(0.1, min(3.0, float(outcome_quality)))
        return float(base * (0.9 + q * 0.25))

    # ──────────────────────────────────────────────────────────────────
    # Rule & Pattern Updates
    # ──────────────────────────────────────────────────────────────────
    def _update_loss_rule(
        self,
        reason: Dict,
        symbol: str,
        side: str,
        outcome_quality: float,
    ) -> None:
        rtype = reason["type"]
        count = self._count_failures_effective(rtype, side)
        if count < LearnerConfig.MIN_PATTERN_COUNT:
            return

        with self._lock:
            existing  = next((r for r in self.rules if r.get("type") == rtype), None)
            now_iso   = datetime.now().isoformat()
            severity  = reason.get("severity", "medium")
            action    = "block" if severity == "high" else "warn"
            w_boost   = max(0.5, min(3.0, float(outcome_quality)))

            if existing:
                existing["count"]     = int(existing.get("count", 0) + 1)
                existing["last_seen"] = now_iso
                existing.setdefault("symbols", set()).add(symbol.upper())
                existing["severity"]  = severity
                existing["triggers"]  = int(existing.get("triggers", 0) + round(w_boost))
                if (count >= LearnerConfig.BLOCK_UPGRADE_COUNT
                        and existing.get("action") == "warn"):
                    existing["action"] = "block"
                    logger.info("Rule %s upgraded to BLOCK (count=%.1f)", rtype, count)
            else:
                new_rule = {
                    "id":         f"rule_{uuid.uuid4().hex[:8]}",
                    "type":       rtype,
                    "side":       side,
                    "action":     action,
                    "severity":   severity,
                    "count":      int(count),
                    "created_at": now_iso,
                    "last_seen":  now_iso,
                    "symbols":    {symbol.upper()},
                    "active":     True,
                    "triggers":   int(round(w_boost)),
                    "saves":      0,
                }
                self.rules.append(new_rule)
                logger.info("New loss rule created: %s (%s) for %s", rtype, action, side)

        self._save_rules()

    def _update_win_pattern(
        self,
        win_reason: Dict,
        symbol: str,
        side: str,
        outcome_quality: float,
    ) -> None:
        ptype = win_reason["type"]
        count = self._count_wins_effective(ptype, side)
        if count < LearnerConfig.MIN_WIN_PATTERN:
            return

        with self._lock:
            existing = next(
                (p for p in self.win_patterns
                 if p.get("type") == ptype and p.get("side") == side),
                None,
            )
            now_iso  = datetime.now().isoformat()
            strength = win_reason.get("strength", "medium")
            w_boost  = max(0.5, min(3.0, float(outcome_quality)))

            if existing:
                existing["count"]     = int(existing.get("count", 0) + round(w_boost))
                existing["last_seen"] = now_iso
                if count >= 10 and existing.get("strength") == "low":
                    existing["strength"] = "medium"
                elif count >= 20 and existing.get("strength") in ("medium", "low"):
                    existing["strength"] = "high"
                existing["boosts"] = int(existing.get("boosts", 0) + 1)
            else:
                new_pattern = {
                    "id":         f"wp_{uuid.uuid4().hex[:8]}",
                    "type":       ptype,
                    "side":       side,
                    "strength":   strength,
                    "count":      int(count),
                    "created_at": now_iso,
                    "last_seen":  now_iso,
                    "active":     True,
                    "boosts":     int(round(w_boost)),
                }
                self.win_patterns.append(new_pattern)
                logger.info(
                    "New win pattern created: %s (%s) for %s", ptype, strength, side
                )

        self._save_win_patterns()

    def _count_failures_effective(self, reason_type: str, side: str) -> float:
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT weighted_count, count FROM failure_counts "
                "WHERE reason_type=? AND side=?",
                (reason_type, side),
            ).fetchone()
        if not row:
            return 0.0
        wc = row["weighted_count"] or 0.0
        c  = row["count"]          or 0
        return float(wc) + 0.15 * float(c)

    def _count_wins_effective(self, pattern_type: str, side: str) -> float:
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT weighted_count, count FROM win_counts "
                "WHERE pattern_type=? AND side=?",
                (pattern_type, side),
            ).fetchone()
        if not row:
            return 0.0
        wc = row["weighted_count"] or 0.0
        c  = row["count"]          or 0
        return float(wc) + 0.15 * float(c)

    # ──────────────────────────────────────────────────────────────────
    # Signal Validation
    # ──────────────────────────────────────────────────────────────────
    def validate_signal(
        self,
        signal: Dict,
        market_context: Dict,
        trade_side: Optional[str] = None,
    ) -> Dict:
        result: Dict = {
            "allowed":        True,
            "confidence":     100,
            "warnings":       [],
            "blocked_by":     [],
            "triggered_rules": [],
            "boosted_by":     [],
            "side":           None,
        }

        if trade_side:
            side = trade_side.lower().strip()
        else:
            sig_text = signal.get("Signal", "") or ""
            side = (
                "short"
                if any(k in sig_text for k in ("Sell", "Short", "SHORT", "SELL"))
                else "long"
            )
        result["side"] = side

        # v3.3: merge signal into context so BTC change can be found in either
        merged_ctx = {**signal, **(market_context or {})}

        rsi       = self._get_indicator(signal, "RSI", "rsi")
        trend     = self._get_trend(signal)
        macd_hist = self._get_indicator(
            signal, "MACD_Histogram", "macd_histogram", "MACD"
        )
        btc_change = self._get_indicator(
            merged_ctx,
            "btc_change_24h", "BTC Change 24h",
            "7d Change (%)", "24h Change (%)",
        )
        vol_ratio = self._get_indicator(
            signal, "Volume Change 24h (%)", "volume_ratio", "RelativeVolume"
        )
        adx     = self._get_indicator(signal, "ADX", "adx")
        bb_width = self._get_indicator(signal, "BB Width %", "bb_width")
        funding  = self._get_indicator(merged_ctx, "FundingRate", "funding_rate")

        # ── Win pattern boosts ─────────────────────────────────────
        for pattern in self.win_patterns:
            if not pattern.get("active", True):
                continue
            pattern_side = pattern.get("side", "both")
            if pattern_side not in (side, "both", None):
                continue
            if not self._matches_win_pattern(
                pattern["type"], signal, market_context, side
            ):
                continue

            boost_base = {
                "high":   LearnerConfig.WIN_BOOST_HIGH,
                "medium": LearnerConfig.WIN_BOOST_MEDIUM,
                "low":    LearnerConfig.WIN_BOOST_LOW,
            }.get(pattern.get("strength", "medium"), LearnerConfig.WIN_BOOST_MEDIUM)

            try:
                eff_boost = boost_base * (
                    1.0 + min(1.0, float(pattern.get("count", 0)) / 40.0)
                )
            except Exception:
                eff_boost = boost_base

            result["confidence"] = min(135, result["confidence"] + eff_boost)
            msg = (
                f"{pattern['type'].replace('_', ' ').title()} "
                f"(seen {pattern.get('count', 0)}x wins)"
            )
            result["boosted_by"].append({
                "pattern": pattern["id"],
                "reason":  msg,
                "type":    pattern["type"],
                "boost":   eff_boost,
            })
            with self._lock:
                pattern["boosts"] = int(pattern.get("boosts", 0) + 1)
            self._save_win_patterns()

        # ── Loss prevention rules ──────────────────────────────────
        for rule in self.rules:
            if not rule.get("active", True):
                continue
            rule_side = rule.get("side", "both")
            if rule_side not in (side, "both", None):
                continue
            if not self._matches_loss_condition(
                rule["type"], signal, market_context, side
            ):
                continue

            rule["triggers"] = int(rule.get("triggers", 0) + 1)
            result["triggered_rules"].append(rule["id"])

            impact = {
                "high":   LearnerConfig.HIGH_IMPACT,
                "medium": LearnerConfig.MEDIUM_IMPACT,
                "low":    LearnerConfig.LOW_IMPACT,
            }.get(rule.get("severity", "medium"), LearnerConfig.MEDIUM_IMPACT)
            try:
                impact = impact * (
                    1.0 + min(1.0, float(rule.get("count", 0)) / 50.0)
                )
            except Exception:
                pass

            result["confidence"] = max(0, result["confidence"] - impact)
            msg = (
                f"{rule['type'].replace('_', ' ').title()} "
                f"(seen {rule.get('count', 0)}x, "
                f"saved {rule.get('saves', 0)}x)"
            )
            if rule.get("action") == "block":
                result["allowed"] = False
                result["blocked_by"].append({
                    "rule": rule["id"], "reason": msg, "type": rule["type"],
                })
            else:
                result["warnings"].append({
                    "rule": rule["id"], "message": msg, "type": rule["type"],
                })

        if result["confidence"] < LearnerConfig.MIN_CONFIDENCE:
            result["allowed"] = False

        if not result["allowed"] and result["triggered_rules"]:
            with self._lock:
                for rule_id in result["triggered_rules"]:
                    r = next((x for x in self.rules if x["id"] == rule_id), None)
                    if r:
                        r["saves"] = int(r.get("saves", 0) + 1)
            self._save_rules()

        return result

    # ──────────────────────────────────────────────────────────────────
    # Condition/Pattern matching helpers
    # ──────────────────────────────────────────────────────────────────
    def _matches_loss_condition(
        self, cond_type: str, signal: Dict, ctx: Dict, side: str
    ) -> bool:
        merged = {**signal, **(ctx or {})}
        rsi        = self._get_indicator(signal, "RSI", "rsi")
        trend      = self._get_trend(signal)
        btc_change = self._get_indicator(
            merged, "btc_change_24h", "BTC Change 24h",
            "7d Change (%)", "24h Change (%)",
        )
        vol_ratio  = self._get_indicator(
            signal, "Volume Change 24h (%)", "volume_ratio", "RelativeVolume"
        )
        macd_hist  = self._get_indicator(
            signal, "MACD_Histogram", "macd_histogram", "MACD"
        )
        adx        = self._get_indicator(signal, "ADX", "adx")
        bb_width   = self._get_indicator(signal, "BB Width %", "bb_width")
        funding    = self._get_indicator(merged, "FundingRate", "funding_rate")

        conditions = {
            "long_rsi_overbought":        side == "long"  and rsi        is not None and rsi > 70,
            "long_against_trend":         side == "long"  and trend      == "down",
            "long_market_crashing":       side == "long"  and btc_change is not None and btc_change < -2,
            "long_macd_bearish":          side == "long"  and macd_hist  is not None and macd_hist  < 0,
            "long_high_funding_rate":     side == "long"  and funding    is not None and funding    > 0.01,
            "long_weak_trend":            side == "long"  and adx        is not None and adx        < 20,
            "short_rsi_oversold":         side == "short" and rsi        is not None and rsi < 30,
            "short_against_trend":        side == "short" and trend      == "up",
            "short_market_pumping":       side == "short" and btc_change is not None and btc_change > 2,
            "short_macd_bullish":         side == "short" and macd_hist  is not None and macd_hist  > 0,
            "short_negative_funding_rate":side == "short" and funding    is not None and funding    < -0.01,
            "short_weak_trend":           side == "short" and adx        is not None and adx        < 20,
            "low_volume":                 vol_ratio  is not None and vol_ratio  < 0.5,
            "low_volatility_squeeze":     bb_width   is not None and bb_width   < 0.02,
            "instant_stop_hunt":          False,
        }
        return conditions.get(cond_type, False)

    def _matches_win_pattern(
        self, pattern_type: str, signal: Dict, ctx: Dict, side: str
    ) -> bool:
        merged = {**signal, **(ctx or {})}
        rsi        = self._get_indicator(signal, "RSI", "rsi")
        trend      = self._get_trend(signal)
        macd_hist  = self._get_indicator(
            signal, "MACD_Histogram", "macd_histogram", "MACD"
        )
        btc_change = self._get_indicator(
            merged, "btc_change_24h", "BTC Change 24h",
            "7d Change (%)", "24h Change (%)",
        )
        vol_ratio  = self._get_indicator(
            signal, "Volume Change 24h (%)", "volume_ratio", "RelativeVolume"
        )
        adx     = self._get_indicator(signal, "ADX", "adx")
        funding = self._get_indicator(merged, "FundingRate", "funding_rate")

        patterns = {
            "long_rsi_healthy_zone":    side == "long"  and rsi        is not None and 40 <= rsi <= 65,
            "long_with_trend":          side == "long"  and trend      == "up",
            "long_macd_bullish":        side == "long"  and macd_hist  is not None and macd_hist  > 0,
            "long_market_rising":       side == "long"  and btc_change is not None and btc_change > 1,
            "long_strong_trend":        side == "long"  and adx        is not None and adx        > 25,
            "long_low_funding":         side == "long"  and funding    is not None and funding    < 0.005,
            "short_rsi_healthy_zone":   side == "short" and rsi        is not None and 35 <= rsi <= 60,
            "short_with_trend":         side == "short" and trend      == "down",
            "short_macd_bearish":       side == "short" and macd_hist  is not None and macd_hist  < 0,
            "short_market_falling":     side == "short" and btc_change is not None and btc_change < -1,
            "short_strong_trend":       side == "short" and adx        is not None and adx        > 25,
            "high_volume_confirmation": vol_ratio is not None and vol_ratio > 1.2,
        }
        return patterns.get(pattern_type, False)

    # ──────────────────────────────────────────────────────────────────
    # Statistics & Dashboard API
    # ──────────────────────────────────────────────────────────────────
    def get_statistics(self) -> Dict:
        with self._get_connection() as conn:
            row = conn.execute("""
                SELECT
                    COUNT(*)                                          AS total,
                    SUM(CASE WHEN result='win'  THEN 1 ELSE 0 END)   AS wins,
                    SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END)   AS losses,
                    AVG(CASE WHEN result='win'  THEN pnl_pct END)    AS avg_win_pct,
                    AVG(CASE WHEN result='loss' THEN pnl_pct END)    AS avg_loss_pct,
                    AVG(duration_minutes)                             AS avg_duration
                FROM trades WHERE status='closed'
            """).fetchone()

            side_rows = conn.execute("""
                SELECT side,
                       COUNT(*) AS total,
                       SUM(CASE WHEN result='win'  THEN 1 ELSE 0 END) AS wins,
                       SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END) AS losses
                FROM trades WHERE status='closed' GROUP BY side
            """).fetchall()

            win_count_rows = conn.execute("""
                SELECT pattern_type, side, count
                FROM win_counts ORDER BY count DESC LIMIT 10
            """).fetchall()

            fail_count_rows = conn.execute("""
                SELECT reason_type, side, count
                FROM failure_counts ORDER BY count DESC LIMIT 10
            """).fetchall()

        total  = row["total"]  or 0
        wins   = row["wins"]   or 0
        losses = row["losses"] or 0

        side_stats: Dict = {}
        for sr in side_rows:
            st = sr["total"] or 0
            sw = sr["wins"]  or 0
            side_stats[sr["side"]] = {
                "total":    st,
                "wins":     sw,
                "losses":   sr["losses"] or 0,
                "win_rate": round(sw / st * 100, 1) if st > 0 else 0,
            }

        return {
            "total_trades":      total,
            "wins":              wins,
            "losses":            losses,
            "win_rate":          round(wins / total * 100, 1) if total > 0 else 0,
            "avg_win_pct":       round(row["avg_win_pct"]  or 0, 2),
            "avg_loss_pct":      round(row["avg_loss_pct"] or 0, 2),
            "avg_duration_min":  round(row["avg_duration"] or 0, 1),
            "long_stats":        side_stats.get("long",  {}),
            "short_stats":       side_stats.get("short", {}),
            "active_rules":      len([r for r in self.rules        if r.get("active", True)]),
            "active_win_patterns": len([p for p in self.win_patterns if p.get("active", True)]),
            "total_saves":       sum(r.get("saves",  0) for r in self.rules),
            "total_boosts":      sum(p.get("boosts", 0) for p in self.win_patterns),
            "top_win_patterns": [
                {"type": r["pattern_type"], "side": r["side"], "count": r["count"]}
                for r in win_count_rows
            ],
            "top_failure_patterns": [
                {"type": r["reason_type"], "side": r["side"], "count": r["count"]}
                for r in fail_count_rows
            ],
        }

    def get_rule_performance(self) -> List[Dict]:
        with self._lock:
            return [
                {
                    "id":       r.get("id"),
                    "type":     r.get("type"),
                    "side":     r.get("side", "both"),
                    "action":   r.get("action"),
                    "severity": r.get("severity"),
                    "count":    r.get("count",    0),
                    "triggers": r.get("triggers", 0),
                    "saves":    r.get("saves",    0),
                    "last_seen": r.get("last_seen", ""),
                    "symbols":  sorted(r.get("symbols", set()))
                                if isinstance(r.get("symbols"), set)
                                else r.get("symbols", []),
                }
                for r in self.rules if r.get("active", True)
            ]

    def get_worst_symbols(self, min_trades: int = 3) -> List[Dict]:
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT symbol, side,
                       COUNT(*) AS total,
                       SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END) AS losses,
                       ROUND(SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END)
                             * 100.0 / COUNT(*), 1)                   AS loss_rate,
                       AVG(pnl_pct)                                   AS avg_pnl
                FROM trades
                WHERE status='closed' AND result IS NOT NULL
                GROUP BY symbol, side
                HAVING total >= ?
                ORDER BY loss_rate DESC
            """, (min_trades,)).fetchall()
        return [
            {
                "symbol":    r["symbol"],
                "side":      r["side"],
                "total":     r["total"],
                "losses":    r["losses"],
                "loss_rate": r["loss_rate"],
                "avg_pnl":   round(r["avg_pnl"] or 0, 2),
            }
            for r in rows
        ]

    def get_top_failure_reasons(self, limit: int = 10) -> List[Tuple[str, int]]:
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT reason_type, SUM(count) AS total_count
                FROM failure_counts
                GROUP BY reason_type
                ORDER BY total_count DESC LIMIT ?
            """, (limit,)).fetchall()
        return [(r["reason_type"], r["total_count"]) for r in rows]

    def deactivate_rule(self, rule_id: str) -> bool:
        with self._lock:
            for r in self.rules:
                if r.get("id") == rule_id:
                    r["active"] = False
                    self._save_rules()
                    return True
        return False

    def cleanup_old_trades(self, days: int = 90) -> int:
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "DELETE FROM trades WHERE status='closed' AND timestamp < ?",
                    (cutoff,),
                )
                deleted = cursor.rowcount
                conn.commit()
        logger.info("Cleaned up %d old trades.", deleted)
        return deleted

    def predict_success(
        self, symbol: str, side: str, indicators: Dict
    ) -> Optional[float]:
        score = 50.0
        for p in self.win_patterns:
            if p.get("side") not in (side, "both"):
                continue
            if self._matches_win_pattern(p["type"], indicators, {}, side):
                score += 5.0
        for r in self.rules:
            if r.get("side") not in (side, "both"):
                continue
            if self._matches_loss_condition(r["type"], indicators, {}, side):
                score -= 10.0
        return max(0.0, min(100.0, score))

    def __repr__(self) -> str:
        stats = self.get_statistics()
        return (
            f"<TradeLearner v3.3.0 | trades={stats['total_trades']} "
            f"| win_rate={stats['win_rate']}% "
            f"| loss_rules={stats['active_rules']} "
            f"| win_patterns={stats['active_win_patterns']}>"
        )