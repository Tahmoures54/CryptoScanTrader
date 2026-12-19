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
import math
import re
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
    max_open_orders:       int   = 3
    stop_loss_percent:     float = 2.0
    take_profit_percent:   float = 5.0
    max_drawdown_percent:  float = 10.0
    max_order_quote:       float = 50.0
    max_total_exposure_quote: float = 150.0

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
            "max_open_positions", "max_open_orders", "kline_limit", "rsi_period",
            "macd_fast", "macd_slow", "macd_signal", "bb_period",
            "stoch_k", "stoch_d", "adx_period",
            "check_interval_seconds", "entry_cooldown_seconds",
            "confirmation_max_minutes",
        }
        _float_fields = {
            "risk_per_trade", "stop_loss_percent", "take_profit_percent",
            "max_drawdown_percent", "max_order_quote", "max_total_exposure_quote",
            "trailing_activation_pct",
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

# ══════════════════════════════════════════════════════════════
# Exchange credentials from the environment
# ══════════════════════════════════════════════════════════════
#
# When these variables are set they override the API key/secret stored in the
# config file, and keys supplied this way are never written to disk by
# save_config. This lets an operator keep exchange secrets out of the app data
# directory (for example in a process-level secret store).

ENV_API_KEY = "CRYPTOSCAN_EXCHANGE_API_KEY"
ENV_API_SECRET = "CRYPTOSCAN_EXCHANGE_API_SECRET"


def _env_credentials() -> Dict[str, str]:
    """Return credential fields supplied through the environment (may be empty)."""
    creds: Dict[str, str] = {}
    key = os.environ.get(ENV_API_KEY, "").strip()
    secret = os.environ.get(ENV_API_SECRET, "").strip()
    if key:
        creds["api_key"] = key
    if secret:
        creds["api_secret"] = secret
    return creds


def _apply_env_credentials(cfg: BotConfig) -> BotConfig:
    for field_name, value in _env_credentials().items():
        setattr(cfg, field_name, value)
    return cfg


def load_config(file_path: str = DEFAULT_CONFIG_FILE) -> BotConfig:
    path = _resolve_config_path(file_path)

    if not os.path.exists(path):
        cfg = BotConfig()
        cfg.config_file = path
        return _apply_env_credentials(cfg)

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
            _apply_env_credentials(cfg)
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


def _existing_encrypted_fields(path: str, env_fields: Dict[str, str]) -> Dict[str, Any]:
    """Return the already-stored encrypted entries for fields supplied by the environment."""
    wanted = {f"{name}_encrypted" for name in env_fields}
    try:
        with open(path, "r", encoding="utf-8") as f:
            existing = json.load(f) or {}
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return {k: existing[k] for k in wanted if k in existing}


def save_config(config: BotConfig, file_path: str = DEFAULT_CONFIG_FILE) -> bool:
    cfg = config or BotConfig()
    path = _resolve_config_path(file_path)

    with _CONFIG_LOCK:
        try:
            dir_path = os.path.dirname(path)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)

            data = cfg.to_dict()
            env_fields = _env_credentials()

            # رمزنگاری API Keys
            enc_key = get_encryption_key()
            for field_name in ("api_key", "api_secret"):
                if field_name in env_fields:
                    # Environment-supplied credentials are never persisted.
                    # Keep whatever encrypted value the file already holds.
                    data.pop(field_name, None)
                    continue
                if data.get(field_name):
                    data[f"{field_name}_encrypted"] = _encrypt_text(
                        data.pop(field_name), enc_key
                    )
            if env_fields:
                data.update(_existing_encrypted_fields(path, env_fields))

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
    """Validate all execution and risk settings before exchange initialization.

    Only paper trading and Binance Spot Testnet are supported. Production
    exchange execution and Futures remain disabled.
    """
    errors: List[str] = []
    c = config if config is not None else BotConfig()

    def value(name: str, default: Any = None) -> Any:
        return getattr(c, name, default)

    def finite_number(name: str, minimum: float, maximum: Optional[float] = None) -> None:
        raw = value(name)
        if isinstance(raw, bool):
            errors.append(f"{name} must be a finite number.")
            return
        try:
            number = float(raw)
        except (TypeError, ValueError, OverflowError):
            errors.append(f"{name} must be a finite number.")
            return
        if not math.isfinite(number):
            errors.append(f"{name} must be a finite number.")
        elif number < minimum or (maximum is not None and number > maximum):
            if maximum is None:
                errors.append(f"{name} must be >= {minimum}.")
            else:
                errors.append(f"{name} must be between {minimum} and {maximum}.")

    raw_exchange = value("exchange", "simulator")
    if not isinstance(raw_exchange, str) or not raw_exchange.strip():
        exchange = ""
        errors.append("Exchange name is required.")
    else:
        exchange = raw_exchange.strip().lower()

    testnet = value("testnet", False)
    futures = value("futures", False)
    if not isinstance(testnet, bool):
        errors.append("testnet must be a boolean.")
    if not isinstance(futures, bool):
        errors.append("futures must be a boolean.")
    elif futures:
        errors.append("Futures trading is disabled; Spot only.")

    api_key = value("api_key", "")
    api_secret = value("api_secret", "")
    if not isinstance(api_key, str) or not isinstance(api_secret, str):
        errors.append("Exchange API credentials must be strings.")
    else:
        api_key = api_key.strip()
        api_secret = api_secret.strip()

    if exchange == "simulator":
        if testnet is True:
            errors.append("Simulator mode cannot be combined with testnet.")
    elif exchange == "binance":
        if testnet is not True:
            errors.append(
                "Live trading is disabled: durable position recovery, "
                "exchange-side stop protection, and exchange reconciliation "
                "are not yet implemented. Use the simulator or Binance Spot Testnet."
            )
        if not api_key or not api_secret:
            errors.append(
                "Both Binance API key and API secret are required for Spot Testnet; "
                "simulator fallback is not permitted."
            )
    elif exchange:
        errors.append(
            f"Unsupported exchange '{exchange}'. Use simulator or Binance Spot Testnet."
        )

    quote = value("quote_currency", "USDT")
    if not isinstance(quote, str) or not re.fullmatch(r"[A-Za-z0-9]{2,12}", quote.strip()):
        errors.append("quote_currency must be a valid 2-12 character currency code.")

    pairs = value("trading_pairs", ["BTCUSDT", "ETHUSDT"])
    if not isinstance(pairs, (list, tuple)) or not pairs:
        errors.append("trading_pairs must contain at least one market symbol.")
    else:
        seen = set()
        for pair in pairs:
            if not isinstance(pair, str) or not re.fullmatch(
                r"[A-Za-z0-9]{2,20}/?[A-Za-z0-9]{2,20}", pair.strip()
            ):
                errors.append("Every trading pair must be a valid symbol such as BTCUSDT or BTC/USDT.")
                break
            normalized = pair.strip().upper().replace("/", "")
            if normalized in seen:
                errors.append("trading_pairs must not contain duplicate markets.")
                break
            seen.add(normalized)

    finite_number("risk_per_trade", 0.01, 5.0)
    finite_number("stop_loss_percent", 0.01, 50.0)
    finite_number("take_profit_percent", 0.01, 500.0)
    finite_number("max_drawdown_percent", 0.01, 100.0)
    finite_number("max_order_quote", 1.0, 1_000_000.0)
    finite_number("max_total_exposure_quote", 1.0, 10_000_000.0)
    finite_number("fixed_position_quote", 0.01, 1_000_000.0)
    finite_number("min_signal_strength", 0.0, 1.0)

    integer_limits = {
        "max_open_positions": (1, 20),
        "max_open_orders": (2, 20),
        "kline_limit": (50, 1000),
        "check_interval_seconds": (5, 3600),
        "entry_cooldown_seconds": (0, 86400),
    }
    for name, (minimum, maximum) in integer_limits.items():
        raw = value(name)
        if isinstance(raw, bool) or not isinstance(raw, int):
            errors.append(f"{name} must be an integer.")
        elif not minimum <= raw <= maximum:
            errors.append(f"{name} must be between {minimum} and {maximum}.")

    interval = value("candle_interval", "15m")
    supported_intervals = {
        "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h",
        "6h", "8h", "12h", "1d", "3d", "1w", "1M",
    }
    if not isinstance(interval, str) or interval not in supported_intervals:
        errors.append("candle_interval is not a supported market interval.")

    return errors
