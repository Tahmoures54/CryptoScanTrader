# signal_tracker.py
"""
SignalTracker v4.5.1 — Spot (long-only) paper/live trade manager.

v4.5.1 Changes:
  - FIXED: TP now strictly honors config_tp as HARD CAP (was overridden by SL×1.5 floor).
  - FIXED: SL formula — atr_sl uses 1×ATR (was 1.5×) for tighter stops.
  - FIXED: R:R floor applied BEFORE config cap (correct order).

v4.5.0 Original Fixes:
  - FIXED: atr_tp was calculated but never used in dynamic_tp formula.
  - FIXED: pnl_pct now reports NET PnL (entry+exit fees included).
  - IMPROVED: Breakeven defaults to 1.8R (was 1.0R) — no premature BE exits.
  - IMPROVED: Trailing stop default 2.5×ATR (was 1.6) — wider, less chop.
  - IMPROVED: Reverse-signal exit disabled in choppy markets (low ADX).
  - IMPROVED: Learner labels use net pnl_amount (was gross pnl_pct).
  - IMPROVED: Cooldowns rebalanced (45→60 after win, 180→90 after loss).
  - IMPROVED: max_hold 2880→7200, time_stop progress 0.5→0.8.
  - IMPROVED: max_drawdown 8→15 with halt toggle smarter.
  - NEW: Net PnL tracking via pnl_pct_net column.
"""
from __future__ import annotations
import csv
import json
import logging
import os
import sqlite3
import shutil
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import pandas as pd
from learning.learner import TradeLearner
from core.utils import safe_float, is_valid_number
from core.config import APPDATA_DIR, ensure_appdata_dir

# برای fallback کیفیت
try:
    from analysis.signals import _compute_quality
except Exception:
    _compute_quality = None

logger = logging.getLogger(__name__)
_DATA_DIR = Path(ensure_appdata_dir())
_LEGACY_DATA_DIR = Path(__file__).resolve().parent / "data"
_DB_PATH = str(_DATA_DIR / "signal_log.db")
_CONFIG_PATH = str(_DATA_DIR / "bot_config.json")
_TS_FMT = "%Y-%m-%d %H:%M:%S"

_LONG_SIGNALS = ("Strong Buy", "Buy Signal")
_EXIT_SIGNALS = ("Sell Signal", "Strong Sell")
_ALL_SIGNALS = _LONG_SIGNALS + _EXIT_SIGNALS


class SignalTracker:
    # ══════════════════════════════════════════════════════════════════
    #  CONSTRUCTION
    # ══════════════════════════════════════════════════════════════════
    def __init__(self, learner=None, max_open_trades=3, min_volume_24h=100_000.0,
                 min_market_cap=10_000_000.0, account_balance=1_000.0,
                 risk_per_trade_pct=2.0, db_filename=None):
        self.db_path = (
            str(Path(APPDATA_DIR) / db_filename) if db_filename else _DB_PATH
        )
        self._migrate_legacy_storage()
        self._lock = threading.Lock()
        self.learner = learner or TradeLearner()
        self.last_signal_decisions: Dict[str, str] = {}
        # ── capital ────────────────────────────────────────────────────
        self.account_balance = float(account_balance)
        self.initial_balance = float(account_balance)
        self.cash = float(account_balance)
        self.peak_equity = float(account_balance)
        self.trading_halted = False
        self.halt_reason = ""
        self.auto_trading_enabled = False
        self.risk_per_trade_pct = float(risk_per_trade_pct)
        self.position_size_mode = "risk_percent"
        self.fixed_position_quote = 50.0
        self._custom_tp = self._custom_sl = None
        # ── universe filters ──────────────────────────────────────────
        self.max_open_trades = int(max_open_trades)
        self.min_volume_24h = float(min_volume_24h)
        self.min_market_cap = float(min_market_cap)
        self.require_liquidity_data = True
        self.blocked_risk_levels = ("High", "Extreme")
        self.min_quality = 0.5
        # ── confirmation ──────────────────────────────────────────────
        self.confirmation_enabled = True
        self.base_confirmation_pct = 0.5
        self.base_invalidation_pct = 2.5
        self.confirmation_max_minutes = 30
        self.max_chase_pct = 2.0
        self.max_chase_atr_mult = 1.2
        # ── exposure limits ───────────────────────────────────────────
        self.max_position_pct = 15.0
        self.max_total_exposure_pct = 60.0
        self.min_notional_quote = 10.0
        self.max_new_entries_per_cycle = 2
        # ── exits ─────────────────────────────────────────────────────
        self.min_reward_risk = 2.0
        self.breakeven_at_r = 1.8              # ✅ v4.5: 1.0 → 1.8 (جلوگیری از BE زودرس)
        self.trail_atr_mult = 2.5              # ✅ v4.5: 1.6 → 2.5 (تریل نرم‌تر)
        self.max_hold_minutes = 7200           # ✅ v4.5: 2880 → 7200 (5 روز)
        self.time_stop_min_progress_r = 0.8    # ✅ v4.5: 0.5 → 0.8
        self.reverse_signal_exit_min_adx = 25.0  # ✅ v4.5: فقط در بازار رونددار
        # ── drawdown guard ────────────────────────────────────────────
        self.max_drawdown_percent = 15.0       # ✅ v4.5: 8 → 15
        self.halt_on_max_drawdown = True
        # ── cooldown ──────────────────────────────────────────────────
        self.cooldown_after_loss_min = 90       # ✅ v4.5: 180 → 90 (تقارن‌تر)
        self.cooldown_after_win_min = 60        # ✅ v4.5: 45 → 60
        self.cooldown_after_chase_min = 15
        self.cooldown_after_invalidation_min = 10
        # ── market regime flags (per cycle) ──────────────────────────
        self._bearish_cycle = False
        self._block_new_entries = False
        self._choppy_cycle = False              # ✅ v4.5: برای غیرفعال‌کردن reverse-exit

        self._load_config()
        self._validate_config_ranges()
        self._init_db()
        self._load_state()

    def _migrate_legacy_storage(self) -> None:
        """Move pre-AppData config and SQLite data without overwriting user files."""
        target_db = Path(self.db_path)
        target_config = Path(_CONFIG_PATH)
        legacy_db = _LEGACY_DATA_DIR / "signal_log.db"
        legacy_config = _LEGACY_DATA_DIR / "bot_config.json"
        try:
            target_db.parent.mkdir(parents=True, exist_ok=True)
            target_config.parent.mkdir(parents=True, exist_ok=True)
            if not target_config.exists() and legacy_config.is_file():
                shutil.copy2(legacy_config, target_config)
                logger.info("Migrated legacy bot config to %s", target_config)
            if not target_db.exists() and legacy_db.is_file():
                with sqlite3.connect(str(legacy_db)) as source:
                    with sqlite3.connect(str(target_db)) as destination:
                        source.backup(destination)
                logger.info("Migrated legacy trade database to %s", target_db)
        except (OSError, sqlite3.Error) as exc:
            logger.error("Legacy data migration failed: %s", exc)
            raise RuntimeError(
                "Could not safely migrate existing trading data. "
                "The old files were left untouched; trading initialization aborted."
            ) from exc

    def _load_config(self) -> None:
        """Read bot_config.json with safer error handling."""
        if not os.path.exists(_CONFIG_PATH):
            return
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (json.JSONDecodeError, OSError, ValueError) as e:
            logger.warning("Config load error: %s", e)
            return

        def _num(keys, current, cast=float):
            for k in keys if isinstance(keys, (list, tuple)) else (keys,):
                if k in cfg:
                    try:
                        return cast(cfg[k])
                    except (TypeError, ValueError):
                        logger.warning("Config '%s' is not a %s", k, cast.__name__)
            return current

        def _flag(keys, current):
            for k in keys if isinstance(keys, (list, tuple)) else (keys,):
                if k in cfg:
                    return bool(cfg[k])
            return current

        self.max_open_trades = _num("max_open_positions", self.max_open_trades, int)
        self.min_volume_24h = _num("min_volume_24h", self.min_volume_24h)
        self.min_market_cap = _num("min_market_cap", self.min_market_cap)
        self.require_liquidity_data = _flag("require_liquidity_data", self.require_liquidity_data)

        min_q = _num("min_quality", self.min_quality)
        if min_q > 0:
            self.min_quality = min_q
        else:
            logger.warning("Invalid min_quality=%.2f in config. Keeping default %.2f.", min_q, self.min_quality)

        self.confirmation_enabled = _flag("confirmation_enabled", self.confirmation_enabled)
        self.base_confirmation_pct = _num("confirmation_pct", self.base_confirmation_pct)
        self.base_invalidation_pct = _num("invalidation_pct", self.base_invalidation_pct)
        self.confirmation_max_minutes = _num("confirmation_max_minutes", self.confirmation_max_minutes, int)

        chase_cfg = _num("max_chase_pct", self.max_chase_pct)
        if chase_cfg > 3.0:
            logger.warning("max_chase_pct=%.2f is too high, using 3.0.", chase_cfg)
            self.max_chase_pct = 3.0
        else:
            self.max_chase_pct = chase_cfg

        self.max_chase_atr_mult = _num("max_chase_atr_mult", self.max_chase_atr_mult)
        balance = _num("account_balance", self.account_balance)
        if balance != self.account_balance:
            self.account_balance = balance
            self.initial_balance = balance
            self.cash = balance
            self.peak_equity = balance
        self.risk_per_trade_pct = _num(("risk_per_trade_pct", "risk_per_trade"), self.risk_per_trade_pct)
        self.position_size_mode = str(cfg.get("position_size_mode", self.position_size_mode)).lower()
        self.fixed_position_quote = _num(("fixed_position_quote", "position_size"), self.fixed_position_quote)
        self.max_position_pct = _num("max_position_pct", self.max_position_pct)
        self.max_total_exposure_pct = _num("max_total_exposure_pct", self.max_total_exposure_pct)
        self.min_notional_quote = _num("min_notional_quote", self.min_notional_quote)
        self.max_new_entries_per_cycle = _num("max_new_entries_per_cycle", self.max_new_entries_per_cycle, int)
        self.min_reward_risk = _num("min_reward_risk", self.min_reward_risk)
        self.breakeven_at_r = _num("breakeven_at_r", self.breakeven_at_r)
        self.trail_atr_mult = _num("trail_atr_mult", self.trail_atr_mult)
        self.max_hold_minutes = _num("max_hold_minutes", self.max_hold_minutes, int)
        self.time_stop_min_progress_r = _num("time_stop_min_progress_r", self.time_stop_min_progress_r)
        self.reverse_signal_exit_min_adx = _num("reverse_signal_exit_min_adx", self.reverse_signal_exit_min_adx)
        self.max_drawdown_percent = _num("max_drawdown_percent", self.max_drawdown_percent)
        self.halt_on_max_drawdown = _flag("halt_on_max_drawdown", self.halt_on_max_drawdown)
        self.cooldown_after_loss_min = _num("cooldown_after_loss_min", self.cooldown_after_loss_min, int)
        self.cooldown_after_win_min = _num("cooldown_after_win_min", self.cooldown_after_win_min, int)
        self.cooldown_after_chase_min = _num("cooldown_after_chase_min", self.cooldown_after_chase_min, int)
        self.cooldown_after_invalidation_min = _num("cooldown_after_invalidation_min", self.cooldown_after_invalidation_min, int)
        self.auto_trading_enabled = _flag(("enable_auto_trading", "auto_trading"), self.auto_trading_enabled)

        if "blocked_risk_levels" in cfg:
            levels = cfg["blocked_risk_levels"]
            if isinstance(levels, list):
                self.blocked_risk_levels = tuple(str(x).title() for x in levels)

    def _validate_config_ranges(self) -> None:
        """اعتبارسنجی بازه‌ها و اصلاح امن مقادیر خارج از محدوده."""
        if self.max_open_trades < 1:
            logger.warning("max_open_trades=%d -> 1", self.max_open_trades)
            self.max_open_trades = 1
        if self.risk_per_trade_pct <= 0 or self.risk_per_trade_pct > 10:
            logger.warning("risk_per_trade_pct=%.2f out of range -> 2.0", self.risk_per_trade_pct)
            self.risk_per_trade_pct = 2.0
        if not (0.0 <= self.min_quality <= 1.0):
            logger.warning("min_quality=%.2f out of [0,1] -> 0.5", self.min_quality)
            self.min_quality = 0.5
        if self.min_reward_risk < 1.5:
            logger.warning("min_reward_risk=%.2f < 1.5 -> 2.0", self.min_reward_risk)
            self.min_reward_risk = 2.0
        if self.max_drawdown_percent <= 0 or self.max_drawdown_percent > 50:
            logger.warning("max_drawdown_percent=%.2f out of range -> 15.0", self.max_drawdown_percent)
            self.max_drawdown_percent = 15.0
        if self.max_position_pct <= 0 or self.max_position_pct > 100:
            self.max_position_pct = 15.0
        if self.max_total_exposure_pct < self.max_position_pct:
            self.max_total_exposure_pct = min(self.max_position_pct * 4, 100.0)
        if self.confirmation_max_minutes < 5:
            self.confirmation_max_minutes = 5
        if self.max_new_entries_per_cycle < 1:
            self.max_new_entries_per_cycle = 1
        if self.max_chase_pct <= self.base_confirmation_pct:
            self.max_chase_pct = self.base_confirmation_pct + 0.5
        # ✅ v4.5: breakeven باید حداقل 1.5 باشد
        if self.breakeven_at_r < 1.5:
            logger.warning("breakeven_at_r=%.2f too low -> 1.5 (prevents premature BE exits)", self.breakeven_at_r)
            self.breakeven_at_r = 1.5
        # ✅ v4.5: trail_atr_mult باید حداقل 2.0 باشد
        if self.trail_atr_mult < 2.0:
            logger.warning("trail_atr_mult=%.2f too tight -> 2.0", self.trail_atr_mult)
            self.trail_atr_mult = 2.0

    # ══════════════════════════════════════════════════════════════════
    #  HELPERS
    # ══════════════════════════════════════════════════════════════════
    @staticmethod
    def _safe_float_or_zero(value) -> float:
        return safe_float(value) or 0.0

    @staticmethod
    def _get_asset_key(row: Dict[str, Any]) -> str:
        if not isinstance(row, dict):
            return ""
        for key in ("AssetKey", "asset_key", "Slug"):
            if key in row and row[key]:
                return f"cg:{row[key]}" if key == "Slug" else str(row[key])
        sym = row.get("Symbol") or row.get("symbol")
        return f"sym:{sym}" if sym else ""

    @staticmethod
    def _now() -> datetime:
        return datetime.now()

    @classmethod
    def _now_str(cls) -> str:
        return cls._now().strftime(_TS_FMT)

    @staticmethod
    def _parse_ts(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        for fmt in (_TS_FMT, "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                return datetime.strptime(str(value), fmt)
            except (ValueError, TypeError):
                continue
        logger.warning("Unparseable timestamp: %r", value)
        return None

    @staticmethod
    def _atr_pct_of(row: Dict[str, Any], default: float = 4.0) -> float:
        for key in ("ATR %", "ATR_pct", "atr_pct"):
            v = safe_float(row.get(key)) if hasattr(row, "get") else None
            if v is not None and v > 0:
                return min(max(v, 0.3), 40.0)
        atr_abs = safe_float(row.get("ATR")) if hasattr(row, "get") else None
        price = safe_float(row.get("Price")) if hasattr(row, "get") else None
        if atr_abs and price and price > 0:
            return min(max(atr_abs / price * 100.0, 0.3), 40.0)
        return default

    def _build_lookups(self, market_data: List[Dict[str, Any]]) -> Tuple[Dict[str, float], Dict[str, str]]:
        price_lookup: Dict[str, float] = {}
        signal_lookup: Dict[str, str] = {}
        for item in market_data:
            ak = self._get_asset_key(item) or item.get("asset_key")
            if ak:
                p = safe_float(item.get("Price"))
                if p and p > 0:
                    price_lookup[ak] = p
                s = str(item.get("Signal") or "").strip()
                if s:
                    signal_lookup[ak] = s
        return price_lookup, signal_lookup

    # ══════════════════════════════════════════════════════════════════
    #  RISK CONFIG
    # ══════════════════════════════════════════════════════════════════
    def _get_risk_settings(self) -> Dict[str, Any]:
        defaults = {
            "take_profit_pct": 7.0,
            "stop_loss_pct": 3.0,
            "trailing_stop_enabled": True,
            "trailing_activation_pct": 2.5,
            "trailing_distance_pct": 1.0,
            "position_size": 100.0,
            "reverse_signal_exit_enabled": True,
            "ai_confidence_weight": 0.2,
            "trading_fee_pct": 0.1,
        }
        if not os.path.exists(_CONFIG_PATH):
            return defaults
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (json.JSONDecodeError, OSError, ValueError) as e:
            logger.warning("Risk config read error: %s", e)
            return defaults

        for key in ("take_profit_pct", "take_profit_percent"):
            if key in cfg:
                defaults["take_profit_pct"] = float(cfg[key])
        for key in ("stop_loss_pct", "stop_loss_percent"):
            if key in cfg:
                defaults["stop_loss_pct"] = float(cfg[key])
        for key in ("trailing_stop", "trailing_stop_enabled"):
            if key in cfg:
                defaults["trailing_stop_enabled"] = bool(cfg[key])
        defaults["trailing_activation_pct"] = float(cfg.get("trailing_activation_pct", defaults["trailing_activation_pct"]))
        defaults["trailing_distance_pct"] = float(cfg.get("trailing_distance_pct", defaults["trailing_distance_pct"]))
        defaults["reverse_signal_exit_enabled"] = bool(cfg.get("reverse_signal_exit_enabled", True))
        defaults["ai_confidence_weight"] = float(cfg.get("ai_confidence_weight", 0.2))
        for key in ("trading_fee", "trading_fee_pct"):
            if key in cfg:
                defaults["trading_fee_pct"] = float(cfg[key])
        defaults["position_size"] = float(cfg.get("position_size", 100.0))
        return defaults

    def set_paper_trade_params(self, size=None, tp=None, sl=None, capital=None, max_open=None):
        if size is not None:
            self.fixed_position_quote = float(size)
        if tp is not None:
            self._custom_tp = float(tp)
        if sl is not None:
            self._custom_sl = float(sl)
        if capital is not None:
            delta = float(capital) - self.account_balance
            self.account_balance = float(capital)
            self.initial_balance = float(capital)
            self.cash = max(0.0, self.cash + delta)
            self.peak_equity = max(self.peak_equity, float(capital))
            self._save_state()
        if max_open is not None:
            self.max_open_trades = int(max_open)

    # ══════════════════════════════════════════════════════════════════
    #  DATABASE
    # ══════════════════════════════════════════════════════════════════
    def _get_conn(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("""CREATE TABLE IF NOT EXISTS trades (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                        entry_time TEXT NOT NULL, entry_price REAL NOT NULL,
                        entry_signal TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
                        exit_time TEXT, exit_price REAL, pnl_percent REAL,
                        exit_reason TEXT)""")
                    cur.execute("""CREATE TABLE IF NOT EXISTS pending_signals (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        pending_uid TEXT UNIQUE NOT NULL,
                        asset_key TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                        signal TEXT NOT NULL, signal_price REAL NOT NULL,
                        created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                        score REAL DEFAULT 0, row_json TEXT,
                        status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','confirmed','cancelled','expired')))""")
                    cur.execute("""CREATE TABLE IF NOT EXISTS bot_state (
                        key TEXT PRIMARY KEY, value TEXT)""")
                    cur.execute("""CREATE TABLE IF NOT EXISTS cooldowns (
                        asset_key TEXT PRIMARY KEY, until TEXT NOT NULL,
                        reason TEXT, symbol TEXT)""")
                    cur.execute("PRAGMA table_info(trades)")
                    existing = {row[1] for row in cur.fetchall()}
                    migrations = {
                        "trade_uid": "ALTER TABLE trades ADD COLUMN trade_uid TEXT",
                        "asset_key": "ALTER TABLE trades ADD COLUMN asset_key TEXT",
                        "exit_reason": "ALTER TABLE trades ADD COLUMN exit_reason TEXT",
                        "current_stop_loss": "ALTER TABLE trades ADD COLUMN current_stop_loss REAL",
                        "side": "ALTER TABLE trades ADD COLUMN side TEXT NOT NULL DEFAULT 'long'",
                        "position_size": "ALTER TABLE trades ADD COLUMN position_size REAL NOT NULL DEFAULT 100.0",
                        "pnl_amount": "ALTER TABLE trades ADD COLUMN pnl_amount REAL DEFAULT 0.0",
                        "entry_indicators": "ALTER TABLE trades ADD COLUMN entry_indicators TEXT",
                        "result": "ALTER TABLE trades ADD COLUMN result TEXT",
                        "sl_pct": "ALTER TABLE trades ADD COLUMN sl_pct REAL",
                        "tp_pct": "ALTER TABLE trades ADD COLUMN tp_pct REAL",
                        "trail_activation_pct": "ALTER TABLE trades ADD COLUMN trail_activation_pct REAL",
                        "trail_distance_pct": "ALTER TABLE trades ADD COLUMN trail_distance_pct REAL",
                        "atr_pct_entry": "ALTER TABLE trades ADD COLUMN atr_pct_entry REAL",
                        "extreme_price": "ALTER TABLE trades ADD COLUMN extreme_price REAL",
                        "notional": "ALTER TABLE trades ADD COLUMN notional REAL",
                        "fees_paid": "ALTER TABLE trades ADD COLUMN fees_paid REAL DEFAULT 0.0",
                        "entry_score": "ALTER TABLE trades ADD COLUMN entry_score REAL",
                        "entry_quality": "ALTER TABLE trades ADD COLUMN entry_quality REAL",
                        "max_hold_minutes": "ALTER TABLE trades ADD COLUMN max_hold_minutes INTEGER",
                        "be_locked": "ALTER TABLE trades ADD COLUMN be_locked INTEGER DEFAULT 0",
                        # ✅ v4.5: ذخیره‌ی pnl خالص
                        "pnl_pct_net": "ALTER TABLE trades ADD COLUMN pnl_pct_net REAL DEFAULT 0.0",
                    }
                    for col, sql in migrations.items():
                        if col not in existing:
                            try:
                                cur.execute(sql)
                            except sqlite3.Error as e:
                                logger.error("Migration %s failed: %s", col, e)
                    for ddl in (
                        "CREATE INDEX IF NOT EXISTS idx_asset_status ON trades(asset_key, status)",
                        "CREATE INDEX IF NOT EXISTS idx_status ON trades(status)",
                        "CREATE INDEX IF NOT EXISTS idx_trade_uid ON trades(trade_uid)",
                        "CREATE INDEX IF NOT EXISTS idx_pending_status ON pending_signals(status)",
                        "CREATE INDEX IF NOT EXISTS idx_pending_asset ON pending_signals(asset_key, status)",
                    ):
                        cur.execute(ddl)
                    conn.commit()
                    logger.info("SignalTracker DB ready (v4.5.1) : %s", self.db_path)
            except sqlite3.Error as e:
                logger.error("DB init error: %s", e)

    def _load_state(self) -> None:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT key, value FROM bot_state")
                    state = {k: v for k, v in cur.fetchall()}
                    if state:
                        self.initial_balance = float(state.get("initial_balance", self.initial_balance))
                        self.cash = float(state.get("cash", self.cash))
                        self.peak_equity = float(state.get("peak_equity", self.peak_equity))
                        self.trading_halted = state.get("trading_halted") == "1"
                        self.halt_reason = state.get("halt_reason", "") or ""
                    cur.execute("SELECT COALESCE(SUM(entry_price * position_size), 0) FROM trades WHERE status='open'")
                    open_notional = float(cur.fetchone()[0] or 0.0)
                    self.account_balance = self.cash + open_notional
                    if not state:
                        conn.commit()
            except sqlite3.Error as e:
                logger.error("State load error: %s", e)
                return
        self._save_state()
        if self.trading_halted:
            logger.warning("Trading is HALTED: %s", self.halt_reason)
        logger.info("State: equity=$%.2f | cash=$%.2f | peak=$%.2f | initial=$%.2f", self.account_balance, self.cash, self.peak_equity, self.initial_balance)

    def _save_state(self, cur=None) -> None:
        rows = [
            ("initial_balance", f"{self.initial_balance:.8f}"),
            ("cash", f"{self.cash:.8f}"),
            ("peak_equity", f"{self.peak_equity:.8f}"),
            ("trading_halted", "1" if self.trading_halted else "0"),
            ("halt_reason", self.halt_reason or ""),
        ]
        sql = "INSERT INTO bot_state (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        if cur is not None:
            cur.executemany(sql, rows)
            return
        try:
            with self._get_conn() as conn:
                conn.executemany(sql, rows)
                conn.commit()
        except sqlite3.Error as e:
            logger.error("State save error: %s", e)

    def resume_trading(self) -> None:
        self.trading_halted = False
        self.halt_reason = ""
        self.peak_equity = self.account_balance
        self._save_state()
        logger.info("Trading resumed. Peak equity reset to $%.2f", self.peak_equity)

    # ── cooldowns ─────────────────────────────────────────────────────
    def _set_cooldown(self, cur, asset_key: str, symbol: str, minutes: int, reason: str) -> None:
        if not asset_key or minutes <= 0:
            return
        until = (self._now() + timedelta(minutes=int(minutes))).strftime(_TS_FMT)
        cur.execute(
            "INSERT INTO cooldowns (asset_key, until, reason, symbol) VALUES (?,?,?,?) "
            "ON CONFLICT(asset_key) DO UPDATE SET until=excluded.until, reason=excluded.reason, symbol=excluded.symbol",
            (asset_key, until, reason, symbol))
        logger.info("COOLDOWN %s for %d min (%s)", symbol, minutes, reason)

    def _active_cooldowns(self, cur) -> Dict[str, str]:
        now_s = self._now_str()
        cur.execute("DELETE FROM cooldowns WHERE until <= ?", (now_s,))
        cur.execute("SELECT asset_key, until FROM cooldowns WHERE until > ?", (now_s,))
        return {k: u for k, u in cur.fetchall()}

    # ══════════════════════════════════════════════════════════════════
    #  SETUP SIZING  (per-trade risk parameters)
    # ══════════════════════════════════════════════════════════════════
    def _get_dynamic_params(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """
        ✅ v4.5.1: محاسبه‌ی دقیق SL و TP با رعایت HARD CAP بر config.
        
        نکات کلیدی:
          - SL از max(structural_sl, atr_sl) یا config_sl انتخاب می‌شود
          - SL نهایاً بین config_sl و config_sl*2 کپ می‌شود
          - TP حتماً <= config_tp (هارد کپ، غیرقابل نقض)
          - R:R floor قبل از کپ اعمال می‌شود
          - اگر R:R زیر min_reward_risk شد، فقط warning لاگ می‌شود
        """
        atr_pct = self._atr_pct_of(row)
        adx = safe_float(row.get("ADX")) or 20.0
        risk_settings = self._get_risk_settings()
        entry_price = safe_float(row.get("Price")) or 0.0

        # ── Confirmation ─────────────────────────────────────────────
        if not self.confirmation_enabled:
            dynamic_conf = 0.0
        else:
            raw_conf = 0.8 if adx > 30 else (1.2 if adx > 20 else 1.8)
            dynamic_conf = max(raw_conf, self.base_confirmation_pct)
            dynamic_conf = max(dynamic_conf, atr_pct * 0.25)

        max_conf_allowed = max(self.max_chase_pct - 0.5, 0.5)
        if dynamic_conf > max_conf_allowed:
            logger.debug("Dynamic confirmation %.2f%% capped to %.2f%% to maintain chase window", dynamic_conf, max_conf_allowed)
            dynamic_conf = max_conf_allowed

        # ── Stop Loss — ATR-aware but bounded by config ─────────────
        if self._custom_sl is not None:
            dynamic_sl = float(self._custom_sl)
        else:
            config_sl = float(risk_settings.get("stop_loss_pct", 3.0))
            # ✅ v4.5.1: atr_sl با 1×ATR (قبلاً 1.5× بود که بیش از حد باز بود)
            atr_sl = atr_pct * 1.0
            bb_lower = row.get("BB Lower")
            structural_sl = None
            if entry_price > 0 and is_valid_number(bb_lower):
                bl = float(bb_lower)
                if 0 < bl < entry_price:
                    structural_sl = ((entry_price - bl * 0.995) / entry_price) * 100.0
            # ترجیح: structural > ATR
            base_sl = structural_sl if structural_sl is not None else atr_sl
            # ✅ کپ: config_sl × 2 (حداکثر)، فلور: config_sl (حداقل)
            dynamic_sl = min(max(base_sl, config_sl), config_sl * 2.0, 12.0)

        # ── Take Profit — HARD CAP at config_tp (USER INTENT IS LAW) ─
        if self._custom_tp is not None:
            dynamic_tp = float(self._custom_tp)
        else:
            config_tp = float(risk_settings.get("take_profit_pct", 7.0))
            # atr_tp کپ شده بر config_tp از ابتدا
            atr_tp = min(atr_pct * 3.0, config_tp)
            # ✅ R:R floor قبل از کپ نهایی
            rr_floor = dynamic_sl * self.min_reward_risk
            # انتخاب max(atr_tp, rr_floor)
            dynamic_tp = max(atr_tp, rr_floor)
            # ✅ HARD CAP نهایی بر config_tp (این آخرین عملیات است)
            dynamic_tp = min(dynamic_tp, config_tp)
            # ✅ اگر R:R نقض شد، فقط warning (بدون نقض کپ)
            actual_rr = dynamic_tp / dynamic_sl if dynamic_sl > 0 else 0.0
            if actual_rr < self.min_reward_risk:
                logger.warning(
                    "R:R=%.2f < min_reward_risk=%.2f due to config_tp=%.2f cap (SL=%.2f%%). "
                    "Consider raising config_tp to >= %.2f%% to restore R:R=%.2f.",
                    actual_rr, self.min_reward_risk, config_tp, dynamic_sl,
                    dynamic_sl * self.min_reward_risk, self.min_reward_risk
                )

        # ── Trailing — wider for less chop exits ────────────────────
        trail_dist = min(max(atr_pct * self.trail_atr_mult, dynamic_sl * 0.8), 15.0)
        trail_act  = max(dynamic_sl * 1.5, atr_pct * 1.5)
        position_size = self._position_size_for(entry_price, dynamic_sl)
        dynamic_inval = max(self.base_invalidation_pct, atr_pct * 0.5)

        return {
            "confirmation_pct":     round(dynamic_conf, 4),
            "stop_loss_pct":        round(dynamic_sl, 4),
            "take_profit_pct":      round(dynamic_tp, 4),
            "trail_activation_pct": round(trail_act, 4),
            "trail_distance_pct":   round(trail_dist, 4),
            "position_size":        position_size,
            "invalidation_pct":     round(dynamic_inval, 4),
            "atr_pct":              round(atr_pct, 4),
            "adx":                  adx,
            "reward_risk":          round(dynamic_tp / dynamic_sl, 2) if dynamic_sl > 0 else 0.0,
        }

    def _position_size_for(self, entry_price: float, sl_pct: float) -> float:
        if entry_price <= 0:
            return 0.0
        equity = max(self.account_balance, 0.0)
        if self.position_size_mode == "fixed":
            notional = float(self.fixed_position_quote)
        else:
            risk_amount = equity * (self.risk_per_trade_pct / 100.0)
            notional = (risk_amount / (sl_pct / 100.0)) if sl_pct > 0 else 0.0
        notional = min(notional, equity * (self.max_position_pct / 100.0))
        notional = min(notional, max(self.cash, 0.0))
        if notional < self.min_notional_quote:
            return 0.0
        return round(notional / entry_price, 8)

    def _open_exposure(self, cur) -> float:
        cur.execute("SELECT COALESCE(SUM(entry_price * position_size), 0) FROM trades WHERE status='open'")
        return float(cur.fetchone()[0] or 0.0)

    def _refresh_equity(self, cur, price_lookup: Dict[str, float]) -> None:
        """از قیمت‌های فعلی برای محاسبه‌ی equity واقعی و peak استفاده کن."""
        if not price_lookup:
            real_equity = self.cash + self._open_exposure(cur)
        else:
            real_equity = self._compute_real_equity(cur, price_lookup)
        self.account_balance = real_equity
        if real_equity > self.peak_equity:
            self.peak_equity = real_equity

    # ══════════════════════════════════════════════════════════════════
    #  TRADE EVALUATION
    # ══════════════════════════════════════════════════════════════════
    @staticmethod
    def _encode_signal(s: str) -> float:
        return {"Strong Buy": 1.0, "Buy Signal": 0.5, "Sell Signal": -0.5, "Strong Sell": -1.0}.get(s, 0.0)

    @staticmethod
    def _encode_trend(t: str) -> float:
        return 1.0 if t == "up" else -1.0

    def _build_indicators_dict(self, row, sig, side) -> Dict[str, float]:
        """Build a learner feature snapshot with consistent units and semantics.

        The old implementation stored ``Volume Change 24h (%)`` as
        ``volume_ratio`` and stored only ``trend_encoded``.  The learner, however,
        interprets ``volume_ratio`` as a relative-volume ratio and looks for a
        textual trend.  That mismatch made many real trades look like
        ``low_volume`` / ``trend=None`` during learning.  Store both the raw
        aliases and the normalized values so old learner code remains compatible.
        """
        change_24h = safe_float(row.get("24h Change (%)"))
        trend = "up" if (change_24h or 0.0) > 0 else "down"

        relative_volume = None
        for key in ("Relative_Volume", "Relative Volume", "RelativeVolume", "volume_ratio", "Volume Ratio"):
            value = safe_float(row.get(key))
            if value is not None:
                relative_volume = value
                break
        if relative_volume is None:
            # Do not pretend a missing feature is zero.  1.0 is neutral only
            # when an explicit volume series is unavailable.
            relative_volume = 1.0

        bb_width_pct = safe_float(row.get("BB Width %") or row.get("BB Width"))
        bb_width_ratio = (bb_width_pct / 100.0) if bb_width_pct is not None else None

        rsi = safe_float(row.get("RSI"))
        macd_hist = safe_float(row.get("MACD_Histogram") or row.get("MACD Histogram"))
        adx = safe_float(row.get("ADX"))
        quality = safe_float(row.get("Quality"))

        return {
            "RSI": rsi,
            "rsi": rsi,
            "signal_encoded": self._encode_signal(sig),
            "trend": trend,
            "trend_encoded": self._encode_trend(trend),
            "MACD_Histogram": macd_hist,
            "macd_histogram": macd_hist,
            "volume_ratio": relative_volume,
            "RelativeVolume": relative_volume,
            "ADX": adx,
            "adx": adx,
            # Learner compares bb_width to 0.02, so store the ratio (not percent).
            "bb_width": bb_width_ratio,
            "BB Width %": bb_width_pct,
            "atr_pct": self._atr_pct_of(row),
            "quality": quality,
            "Quality": quality,
        }

    @staticmethod
    def _compute_net_pnl_pct(side: str, entry: float, price: float, fee_pct: float) -> float:
        """
        ✅ v4.5: محاسبه‌ی pnl خالص شامل کارمزد ورود و خروج.
        - کارمزد ورود: notional_in × fee%
        - کارمزد خروج: notional_out × fee%
        - pnl_pct (نسبت به notional ورود): gross_pct - fee%(1 + price/entry)
        """
        if entry <= 0:
            return 0.0
        is_short = side == "short"
        sign = -1.0 if is_short else 1.0
        gross_pct = sign * (price - entry) / entry * 100.0
        # ورود+خروج به‌عنوان درصد از notional ورود
        fees_pct = fee_pct * (1.0 + price / entry)
        return gross_pct - fees_pct

    @staticmethod
    def _evaluate_trade(
        side: str,
        entry: float,
        cur_price: float,
        stop: Optional[float],
        extreme: Optional[float],
        signal: str,
        params: Dict[str, Any],
        size: float,
        entry_time: Optional[datetime] = None,
        be_locked: bool = False,
        now: Optional[datetime] = None,
        current_adx: float = 20.0,
        choppy_market: bool = False,
    ) -> Dict[str, Any]:
        side = (side or "long").lower()
        fee_pct = float(params.get("trading_fee_pct", 0.1))
        res: Dict[str, Any] = {
            "should_close": False, "exit_price": None, "exit_reason": None,
            "pnl_pct": 0.0, "pnl_pct_net": 0.0, "pnl_amount": 0.0, "new_sl": stop,
            "current_pnl_pct": 0.0, "current_pnl_pct_net": 0.0,
            "new_extreme": extreme, "be_locked": be_locked,
            "fees": 0.0, "exit_fee": 0.0
        }
        if entry <= 0 or cur_price <= 0:
            return res

        is_short = side == "short"
        sign = -1.0 if is_short else 1.0
        # ✅ pnl ناخالص (نمایشی) و خالص (واقعی)
        gross_pnl_pct = sign * (cur_price - entry) / entry * 100.0
        net_pnl_pct = SignalTracker._compute_net_pnl_pct(side, entry, cur_price, fee_pct)
        res["current_pnl_pct"] = round(gross_pnl_pct, 6)
        res["current_pnl_pct_net"] = round(net_pnl_pct, 6)

        sl_pct = float(params.get("stop_loss_pct", 3.0) or 3.0)
        tp_pct = float(params.get("take_profit_pct", 7.0) or 7.0)
        trail_on = bool(params.get("trailing_stop_enabled", True))
        trail_act = float(params.get("trail_activation_pct", params.get("trailing_activation_pct", 2.5)) or 2.5)
        trail_dist = float(params.get("trail_distance_pct", params.get("trailing_distance_pct", 1.0)) or 1.0)

        if extreme is None or extreme <= 0:
            extreme = entry
        extreme = max(extreme, cur_price) if not is_short else min(extreme, cur_price)
        res["new_extreme"] = extreme
        run_up = sign * (extreme - entry) / entry * 100.0

        initial_stop = entry * (1.0 - sign * sl_pct / 100.0)
        stop_level = stop if (stop is not None and stop > 0) else initial_stop

        # ✅ v4.5: breakeven با R بالاتر (1.8R به‌جای 1.0R)
        be_at = float(params.get("breakeven_at_r", 1.8)) * sl_pct
        if not be_locked and be_at > 0 and run_up >= be_at:
            # BE سطح: کمی بالاتر از entry تا کارمزد ورود+خروج پوشش داده شود
            be_level = entry * (1.0 + sign * (2.5 * fee_pct) / 100.0)
            stop_level = max(stop_level, be_level) if not is_short else min(stop_level, be_level)
            res["be_locked"] = True
            logger.debug("BREAKEVEN LOCKED for %s (run-up=%.2f%%)", "long" if not is_short else "short", run_up)

        # ✅ v4.5: تریل فقط وقتی فعال می‌شود که run_up برابر trail_act باشد
        if trail_on and run_up >= trail_act:
            trail_level = extreme * (1.0 - sign * trail_dist / 100.0)
            stop_level = max(stop_level, trail_level) if not is_short else min(stop_level, trail_level)
            logger.debug("TRAILING UPDATED: stop=%.6f (extreme=%.6f, dist=%.2f%%)", stop_level, extreme, trail_dist)

        res["new_sl"] = stop_level

        def _close(price: float, reason: str) -> Dict[str, Any]:
            gross_p = sign * (price - entry) / entry * 100.0
            net_p = SignalTracker._compute_net_pnl_pct(side, entry, price, fee_pct)
            notional_out = size * price
            exit_fee = notional_out * (fee_pct / 100.0)
            gross_pnl_amount = sign * (price - entry) * size
            net_pnl_amount = gross_pnl_amount - exit_fee  # entry_fee قبلا در ورود کسر شده
            
            res.update(
                should_close=True, exit_price=price, exit_reason=reason,
                pnl_pct=round(net_p, 6),         # ✅ v4.5: نمایش net به‌جای gross
                pnl_pct_net=round(net_p, 6),     # ✅ v4.5: ذخیره‌ی net
                pnl_amount=round(net_pnl_amount, 8),
                exit_fee=round(exit_fee, 8),
                fees=round(exit_fee, 8)
            )
            return res

        hit_stop = (cur_price <= stop_level) if not is_short else (cur_price >= stop_level)
        if hit_stop:
            reason = "Stop Loss"
            if res["be_locked"] and abs(stop_level - entry) / entry < 0.01:
                reason = "Breakeven Stop"
            elif stop_level != initial_stop:
                reason = "Trailing Stop"
            return _close(stop_level, reason)

        tp_level = entry * (1.0 + sign * tp_pct / 100.0)
        hit_tp = (cur_price >= tp_level) if not is_short else (cur_price <= tp_level)
        if tp_pct > 0 and hit_tp:
            return _close(tp_level, "Take Profit")

        # ✅ v4.5: reverse-signal exit فقط در بازار رونددار (ADX بالا) و غیر-choppy
        reverse_exit_on = bool(params.get("reverse_signal_exit_enabled", True))
        if reverse_exit_on and not choppy_market and current_adx >= 25.0:
            adverse = _LONG_SIGNALS if is_short else _EXIT_SIGNALS
            if signal in adverse:
                return _close(cur_price, "Signal Exit")

        max_hold = int(params.get("max_hold_minutes", 0) or 0)
        if max_hold > 0 and entry_time is not None:
            ref = now or datetime.now()
            held = (ref - entry_time).total_seconds() / 60.0
            if held >= max_hold:
                # ✅ v4.5: progress threshold بالاتر تا اجازه‌ی رشد بدهیم
                min_prog = float(params.get("time_stop_min_progress_r", 0.8)) * sl_pct
                if gross_pnl_pct < min_prog:
                    return _close(cur_price, "Time Stop")

        return res

    @staticmethod
    def _evaluate_open_trade(side, entry, cur, cur_sl, signal, risk, size=100.0):
        """Legacy signature kept for existing tests/callers."""
        params = dict(risk)
        params.setdefault("trail_activation_pct", risk.get("trailing_activation_pct", 2.5))
        params.setdefault("trail_distance_pct", risk.get("trailing_distance_pct", 1.0))
        return SignalTracker._evaluate_trade(
            side=side, entry=entry, cur_price=cur, stop=cur_sl, extreme=None,
            signal=signal, params=params, size=size,
            current_adx=safe_float(risk.get("adx")) or 20.0)

    # ══════════════════════════════════════════════════════════════════
    #  OPEN TRADE MANAGEMENT
    # ══════════════════════════════════════════════════════════════════
    _OPEN_COLS = ("id, asset_key, symbol, side, entry_price, current_stop_loss, "
                  "position_size, trade_uid, entry_indicators, sl_pct, tp_pct, "
                  "trail_activation_pct, trail_distance_pct, extreme_price, "
                  "entry_time, max_hold_minutes, be_locked, fees_paid")

    def _params_for_trade(self, rec: Dict[str, Any], base_risk: Dict[str, Any]) -> Dict[str, Any]:
        def pick(key, fallback_key=None, default=None):
            v = rec.get(key)
            if v is not None and is_valid_number(v) and float(v) > 0:
                return float(v)
            if fallback_key:
                return float(base_risk.get(fallback_key, default))
            return default

        return {
            "stop_loss_pct": pick("sl_pct", "stop_loss_pct", 3.0),
            "take_profit_pct": pick("tp_pct", "take_profit_pct", 7.0),
            "trail_activation_pct": pick("trail_activation_pct", "trailing_activation_pct", 2.5),
            "trail_distance_pct": pick("trail_distance_pct", "trailing_distance_pct", 1.0),
            "trailing_stop_enabled": bool(base_risk.get("trailing_stop_enabled", True)),
            "reverse_signal_exit_enabled": bool(base_risk.get("reverse_signal_exit_enabled", True)),
            "trading_fee_pct": float(base_risk.get("trading_fee_pct", 0.1)),
            "breakeven_at_r": self.breakeven_at_r,
            "max_hold_minutes": int(rec.get("max_hold_minutes") or self.max_hold_minutes or 0),
            "time_stop_min_progress_r": self.time_stop_min_progress_r,
        }

    def _update_open_trades(self, cur, price_lookup, signal_lookup, base_risk, stats):
        cur.execute(f"SELECT {self._OPEN_COLS} FROM trades WHERE status='open'")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        for rec in rows:
            ak = rec["asset_key"]
            cur_price = price_lookup.get(ak)
            if not cur_price or cur_price <= 0:
                continue

            size = float(rec["position_size"] or base_risk.get("position_size", 100.0))
            params = self._params_for_trade(rec, base_risk)
            entry = float(rec["entry_price"])

            # ✅ v4.5: ساخت ind dict برای گرفتن ADX فعلی
            ind_json = rec.get("entry_indicators")
            current_adx = 20.0
            if ind_json:
                try:
                    ind = json.loads(ind_json)
                    current_adx = safe_float(ind.get("adx")) or 20.0
                except Exception:
                    pass

            ev = self._evaluate_trade(
                side=rec["side"], entry=entry, cur_price=cur_price,
                stop=rec["current_stop_loss"], extreme=rec["extreme_price"],
                signal=signal_lookup.get(ak, ""), params=params, size=size,
                entry_time=self._parse_ts(rec["entry_time"]),
                be_locked=bool(rec["be_locked"]),
                current_adx=current_adx,
                choppy_market=getattr(self, "_choppy_cycle", False),
            )

            if ev["should_close"]:
                exit_price = ev["exit_price"]
                pnl_amount = ev["pnl_amount"]
                exit_fee = ev.get("exit_fee", 0.0)
                
                cur.execute(
                    "UPDATE trades SET status='closed', exit_time=?, exit_price=?, "
                    "pnl_percent=?, pnl_pct_net=?, pnl_amount=?, exit_reason=?, result=?, "
                    "fees_paid=?, extreme_price=? WHERE id=?",
                    (self._now_str(), exit_price, ev["pnl_pct"], ev.get("pnl_pct_net", ev["pnl_pct"]),
                     pnl_amount, ev["exit_reason"],
                     "win" if ev["pnl_pct"] > 0 else "loss",
                     float(rec["fees_paid"] or 0.0) + exit_fee,
                     ev["new_extreme"], rec["id"]))
                stats["closed"] += 1

                self.cash += size * exit_price - exit_fee
                self.account_balance = self.cash + self._open_exposure(cur)
                self.peak_equity = max(self.peak_equity, self.account_balance)
                logger.info(
                    "TRADE CLOSED: %s %s | Net PnL: %.2f%% ($%.2f) | Reason: %s | Equity: $%.2f",
                    str(rec["side"]).upper(), rec["symbol"], ev["pnl_pct"], pnl_amount, ev["exit_reason"], self.account_balance)

                # ✅ v4.5: cooldown هوشمند — بر اساس pnl خالص
                cooldown = (self.cooldown_after_loss_min if ev["pnl_pct"] <= 0 else self.cooldown_after_win_min)
                self._set_cooldown(cur, ak, rec["symbol"], cooldown, f"post-exit ({ev['exit_reason']})")
                self._check_drawdown(cur)
                self._notify_learner_exit(rec, ev)
            else:
                if ev["new_sl"] != rec["current_stop_loss"] or ev["new_extreme"] != rec["extreme_price"] or bool(ev["be_locked"]) != bool(rec["be_locked"]):
                    cur.execute(
                        "UPDATE trades SET current_stop_loss=?, extreme_price=?, be_locked=? WHERE id=?",
                        (ev["new_sl"], ev["new_extreme"], 1 if ev["be_locked"] else 0, rec["id"]))
        self._save_state(cur)

    def _check_drawdown(self, cur) -> None:
        baseline = max(self.peak_equity, self.initial_balance)
        if baseline <= 0:
            return
        drawdown = (1.0 - self.account_balance / baseline) * 100.0
        if drawdown < self.max_drawdown_percent:
            return
        msg = (f"drawdown {drawdown:.2f}% >= limit {self.max_drawdown_percent:.2f}% "
               f"(equity ${self.account_balance:.2f}, peak ${baseline:.2f})")
        if self.halt_on_max_drawdown and not self.trading_halted:
            self.trading_halted = True
            self.halt_reason = msg
            logger.error("TRADING HALTED: %s — call resume_trading() to re-enable.", msg)
            self._save_state(cur)
        elif not self.halt_on_max_drawdown:
            logger.warning("Max drawdown reached: %s", msg)

    def _notify_learner_exit(self, rec: Dict[str, Any], ev: Dict[str, Any]) -> None:
        if not self.learner:
            return
        ind_json = rec.get("entry_indicators")
        # ✅ v4.5: label بر اساس pnl_amount خالص (نه pnl_pct ناخالص)
        label = 1 if ev.get("pnl_amount", 0) > 0 else 0
        if ind_json and hasattr(self.learner, "partial_fit"):
            try:
                self.learner.partial_fit(json.loads(ind_json), label)
            except Exception as e:
                logger.error("Online learning: %s", e)
        try:
            self.learner.record_exit(rec.get("trade_uid"), ev["exit_price"], ev["pnl_pct"])
        except Exception as e:
            logger.error("record_exit: %s", e)

    # ══════════════════════════════════════════════════════════════════
    #  PENDING SIGNALS
    # ══════════════════════════════════════════════════════════════════
    _PENDING_ROW_KEYS = (
        "Symbol", "Price", "RSI", "MACD", "MACD_Histogram", "ADX", "+DI", "-DI",
        "BB Upper", "BB Lower", "BB Width %", "ATR %", "24h Change (%)",
        "1h Change (%)", "Volume", "Market Cap", "Volume Change 24h (%)",
        "Score", "Signal", "Risk", "Risk_Level", "Quality", "Long_Score",
    )

    def _add_pending(self, cur, asset_key, symbol, side, sig, signal_price, score, row, dyn_params) -> bool:
        if side != "long":
            return False
        cur.execute("SELECT id FROM pending_signals WHERE asset_key=? AND status='pending'", (asset_key,))
        if cur.fetchone():
            return False
        if dyn_params.get("position_size", 0) <= 0:
            logger.debug("Skip pending %s: position size resolves to 0", symbol)
            return False

        uid = uuid.uuid4().hex
        expires = (self._now() + timedelta(minutes=self.confirmation_max_minutes)).strftime(_TS_FMT)
        row_ext = {k: row.get(k) for k in self._PENDING_ROW_KEYS if k in row}
        row_ext.update({
            "_dyn_confirmation_pct": dyn_params["confirmation_pct"],
            "_dyn_stop_loss_pct": dyn_params["stop_loss_pct"],
            "_dyn_take_profit_pct": dyn_params["take_profit_pct"],
            "_dyn_trail_activation_pct": dyn_params["trail_activation_pct"],
            "_dyn_trail_distance_pct": dyn_params["trail_distance_pct"],
            "_dyn_position_size": dyn_params["position_size"],
            "_dyn_invalidation_pct": dyn_params["invalidation_pct"],
            "_dyn_atr_pct": dyn_params["atr_pct"],
        })
        cur.execute(
            "INSERT INTO pending_signals (pending_uid, asset_key, symbol, side, signal, signal_price, created_at, expires_at, score, row_json, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'pending')",
            (uid, asset_key, symbol, side, sig, signal_price, self._now_str(), expires, score, json.dumps(row_ext, default=str)))
        logger.info(
            "PENDING: LONG %s @ %.8f (conf=%.2f%%, SL=%.2f%%, TP=%.2f%%, R:R=%.1f, size=%.4f)",
            symbol, signal_price, dyn_params["confirmation_pct"], dyn_params["stop_loss_pct"], dyn_params["take_profit_pct"], dyn_params.get("reward_risk", 0.0), dyn_params["position_size"])
        return True

    _DYN_DEFAULTS = {
        "confirmation_pct": 0.5, "invalidation_pct": 2.5, "stop_loss_pct": 3.0,
        "take_profit_pct": 7.0, "trail_activation_pct": 2.5,
        "trail_distance_pct": 1.0, "position_size": 0.0, "atr_pct": 4.0,
    }

    def _dyn_from_json(self, row_json: Optional[str]) -> Tuple[Dict[str, Any], Dict]:
        dyn = dict(self._DYN_DEFAULTS)
        dyn["confirmation_pct"] = self.base_confirmation_pct
        dyn["invalidation_pct"] = self.base_invalidation_pct
        data: Dict[str, Any] = {}
        if not row_json:
            return dyn, data
        try:
            data = json.loads(row_json)
        except (json.JSONDecodeError, TypeError) as e:
            logger.warning("pending row_json unreadable: %s", e)
            return dyn, {}
        for key in dyn:
            v = data.get(f"_dyn_{key}")
            if v is not None and is_valid_number(v):
                dyn[key] = float(v)
        return dyn, data

    def _check_pendings(self, cur, price_lookup, signal_lookup, open_asset_keys, stats, cooldowns=None):
        cooldowns = cooldowns or {}
        now = self._now()
        base_risk = self._get_risk_settings()
        cur.execute("SELECT id, pending_uid, asset_key, symbol, side, signal, signal_price, created_at, expires_at, score, row_json FROM pending_signals WHERE status='pending'")
        pendings = cur.fetchall()

        for (pid, puid, ak, sym, side, sig, sig_price, _created, expires, score, row_json) in pendings:
            def _kill(status: str, why: str, count_key: Optional[str] = None):
                cur.execute("UPDATE pending_signals SET status=? WHERE id=?", (status, pid))
                if count_key:
                    stats[count_key] += 1
                logger.debug("PENDING %s %s: %s", sym, status, why)

            if side != "long":
                _kill("cancelled", "non-long side in spot mode", "cancelled")
                continue

            exp_dt = self._parse_ts(expires)
            if exp_dt is None:
                _kill("expired", "unparseable expires_at", "expired")
                continue
            if now >= exp_dt:
                _kill("expired", "confirmation window elapsed", "expired")
                continue

            cur_price = price_lookup.get(ak)
            cur_sig = signal_lookup.get(ak, "")
            if not cur_price or cur_price <= 0 or not sig_price or sig_price <= 0:
                continue

            dyn, row_data = self._dyn_from_json(row_json)
            move = ((cur_price - sig_price) / sig_price) * 100.0

            if move <= -dyn["invalidation_pct"]:
                _kill("cancelled", f"invalidated ({move:.2f}%)", "cancelled")
                self._set_cooldown(cur, ak, sym, self.cooldown_after_invalidation_min, f"invalidated ({move:.2f}%)")
                cooldowns[ak] = "cooldown"
                continue
            if cur_sig in _EXIT_SIGNALS:
                _kill("cancelled", f"signal flipped to {cur_sig}", "cancelled")
                self._set_cooldown(cur, ak, sym, self.cooldown_after_invalidation_min, f"signal flipped to {cur_sig}")
                cooldowns[ak] = "cooldown"
                continue

            confirmation_pct = dyn["confirmation_pct"] or 0.1
            if dyn["confirmation_pct"] > 0.0 and move < dyn["confirmation_pct"]:
                continue

            atr_pct = dyn.get("atr_pct", 4.0)

            hard_cap = self.max_chase_pct
            min_chase_limit = confirmation_pct + 0.3
            
            chase_limit = min(
                hard_cap,
                max(atr_pct * self.max_chase_atr_mult, confirmation_pct + 0.3),
                confirmation_pct + 1.5
            )
            chase_limit = max(chase_limit, min_chase_limit)
            
            if chase_limit > hard_cap:
                chase_limit = hard_cap
                
            if chase_limit <= confirmation_pct:
                chase_limit = confirmation_pct + 0.2

            if move > chase_limit:
                _kill("cancelled", f"chase {move:.2f}% > limit {chase_limit:.2f}%", "cancelled")
                self._set_cooldown(cur, ak, sym, self.cooldown_after_chase_min, f"refused chase (+{move:.1f}%)")
                cooldowns[ak] = "chase"
                logger.info("SKIP %s: price ran %.2f%% since signal (limit %.2f%%) — refusing to chase", sym, move, chase_limit)
                continue

            if self.trading_halted:
                continue
            if ak in open_asset_keys:
                _kill("cancelled", "already holding", None)
                continue
            if ak in cooldowns:
                _kill("cancelled", f"cooldown until {cooldowns[ak]}", "cancelled")
                continue
            if len(open_asset_keys) >= self.max_open_trades:
                continue

            if getattr(self, "_block_new_entries", False):
                logger.info("Blocking new entry %s: bearish market regime", sym)
                continue
            if getattr(self, "_bearish_cycle", False) and stats["opened"] >= 1:
                logger.info("Bearish cycle: only 1 new long allowed, deferring %s", sym)
                continue

            if stats["opened"] >= self.max_new_entries_per_cycle:
                logger.info("Max new entries per cycle reached (%d). Deferring %s.", self.max_new_entries_per_cycle, sym)
                continue

            entry_price = cur_price
            sl_pct = dyn["stop_loss_pct"]
            tp_pct = dyn["take_profit_pct"]
            pos_size = self._position_size_for(entry_price, sl_pct)
            if pos_size <= 0:
                _kill("cancelled", "insufficient cash at confirmation", "cancelled")
                continue

            notional = pos_size * entry_price
            exposure = self._open_exposure(cur)
            if exposure + notional > self.account_balance * (self.max_total_exposure_pct / 100.0):
                logger.info("SKIP %s: total exposure cap reached ($%.2f + $%.2f > %.0f%% of $%.2f)", sym, exposure, notional, self.max_total_exposure_pct, self.account_balance)
                continue

            fee_pct = float(base_risk.get("trading_fee_pct", 0.1))
            entry_fee = notional * fee_pct / 100.0
            trade_uid = uuid.uuid4().hex
            indicators = self._build_indicators_dict(row_data, sig, side)

            cur.execute(
                "INSERT INTO trades (trade_uid, asset_key, symbol, entry_time, entry_price, entry_signal, status, side, position_size, entry_indicators, sl_pct, tp_pct, trail_activation_pct, trail_distance_pct, atr_pct_entry, extreme_price, notional, fees_paid, entry_score, entry_quality, max_hold_minutes, be_locked) "
                "VALUES (?,?,?,?,?,?,'open','long',?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (trade_uid, ak, sym, self._now_str(), entry_price, sig, pos_size, json.dumps(indicators), sl_pct, tp_pct, dyn["trail_activation_pct"], dyn["trail_distance_pct"], atr_pct, entry_price, notional, entry_fee, score, safe_float(row_data.get("Quality")) or 0.0, self.max_hold_minutes))
            cur.execute("UPDATE pending_signals SET status='confirmed' WHERE id=?", (pid,))
            open_asset_keys.add(ak)
            stats["opened"] += 1

            self.cash -= (notional + entry_fee)  # کسر کارمزد ورود
            self.account_balance = self.cash + self._open_exposure(cur)
            self.peak_equity = max(self.peak_equity, self.account_balance)

            logger.info(
                "CONFIRMED ENTRY: LONG %s @ %.8f (moved %+.2f%% from signal, SL=%.2f%%, TP=%.2f%%, R:R=%.1f, size=%.4f, notional=$%.2f)",
                sym, entry_price, move, sl_pct, tp_pct, tp_pct / sl_pct if sl_pct > 0 else 0.0, pos_size, notional)

            if self.learner:
                try:
                    self.learner.record_entry(
                        trade_id=trade_uid, symbol=sym, side="long", entry_price=entry_price,
                        stop_loss=entry_price * (1 - sl_pct / 100.0), take_profit=entry_price * (1 + tp_pct / 100.0),
                        position_size=pos_size, indicators=indicators,
                        market_data={"btc_change_24h": safe_float(row_data.get("BTC Change 24h")), "total_volume_24h": safe_float(row_data.get("Volume"))}
                    )
                except Exception as e:
                    logger.error("Learner record_entry error: %s", e)

    # ══════════════════════════════════════════════════════════════════
    #  PUBLIC API: MAIN LOOP & MONITORING
    # ══════════════════════════════════════════════════════════════════
    def _record_signal_decision(self, row: Dict[str, Any], reason: str) -> None:
        symbol = str(row.get("Symbol") or row.get("symbol") or "").upper().strip()
        if symbol:
            self.last_signal_decisions[symbol] = reason

    def on_new_signal(self, row: Dict[str, Any]) -> bool:
        symbol = str(row.get("Symbol") or row.get("symbol") or "").upper().strip()

        def reject(reason: str) -> bool:
            self._record_signal_decision(row, reason)
            return False

        if not self.auto_trading_enabled:
            return reject("paper_trading_disabled")
        if self.trading_halted:
            return reject("paper_trading_halted")

        sig = str(row.get("Signal") or "").strip()
        if sig not in _LONG_SIGNALS:
            return reject("spot_mode_long_only")

        asset_key = self._get_asset_key(row)
        if not asset_key or not symbol:
            return reject("missing_asset_identity")

        if self.require_liquidity_data:
            vol = safe_float(row.get("Volume") or row.get("24h Volume"))
            mcap = safe_float(row.get("Market Cap"))
            if vol is None or vol < self.min_volume_24h:
                logger.info("Skip %s: volume filter (Vol=$%.0f < min $%.0f)", symbol, vol or 0, self.min_volume_24h)
                return reject("below_minimum_volume")
            if mcap is None or mcap < self.min_market_cap:
                logger.info("Skip %s: market cap filter (Cap=$%.0f < min $%.0f)", symbol, mcap or 0, self.min_market_cap)
                return reject("below_minimum_market_cap")

        risk_level = str(row.get("Risk_Level") or row.get("Risk") or "").title()
        if risk_level in self.blocked_risk_levels:
            logger.info("Skip %s: blocked risk level %s", symbol, risk_level)
            return reject("blocked_risk_level")

        quality = safe_float(row.get("Quality")) or 0.0
        if quality <= 0.0 and _compute_quality is not None:
            try:
                quality, _ = _compute_quality(row)
            except Exception:
                quality = 0.0
        if quality < self.min_quality:
            logger.info("Skip %s: quality %.2f < min %.2f", symbol, quality, self.min_quality)
            return reject("below_minimum_signal_quality")

        price = safe_float(row.get("Price"))
        if not price or price <= 0:
            return reject("invalid_signal_price")

        score = safe_float(row.get("Score")) or 0.0
        dyn_params = self._get_dynamic_params(row)
        logger.info("on_new_signal: %s | Signal=%s | Risk=%s | Quality=%.2f", symbol, sig, risk_level, quality)

        row_for_pending = dict(row)
        row_for_pending["Quality"] = quality

        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT 1 FROM trades WHERE asset_key=? AND status='open'", (asset_key,))
                    if cur.fetchone():
                        logger.debug("Skip %s: already in open trades", symbol)
                        return reject("already_holding_asset")
                    cooldowns = self._active_cooldowns(cur)
                    if asset_key in cooldowns:
                        logger.debug("Skip %s: in cooldown until %s", symbol, cooldowns[asset_key])
                        return reject("cooldown_active")

                    success = self._add_pending(cur, asset_key, symbol, "long", sig, price, score, row_for_pending, dyn_params)
                    if success:
                        conn.commit()
                        self._record_signal_decision(row, "pending_confirmation")
                        return True
                    return reject("already_pending_or_position_size_unavailable")
            except sqlite3.Error as e:
                logger.error("DB error in on_new_signal: %s", e)
                return reject("paper_database_error")

    def process_cycle(self, market_data: List[Dict[str, Any]]) -> Dict[str, int]:
        stats = {"opened": 0, "closed": 0, "cancelled": 0, "expired": 0, "halted": 0}
        self.last_signal_decisions = {}
        if not self.auto_trading_enabled:
            for item in market_data:
                if isinstance(item, dict) and str(item.get("Signal") or "").strip() in _ALL_SIGNALS:
                    reason = "paper_trading_disabled" if str(item.get("Signal") or "").strip() in _LONG_SIGNALS else "spot_mode_long_only"
                    self._record_signal_decision(item, reason)
            return stats

        price_lookup, signal_lookup = self._build_lookups(market_data)
        base_risk = self._get_risk_settings()

        if self.trading_halted:
            stats["halted"] = 1
            for item in market_data:
                if isinstance(item, dict) and str(item.get("Signal") or "").strip() in _LONG_SIGNALS:
                    self._record_signal_decision(item, "paper_trading_halted")
            with self._lock:
                try:
                    with self._get_conn() as conn:
                        cur = conn.cursor()
                        self._refresh_equity(cur, price_lookup)
                        self._update_open_trades(cur, price_lookup, signal_lookup, base_risk, stats)
                        conn.commit()
                except sqlite3.Error as e:
                    logger.error("DB error (halted mode): %s", e)
            return stats

        # مسیر عادی
        for item in market_data:
            if not isinstance(item, dict):
                continue
            current_signal = str(item.get("Signal") or "").strip()
            if current_signal in _LONG_SIGNALS:
                self.on_new_signal(item)
            elif current_signal in _EXIT_SIGNALS:
                self._record_signal_decision(item, "spot_mode_long_only")

        buy_count = sum(1 for s in signal_lookup.values() if s in _LONG_SIGNALS)
        sell_count = sum(1 for s in signal_lookup.values() if s in _EXIT_SIGNALS)
        self._bearish_cycle = sell_count > buy_count * 1.5
        self._block_new_entries = sell_count > buy_count * 2.5
        # ✅ v4.5: تشخیص بازار choppy (تعداد مساوی Buy/Sell) → غیرفعال‌کردن reverse exit
        total_signals = buy_count + sell_count
        if total_signals > 0:
            buy_ratio = buy_count / total_signals
            self._choppy_cycle = 0.4 <= buy_ratio <= 0.6  # بازار متعادل = choppy
        else:
            self._choppy_cycle = False

        if self._block_new_entries:
            logger.warning("Bearish market regime: Buy=%d Sell=%d. Blocking new longs this cycle.", buy_count, sell_count)
        elif self._bearish_cycle:
            logger.warning("Bearish market regime: Buy=%d Sell=%d. Limiting new longs to 1.", buy_count, sell_count)
        if self._choppy_cycle:
            logger.info("Choppy market detected: Buy=%d Sell=%d. Disabling reverse-signal exits.", buy_count, sell_count)

        logger.info("process_cycle called with %d market rows", len(market_data))

        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    self._refresh_equity(cur, price_lookup)
                    self._check_drawdown(cur)
                    if self.trading_halted:
                        stats["halted"] = 1
                        self._update_open_trades(cur, price_lookup, signal_lookup, base_risk, stats)
                    else:
                        cur.execute("SELECT DISTINCT asset_key FROM trades WHERE status='open'")
                        open_asset_keys = {r[0] for r in cur.fetchall()}
                        self._update_open_trades(cur, price_lookup, signal_lookup, base_risk, stats)
                        cooldowns = self._active_cooldowns(cur)
                        self._check_pendings(cur, price_lookup, signal_lookup, open_asset_keys, stats, cooldowns)
                    conn.commit()
            except sqlite3.Error as e:
                logger.error("DB error in process_cycle: %s", e)

        self._bearish_cycle = False
        self._block_new_entries = False
        self._choppy_cycle = False
        return stats

    def process_new_signals(self, data) -> Dict[str, int]:
        out = {"opened": 0, "closed": 0, "cancelled": 0, "expired": 0, "halted": 0}
        if data is None:
            return out
        rows = data.to_dict("records") if isinstance(data, pd.DataFrame) else data
        if not isinstance(rows, list):
            return out
        res = self.process_cycle(rows)
        out.update(res)
        return out

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT COUNT(*) FROM trades WHERE status='open'")
                    open_count = cur.fetchone()[0]
                    cur.execute("SELECT COUNT(*) FROM pending_signals WHERE status='pending'")
                    pending_count = cur.fetchone()[0]
                    cur.execute("SELECT COUNT(*), SUM(CASE WHEN pnl_pct > 0 THEN 1 ELSE 0 END) FROM trades WHERE status='closed'")
                    closed_row = cur.fetchone()
                    closed_count = closed_row[0]
                    win_count = closed_row[1] or 0
            except sqlite3.Error as e:
                logger.error("Status read error: %s", e)
                return {"error": str(e)}

        win_rate = (win_count / closed_count * 100.0) if closed_count > 0 else 0.0
        drawdown = 0.0
        baseline = max(self.peak_equity, self.initial_balance)
        if baseline > 0:
            drawdown = (1.0 - self.account_balance / baseline) * 100.0

        return {
            "equity": round(self.account_balance, 2), "cash": round(self.cash, 2),
            "initial_balance": round(self.initial_balance, 2), "peak_equity": round(self.peak_equity, 2),
            "drawdown_pct": round(drawdown, 2), "open_trades": open_count,
            "pending_signals": pending_count, "total_closed": closed_count,
            "win_rate_pct": round(win_rate, 2), "trading_halted": self.trading_halted,
            "halt_reason": self.halt_reason,
        }

    def get_open_trades(self) -> List[Dict[str, Any]]:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    cur.execute(f"SELECT {self._OPEN_COLS}, entry_signal FROM trades WHERE status='open'")
                    return [dict(row) for row in cur.fetchall()]
            except sqlite3.Error as e:
                logger.error("Fetch open trades error: %s", e)
                return []

    def get_pending_signals(self) -> List[Dict[str, Any]]:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT pending_uid, asset_key, symbol, side, signal, signal_price, created_at, expires_at, score, status "
                        "FROM pending_signals WHERE status='pending' ORDER BY created_at DESC")
                    return [dict(r) for r in cur.fetchall()]
            except sqlite3.Error as e:
                logger.error("get_pending_signals error: %s", e)
                return []

    def _compute_real_equity(self, cur, price_lookup: Dict[str, float]) -> float:
        cur.execute("SELECT asset_key, entry_price, position_size FROM trades WHERE status='open'")
        total_market_value = 0.0
        for ak, entry_price, position_size in cur.fetchall():
            price = price_lookup.get(ak, entry_price)
            total_market_value += position_size * price
        return self.cash + total_market_value

    def get_enriched_trades(self, current_data=None, custom_tp=None, custom_sl=None, **kwargs) -> List[Dict[str, Any]]:
        price_lookup: Dict[str, float] = {}
        fee_pct = float(self._get_risk_settings().get("trading_fee_pct", 0.1))

        if current_data is not None:
            rows = current_data.to_dict("records") if isinstance(current_data, pd.DataFrame) else current_data
            for r in rows:
                ak = self._get_asset_key(r)
                if ak:
                    pr = safe_float(r.get("Price"))
                    if pr and pr > 0:
                        price_lookup[ak] = pr

        enriched: List[Dict[str, Any]] = []
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT id, trade_uid, asset_key, symbol, side, entry_time, entry_price, entry_signal, status, exit_time, exit_price, pnl_percent, pnl_pct_net, pnl_amount, exit_reason, current_stop_loss, position_size, entry_indicators, result, sl_pct, tp_pct, extreme_price, notional, fees_paid, entry_score, entry_quality, be_locked "
                        "FROM trades ORDER BY entry_time DESC")
                    cols = [d[0] for d in cur.description]
                    for raw in cur.fetchall():
                        d = dict(zip(cols, raw))
                        entry = float(d["entry_price"] or 0.0)
                        size = float(d["position_size"] or 0.0)
                        d["_entry"] = entry

                        if d["status"] == "open":
                            cur_price = price_lookup.get(d["asset_key"])
                            if cur_price and cur_price > 0 and entry > 0:
                                sign = -1.0 if d["side"] == "short" else 1.0
                                upnl = sign * (cur_price - entry) / entry * 100.0
                                notional_in = size * entry
                                fees = (notional_in + size * cur_price) * fee_pct / 100.0
                                # ✅ v4.5: pnl خالص
                                d["_pnl"] = round(self._compute_net_pnl_pct(d["side"], entry, cur_price, fee_pct), 4)
                                d["_pnl_amount"] = round(notional_in * (upnl / 100.0) - fees, 4)
                                d["_dp"] = cur_price
                            else:
                                d["_pnl"] = 0.0
                                d["_pnl_amount"] = 0.0
                                d["_dp"] = None
                        else:
                            d["_pnl"] = d["pnl_pct_net"] if d.get("pnl_pct_net") is not None else (d["pnl_percent"] or 0.0)
                            d["_pnl_amount"] = d["pnl_amount"] or 0.0
                            d["_dp"] = d["exit_price"]

                        enriched.append(d)
            except sqlite3.Error as e:
                logger.error("get_enriched_trades error: %s", e)
        return enriched

    def get_summary_stats(self, current_data=None) -> Dict[str, Any]:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    price_lookup, _ = self._build_lookups(current_data if current_data else [])
                    if price_lookup:
                        real_equity = self._compute_real_equity(cur, price_lookup)
                    else:
                        real_equity = self.account_balance

                    # ✅ v4.5: استفاده از pnl_pct_net به‌جای pnl_percent
                    cur.execute(
                        "SELECT COUNT(*), AVG(pnl_pct_net), SUM(pnl_amount), MAX(pnl_pct_net), MIN(pnl_pct_net), SUM(fees_paid) "
                        "FROM trades WHERE status='closed'")
                    closed, avg_pnl, total_pnl, best, worst, fees = cur.fetchone()
                    closed = closed or 0

                    cur.execute(
                        "SELECT SUM(CASE WHEN pnl_pct_net>0 THEN 1 ELSE 0 END), "
                        "SUM(CASE WHEN pnl_pct_net<0 THEN 1 ELSE 0 END), "
                        "SUM(CASE WHEN pnl_pct_net=0 OR pnl_pct_net IS NULL THEN 1 ELSE 0 END) "
                        "FROM trades WHERE status='closed'")
                    wins, losses, be = (v or 0 for v in cur.fetchone())

                    cur.execute("SELECT AVG(pnl_amount) FROM trades WHERE status='closed' AND pnl_amount>0")
                    avg_win = cur.fetchone()[0] or 0.0
                    cur.execute("SELECT AVG(pnl_amount) FROM trades WHERE status='closed' AND pnl_amount<0")
                    avg_loss = cur.fetchone()[0] or 0.0

                    cur.execute(
                        "SELECT SUM(CASE WHEN pnl_amount>0 THEN pnl_amount ELSE 0 END), "
                        "SUM(CASE WHEN pnl_amount<0 THEN ABS(pnl_amount) ELSE 0 END) "
                        "FROM trades WHERE status='closed'")
                    gross_profit, gross_loss = cur.fetchone()
                    gross_profit = gross_profit or 0.0
                    gross_loss = gross_loss or 0.0
                    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float('inf') if gross_profit > 0 else 0.0)

                    cur.execute("SELECT COUNT(*) FROM trades WHERE status='open'")
                    open_cnt = cur.fetchone()[0] or 0

                    cur.execute("SELECT exit_reason, COUNT(*) FROM trades WHERE status='closed' GROUP BY exit_reason")
                    exit_breakdown = {k or "unknown": v for k, v in cur.fetchall()}

                    cur.execute("SELECT side, COUNT(*), AVG(pnl_pct_net) FROM trades WHERE status='closed' GROUP BY side")
                    side_stats = {s[0]: {"trades": s[1], "avg_pnl_pct": s[2] or 0.0} for s in cur.fetchall()}

                    win_rate = (wins / closed * 100.0) if closed > 0 else 0.0
                    expectancy = ((wins / closed) * avg_win + (losses / closed) * avg_loss) if closed else 0.0
                    baseline = max(self.peak_equity, self.initial_balance, 1e-9)
                    drawdown_pct = (1.0 - real_equity / baseline) * 100.0

                    return {
                        "total_trades": closed + open_cnt, "open_trades": open_cnt, "closed_trades": closed,
                        "wins": wins, "losses": losses, "breakeven": be,
                        "win_rate": round(win_rate, 2), "avg_pnl_pct": round(avg_pnl or 0.0, 4),
                        "total_pnl_amount": round(total_pnl or 0.0, 2), "total_fees": round(fees or 0.0, 2),
                        "best_pnl_pct": best or 0.0, "worst_pnl_pct": worst or 0.0,
                        "avg_win_amount": round(avg_win, 4), "avg_loss_amount": round(avg_loss, 4),
                        "expectancy_per_trade": round(expectancy, 4),
                        "profit_factor": round(profit_factor, 3) if profit_factor != float('inf') else float('inf'),
                        "equity": round(real_equity, 2), "cash": round(self.cash, 2),
                        "peak_equity": round(self.peak_equity, 2), "drawdown_pct": round(drawdown_pct, 2),
                        "trading_halted": self.trading_halted, "halt_reason": self.halt_reason,
                        "exit_breakdown": exit_breakdown,
                        "long_stats": side_stats.get("long", {"trades": 0, "avg_pnl_pct": 0.0}),
                        "short_stats": side_stats.get("short", {"trades": 0, "avg_pnl_pct": 0.0}),
                    }
            except sqlite3.Error as e:
                logger.error("summary error: %s", e)
                return {}

    def clear_all_trades(self) -> bool:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("DELETE FROM trades")
                    cur.execute("DELETE FROM pending_signals")
                    cur.execute("DELETE FROM cooldowns")
                    self.account_balance = self.initial_balance
                    self.cash = self.initial_balance
                    self.peak_equity = self.initial_balance
                    self.trading_halted = False
                    self.halt_reason = ""
                    self._save_state(cur)
                    conn.commit()
                    logger.info("All trades cleared. Equity reset to $%.2f", self.account_balance)
                    return True
            except sqlite3.Error as e:
                logger.error("Clear error: %s", e)
                return False

    # ══════════════════════════════════════════════════════════════════
    #  MANUAL INTERVENTION API
    # ══════════════════════════════════════════════════════════════════
    def close_trade(self, trade_id: int, *, current_price: Optional[float] = None, reason: str = "Manual Close") -> bool:
        """بستن دستی یک پوزیشن باز با قیمت فعلی یا قیمت بازار."""
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(f"SELECT {self._OPEN_COLS} FROM trades WHERE id=? AND status='open'", (trade_id,))
                    row = cur.fetchone()
                    if not row:
                        logger.warning("close_trade: Trade id %d not found or not open.", trade_id)
                        return False
                    cols = [d[0] for d in cur.description]
                    rec = dict(zip(cols, row))
                    ak = rec["asset_key"]
                    price = current_price or 0.0
                    if price <= 0:
                        logger.warning("close_trade: current_price required for %s", rec["symbol"])
                        return False
                    base_risk = self._get_risk_settings()
                    params = self._params_for_trade(rec, base_risk)
                    
                    size = float(rec["position_size"] or 0.0)
                    entry = float(rec["entry_price"])
                    fee_pct = float(base_risk.get("trading_fee_pct", 0.1))
                    exit_fee = size * price * fee_pct / 100.0
                    entry_fee_already_paid = float(rec["fees_paid"] or 0.0)
                    
                    sign = 1 if rec["side"] == "long" else -1
                    gross = size * (price - entry) * sign
                    net = gross - exit_fee  # entry_fee قبلا حساب شده
                    # ✅ v4.5: pnl_pct خالص
                    net_pnl_pct = self._compute_net_pnl_pct(rec["side"], entry, price, fee_pct)
                    
                    cur.execute(
                        "UPDATE trades SET status='closed', exit_time=?, exit_price=?, "
                        "pnl_percent=?, pnl_pct_net=?, pnl_amount=?, exit_reason=?, result=?, "
                        "fees_paid=?, extreme_price=? WHERE id=?",
                        (self._now_str(), price, round(net_pnl_pct, 6), round(net_pnl_pct, 6),
                         round(net, 8),
                         reason, "win" if net_pnl_pct > 0 else "loss",
                         entry_fee_already_paid + exit_fee,
                         max(rec["extreme_price"] or entry, price) if sign==1 else min(rec["extreme_price"] or entry, price),
                         trade_id))
                          
                    self.cash += size * price - exit_fee
                    self.account_balance = self.cash + self._open_exposure(cur)
                    self.peak_equity = max(self.peak_equity, self.account_balance)
                    self._set_cooldown(cur, ak, rec["symbol"], self.cooldown_after_loss_min if net_pnl_pct <= 0 else self.cooldown_after_win_min, "manual-close")
                    self._save_state(cur)
                    conn.commit()
                    logger.info("MANUAL CLOSE: %s @ %.8f | Net PnL=%.2f%%", rec["symbol"], price, net_pnl_pct)
                    return True
            except sqlite3.Error as e:
                logger.error("close_trade DB error: %s", e)
                return False

    def cancel_pending(self, pending_uid: str, reason: str = "Manual Cancel") -> bool:
        with self._lock:
            try:
                with self._get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute("UPDATE pending_signals SET status='cancelled' WHERE pending_uid=? AND status='pending'", (pending_uid,))
                    affected = cur.rowcount
                    conn.commit()
                    if affected:
                        logger.info("PENDING CANCELLED: %s (%s)", pending_uid, reason)
                    return affected > 0
            except sqlite3.Error as e:
                logger.error("cancel_pending error: %s", e)
                return False

    def export_journal(self, path: str | Path) -> int:
        """خروجی CSV تمام معاملات برای تحلیل آفلاین."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        with self._lock:
            try:
                with self._get_conn() as conn:
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT trade_uid, symbol, side, entry_time, entry_price, exit_time, exit_price, pnl_pct_net, pnl_amount, exit_reason, result, position_size, fees_paid "
                        "FROM trades ORDER BY entry_time DESC")
                    rows = cur.fetchall()
            except sqlite3.Error as e:
                logger.error("export_journal error: %s", e)
                return 0
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else [])
            w.writeheader()
            for r in rows:
                w.writerow(dict(r))
                n += 1
        logger.info("Journal exported: %d rows -> %s", n, path)
        return n