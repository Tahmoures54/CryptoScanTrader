# ===== trading/bot_config.py =====
"""
BotConfig v2.2 — Atomic Write + CCXT-Compatible + Field Aliases

Changes vs previous:
  - save_config از فایل موقت یکتا + os.replace اتمیک استفاده می‌کند
  - validate_config محدود به exchange == toobit نیست — هر CCXT exchange را می‌پذیرد
  - فیلدهای alias: stop_loss_pct / take_profit_pct / max_positions
    به stop_loss_percent / take_profit_percent / max_open_positions نگاشت می‌شوند
    (bot_panel و signal_tracker از نام‌های کوتاه استفاده می‌کنند)
  - _resolve_config_path از APPDATA_DIR به عنوان fallback استفاده می‌کند
  - load_config مسیر را در cfg.config_file ذخیره می‌کند
  - (v2.2) futures همیشه False (فقط اسپات) – دیگر امکان فعال‌سازی فیوچرز وجود ندارد
  - (v2.3) افزودن فیلدهای تأیید/فیلتر/تریلینگ و خاصیت position_size
"""
from __future__ import annotations

import os
import json
import logging
import threading
import uuid
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field, asdict

from cryptography.fernet import Fernet, InvalidToken

from core.config import APPDATA_DIR
from core.encryption import get_encryption_key

logger = logging.getLogger(__name__)

_SOURCE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_FILE = str(_SOURCE_DIR / "data" / "bot_config.json")

# قفل سراسری برای جلوگیری از Write Conflict
_CONFIG_LOCK = threading.Lock()

_REPLACE_RETRY = 4
_REPLACE_DELAY = 0.05  # ثانیه


# ══════════════════════════════════════════════════════════════
# Path Resolution
# ══════════════════════════════════════════════════════════════

def _resolve_config_path(path: str) -> str:
    if not path:
        return DEFAULT_CONFIG_FILE
    if os.path.isabs(path):
        return path
    cwd_candidate = os.path.join(os.getcwd(), path)
    if os.path.exists(cwd_candidate):
        return cwd_candidate
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app_candidate = os.path.join(base_dir, path)
    if os.path.exists(app_candidate):
        return app_candidate
    return os.path.join(APPDATA_DIR, path)


# ══════════════════════════════════════════════════════════════
# Encryption Helpers
# ══════════════════════════════════════════════════════════════

def _encrypt_text(value: str, key: bytes) -> str:
    if not value:
        return ""
    try:
        return Fernet(key).encrypt(value.encode("utf-8")).hex()
    except Exception as e:
        logger.error("Failed to encrypt text: %s", e)
        return ""


def _decrypt_text(hex_token: str, key: bytes) -> str:
    if not hex_token:
        return ""
    try:
        return Fernet(key).decrypt(bytes.fromhex(hex_token)).decode("utf-8")
    except Exception as e:
        logger.error("Failed to decrypt text: %s", e)
        return ""


# ══════════════════════════════════════════════════════════════
# BotConfig Dataclass
# ══════════════════════════════════════════════════════════════

@dataclass
class BotConfig:
    # Exchange
    exchange:         str  = "simulator"
    api_key:          str  = ""
    api_secret:       str  = ""
    testnet:          bool = False
    futures:          bool = False   # همیشه False (فقط اسپات)
    exchange_options: Dict[str, Any] = field(default_factory=dict)

    # Trading
    trading_pairs:    List[str] = field(default_factory=lambda: ["BTCUSDT", "ETHUSDT"])
    strategy:         str  = "advanced"
    quote_currency:   str  = "USDT"
    candle_interval:  str  = "15m"
    kline_limit:      int  = 200

    # Risk Management
    risk_per_trade:        float = 2.0
    max_open_positions:    int   = 3
    stop_loss_percent:     float = 2.0
    take_profit_percent:   float = 5.0
    max_drawdown_percent:  float = 10.0

    # Smart Stop Management
    trailing_stop:           bool  = True
    trailing_activation_pct: float = 2.0
    enable_break_even:       bool  = True
    break_even_pct:          float = 1.5

    # Position Sizing
    position_size_mode:  str   = "fixed"
    fixed_position_quote: float = 50.0

    # Indicators
    rsi_period:   int   = 14
    macd_fast:    int   = 12
    macd_slow:    int   = 26
    macd_signal:  int   = 9
    bb_period:    int   = 20
    bb_std:       float = 2.0
    stoch_k:      int   = 14
    stoch_d:      int   = 3
    adx_period:   int   = 14
    # Optional overrides for the shared indicator calculation pipeline.
    indicator_config: Dict[str, Any] = field(default_factory=dict)

    # Automation
    check_interval_seconds: int  = 60
    enable_auto_trading:    bool = False
    entry_cooldown_seconds: int  = 600
    enable_learning:        bool = True

    # AI / Signals
    use_ai:               bool  = False
    min_signal_strength:  float = 0.6

    # Notifications
    enable_telegram:   bool = False
    telegram_token:    str  = ""
    telegram_chat_id:  str  = ""

    # Confirmation / Filters
    confirmation_enabled: bool = True
    confirmation_pct: float = 1.2
    confirmation_max_minutes: int = 60
    invalidation_pct: float = 2.5
    ai_confidence_weight: float = 0.15
    min_volume_24h: float = 100000.0
    min_market_cap: float = 10_000_000.0
    min_quality: float = 0.45
    require_liquidity_data: bool = True
    blocked_risk_levels: List[str] = field(default_factory=lambda: ["High", "Extreme"])

    # Trailing / Exit
    trailing_stop_enabled: bool = True
    trailing_distance_pct: float = 1.5
    reverse_signal_exit_enabled: bool = True

    # File Paths
    trade_log_file: str = field(
        default_factory=lambda: os.path.join(APPDATA_DIR, "trade_history.json")
    )
    config_file:    str = field(default_factory=lambda: DEFAULT_CONFIG_FILE)

    # ── Alias Properties ─────────────────────────────────────────────
    @property
    def stop_loss_pct(self) -> float:
        return self.stop_loss_percent

    @stop_loss_pct.setter
    def stop_loss_pct(self, v: float) -> None:
        self.stop_loss_percent = float(v)

    @property
    def take_profit_pct(self) -> float:
        return self.take_profit_percent

    @take_profit_pct.setter
    def take_profit_pct(self, v: float) -> None:
        self.take_profit_percent = float(v)

    @property
    def max_positions(self) -> int:
        return self.max_open_positions

    @max_positions.setter
    def max_positions(self, v: int) -> None:
        self.max_open_positions = int(v)

    @property
    def max_daily_loss(self) -> float:
        return self.max_drawdown_percent

    @max_daily_loss.setter
    def max_daily_loss(self, v: float) -> None:
        self.max_drawdown_percent = float(v)

    @property
    def position_size(self) -> float:
        return self.fixed_position_quote

    @position_size.setter
    def position_size(self, v: float) -> None:
        self.fixed_position_quote = float(v)

    # ── Serialization ─────────────────────────────────────────────────
    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        # حذف فیلدهای داخلی
        for k in ("config_file",):
            d.pop(k, None)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BotConfig":
        if not data:
            return cls()

        d = dict(data)

        _ALIASES = {
            "stop_loss_pct":    "stop_loss_percent",
            "take_profit_pct":  "take_profit_percent",
            "max_positions":    "max_open_positions",
            "max_daily_loss":   "max_drawdown_percent",
            "position_size":    "fixed_position_quote",
            "trailing_stop_enabled": "trailing_stop",
        }
        for alias, real in _ALIASES.items():
            if alias in d and real not in d:
                d[real] = d.pop(alias)
            elif alias in d:
                d.pop(alias)

        valid = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in d.items() if k in valid}

        _int_fields = {
            "max_open_positions", "kline_limit", "rsi_period",
            "macd_fast", "macd_slow", "macd_signal", "bb_period",
            "stoch_k", "stoch_d", "adx_period",
            "check_interval_seconds", "entry_cooldown_seconds",
            "confirmation_max_minutes",
        }
        _float_fields = {
            "risk_per_trade", "stop_loss_percent", "take_profit_percent",
            "max_drawdown_percent", "trailing_activation_pct",
            "break_even_pct", "fixed_position_quote", "bb_std",
            "min_signal_strength",
            "confirmation_pct", "invalidation_pct", "ai_confidence_weight",
            "min_volume_24h", "min_market_cap", "min_quality",
            "trailing_distance_pct",
        }
        for k in _int_fields:
            if k in filtered:
                try:
                    filtered[k] = int(filtered[k])
                except (TypeError, ValueError):
                    pass
        for k in _float_fields:
            if k in filtered:
                try:
                    filtered[k] = float(filtered[k])
                except (TypeError, ValueError):
                    pass

        return cls(**filtered)


# ══════════════════════════════════════════════════════════════
# Load
# ══════════════════════════════════════════════════════════════

def load_config(file_path: str = DEFAULT_CONFIG_FILE) -> BotConfig:
    path = _resolve_config_path(file_path)

    if not os.path.exists(path):
        cfg = BotConfig()
        cfg.config_file = path
        return cfg

    with _CONFIG_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}

            enc_key = get_encryption_key()

            if "api_key_encrypted" in data:
                data["api_key"] = _decrypt_text(data.pop("api_key_encrypted"), enc_key)
            if "api_secret_encrypted" in data:
                data["api_secret"] = _decrypt_text(data.pop("api_secret_encrypted"), enc_key)

            cfg = BotConfig.from_dict(data)
            cfg.config_file = path
            logger.debug("Bot config loaded from %s", path)
            return cfg

        except json.JSONDecodeError as e:
            logger.error("Bot config JSON parse error (%s): %s — using defaults.", path, e)
            return BotConfig()
        except Exception as e:
            logger.error("Error loading bot config (%s): %s — using defaults.", path, e)
            return BotConfig()


# ══════════════════════════════════════════════════════════════
# Save — اتمیک با فایل موقت یکتا
# ══════════════════════════════════════════════════════════════

def _atomic_replace(src: str, dst: str) -> None:
    last_exc: Optional[Exception] = None
    for attempt in range(_REPLACE_RETRY):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if attempt < _REPLACE_RETRY - 1:
                time.sleep(_REPLACE_DELAY * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def save_config(config: BotConfig, file_path: str = DEFAULT_CONFIG_FILE) -> bool:
    cfg = config or BotConfig()
    path = _resolve_config_path(file_path)

    with _CONFIG_LOCK:
        try:
            dir_path = os.path.dirname(path)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)

            data = cfg.to_dict()

            # رمزنگاری API Keys
            enc_key = get_encryption_key()
            if data.get("api_key"):
                data["api_key_encrypted"] = _encrypt_text(data.pop("api_key"), enc_key)
            if data.get("api_secret"):
                data["api_secret_encrypted"] = _encrypt_text(data.pop("api_secret"), enc_key)

            # فایل موقت یکتا
            tmp_name = f"{path}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp"

            with open(tmp_name, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())

            _atomic_replace(tmp_name, path)
            logger.debug("Bot config saved to %s", path)
            return True

        except Exception as e:
            logger.error("Error saving bot config (%s): %s", path, e)
            try:
                if "tmp_name" in dir() and os.path.exists(tmp_name):
                    os.remove(tmp_name)
            except OSError:
                pass
            return False


# ══════════════════════════════════════════════════════════════
# Validate
# ══════════════════════════════════════════════════════════════

def validate_config(config: BotConfig) -> List[str]:
    errors: List[str] = []
    c = config or BotConfig()

    exchange = (c.exchange or "").strip().lower()

    if exchange == "simulator":
        pass
    elif not exchange:
        errors.append("Exchange name is required.")
    else:
        has_keys = bool(c.api_key and c.api_secret)
        if not has_keys:
            logger.warning(
                "No API keys for exchange '%s'. Bot will run in simulator mode.", exchange
            )

    if not (0 < c.risk_per_trade <= 100):
        errors.append("risk_per_trade must be between 0 and 100.")
    if c.max_open_positions < 1:
        errors.append("max_open_positions must be >= 1.")
    if c.stop_loss_percent <= 0:
        errors.append("stop_loss_percent must be > 0.")
    if c.take_profit_percent <= 0:
        errors.append("take_profit_percent must be > 0.")
    if c.max_drawdown_percent <= 0:
        errors.append("max_drawdown_percent must be > 0.")

    return errors