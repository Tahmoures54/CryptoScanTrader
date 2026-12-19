"""
Enhanced Spot Trading Bot — v3.3.0
────────────────────────────────────────────────────────────────────────────
FIXES vs v3.2
─────────────
1. CRITICAL: record_entry حالا کل last_row را پاس می‌دهد (نه 3 کلید)
   تا learner به تمام اندیکاتورها دسترسی داشته باشد.
2. CRITICAL: entry_price از get_ticker/ask گرفته می‌شود — نه last_row["Price"]
3. CRITICAL: کارمزد (fee) در محاسبه PnL واقعی کسر می‌شود.
4. breakeven_at_r، min_reward_risk، cooldown_after_loss_min،
   max_hold_minutes و max_new_entries_per_cycle از کانفیگ خوانده می‌شوند.
5. cooldown جداگانه بعد از ضرر / سود / invalidation.
6. time-stop (max_hold_minutes) اعمال می‌شود.
7. SimulatorClient با history_interval و fee_rate مقداردهی می‌شود.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd

from analysis.indicators_integration import enrich_market_data
from learning.analyzer import FailureAnalyzer
from learning.learner import TradeLearner

from .bot_config import BotConfig, load_config, validate_config
from .exchange_base import ExchangeBase
from .binance_user_stream_journal import BinanceUserStreamJournal, JournalIntegrityError
from .binance_user_stream import (
    ingest_user_stream_event,
    mark_user_stream_disconnected,
    new_user_stream_state,
)
from .binance_user_stream_transport import BinanceSpotTestnetUserStream
from .binance_spot_production_user_stream import BinanceSpotProductionUserStream
from .utils import (
    calculate_position_size,
    calculate_stop_loss,
    calculate_take_profit,
    is_valid_number,
    log_trade,
    load_trade_history,
)

logger = logging.getLogger("TradingBot")


def _safe_error_summary(exc: Exception) -> str:
    """Return a non-sensitive error label; never persist raw exchange exceptions."""
    return type(exc).__name__


# ══════════════════════════════════════════════════════════════════════
# Singleton Registry
# ══════════════════════════════════════════════════════════════════════

class _BotRegistry:
    _lock     = threading.Lock()
    _instance: Optional["TradingBot"] = None

    @classmethod
    def get(
        cls,
        config: Optional[BotConfig] = None,
        learner: Optional[TradeLearner] = None,
        auto_start: bool = False,
    ) -> "TradingBot":
        with cls._lock:
            if cls._instance is None:
                cls._instance = object.__new__(TradingBot)
                cls._instance._initialize(
                    config=config, learner=learner, auto_start=auto_start
                )
            return cls._instance

    @classmethod
    def release(cls) -> None:
        with cls._lock:
            if cls._instance is not None:
                try:
                    if cls._instance.running:
                        cls._instance.stop()
                except Exception as e:
                    logger.error("BotRegistry.release failed (%s); details redacted.", _safe_error_summary(e))
                cls._instance = None


# ══════════════════════════════════════════════════════════════════════
# TradingBot
# ══════════════════════════════════════════════════════════════════════

class TradingBot:
    """Spot-only trading bot — full analysis, risk, AI learning & confirmation."""

    @classmethod
    def get_instance(
        cls,
        config: Optional[BotConfig] = None,
        learner: Optional[TradeLearner] = None,
        auto_start: bool = False,
    ) -> "TradingBot":
        return _BotRegistry.get(config=config, learner=learner, auto_start=auto_start)

    @classmethod
    def release_instance(cls) -> None:
        _BotRegistry.release()

    @classmethod
    def current_instance(cls) -> Optional["TradingBot"]:
        return _BotRegistry._instance

    def __init__(self, *args, **kwargs):
        raise RuntimeError("Use TradingBot.get_instance()")

    # ──────────────────────────────────────────────────────────────────
    # Initialization
    # ──────────────────────────────────────────────────────────────────

    def _initialize(
        self,
        config: Optional[BotConfig] = None,
        learner: Optional[TradeLearner] = None,
        auto_start: bool = False,
    ) -> None:
        self.config: BotConfig = config if config is not None else load_config()
        self.exchange: Optional[ExchangeBase] = None
        self.running      = False
        self._stop_event  = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.lock         = threading.RLock()
        # Serializes entry/exit submissions with the emergency-stop transition.
        self._order_submission_lock = threading.RLock()

        # State
        self.positions:     Dict[str, Dict] = {}
        self.pending_orders: Dict[str, Dict] = {}
        self.emergency_stop = False
        self.emergency_stop_reason = ""
        self.daily_risk_date: Optional[str] = None
        self.daily_start_equity: Optional[float] = None
        self.recovery_required = False
        self.recovery_report: Optional[Dict[str, Any]] = None
        self.binance_user_stream_state = new_user_stream_state()
        self._binance_user_stream_client = None
        self.state_file = self._resolve_state_file()
        self.binance_user_stream_journal = BinanceUserStreamJournal(
            self.state_file.with_name("binance_user_stream_events.jsonl")
        )
        self.binance_user_stream_journal_ack_seq = 0
        self.binance_user_stream_journal_ack_hash = ""
        self._load_persistent_state()
        self.trade_log_file = getattr(self.config, "trade_log_file", "trade_history.json")
        self.trade_history  = load_trade_history(self.trade_log_file)

        self.starting_balance = 0.0
        self.current_balance  = 0.0
        self.total_pnl        = 0.0

        # Per-symbol entry cooldown
        self._last_entry_attempt_ts: Dict[str, float] = {}
        # Global cooldown (after loss / win / invalidation)
        self._global_cooldown_until: float = 0.0
        # Entries opened in the current scan cycle
        self._entries_this_cycle: int = 0

        # AI Learning
        self.learning_enabled = getattr(self.config, "enable_learning", True)
        if self.learning_enabled:
            self.learner  = learner or TradeLearner()
            self.analyzer = FailureAnalyzer(self.learner)
            logger.info("✅ AI Learning System initialized")
        else:
            self.learner  = None
            self.analyzer = None

        errors = validate_config(self.config)
        if errors:
            raise ValueError(f"Invalid bot configuration: {errors[0]}")

        self._init_exchange()
        if not self.exchange:
            raise RuntimeError("Exchange initialization failed")

        # Every Binance Spot session must establish a fresh account baseline
        # before entries are allowed. This catches pre-existing manual orders,
        # balances and OCO lists even when this is a first launch with no local
        # journal or persisted position state.
        if str(getattr(self.config, "exchange", "")).strip().lower() == "binance":
            self.recovery_required = True

        # Resolve trading pairs
        self.trading_pairs_resolved: Dict[str, str] = {}
        for s in (getattr(self.config, "trading_pairs", None) or []):
            try:
                self.trading_pairs_resolved[s] = self.exchange.resolve_symbol(s)
            except Exception:
                logger.warning("Could not resolve configured pair %s", s)

        if self.recovery_required:
            try:
                self.inspect_recovery()
            except Exception as exc:
                self.recovery_report = {
                    "complete": False,
                    "recovery_required": True,
                    "automatic_clear": False,
                    "errors": [_safe_error_summary(exc)],
                    "operator_action": "Inspect the exchange manually; trading remains blocked.",
                }

        if auto_start:
            if self.recovery_required:
                logger.critical(
                    "Auto-start blocked: persisted trading state requires manual "
                    "exchange reconciliation before the bot can run."
                )
            else:
                self.start()

    @staticmethod
    def _resolve_state_file() -> Path:
        override = os.environ.get("CRYPTOSCANNER_APPDATA")
        base = Path(override) if override else Path(
            os.environ.get("APPDATA") or Path.home()
        )
        return base / "CryptoScanner" / "trading_bot_state.json"

    @staticmethod
    def _json_default(value):
        if isinstance(value, datetime):
            return value.isoformat()
        if hasattr(value, "item"):
            try:
                return value.item()
            except Exception:
                pass
        return str(value)

    def _persist_state(self) -> None:
        """Atomically persist bot exposure before allowing further lifecycle changes."""
        state = {
            "version": 1,
            "updated_at": datetime.now().isoformat(),
            "positions": self.positions,
            "pending_orders": self.pending_orders,
            "current_balance": self.current_balance,
            "total_pnl": self.total_pnl,
            "emergency_stop": bool(getattr(self, "emergency_stop", False)),
            "emergency_stop_reason": str(getattr(self, "emergency_stop_reason", "")),
            "daily_risk_date": getattr(self, "daily_risk_date", None),
            "daily_start_equity": getattr(self, "daily_start_equity", None),
            "binance_user_stream": getattr(
                self, "binance_user_stream_state", new_user_stream_state()
            ),
            "binance_user_stream_journal_ack_seq": int(
                getattr(self, "binance_user_stream_journal_ack_seq", 0)
            ),
            "binance_user_stream_journal_ack_hash": str(
                getattr(self, "binance_user_stream_journal_ack_hash", "")
            ),
        }
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, default=self._json_default)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.state_file)
            return True
        except (OSError, TypeError, ValueError) as exc:
            self.recovery_required = True
            logger.critical("Could not persist trading state safely (%s).", _safe_error_summary(exc))
            return False

    def _load_persistent_state(self) -> None:
        # The journal is evidence, not replay authority. A verified operator
        # checkpoint acknowledges only the exact chain prefix inspected against
        # the exchange; any later event requires a new reconciliation.
        journal_records: List[Dict[str, Any]] = []
        journal_integrity_failed = False
        try:
            journal_records = self.binance_user_stream_journal.read_verified_records()
        except JournalIntegrityError as exc:
            journal_integrity_failed = True
            self.binance_user_stream_state["needs_rest_reconciliation"] = True
            self.binance_user_stream_state["last_error"] = (
                "durable_event_journal_integrity_failure: " + _safe_error_summary(exc)
            )
            logger.critical(
                "Binance user-stream journal failed integrity verification; "
                "trading remains blocked (%s); details redacted.", _safe_error_summary(exc),
            )

        if not self.state_file.exists():
            if journal_records or journal_integrity_failed:
                self.recovery_required = True
                self.binance_user_stream_state["needs_rest_reconciliation"] = True
            return
        try:
            with self.state_file.open("r", encoding="utf-8") as handle:
                state = json.load(handle)
            if state.get("version") != 1:
                raise ValueError("Unsupported trading state version")
            positions = state.get("positions", {})
            pending = state.get("pending_orders", {})
            if not isinstance(positions, dict) or not isinstance(pending, dict):
                raise ValueError("Invalid persisted trading state")
            self.positions = positions
            self.pending_orders = pending
            for order in self.pending_orders.values():
                expires = order.get("expires_at")
                if isinstance(expires, str):
                    order["expires_at"] = datetime.fromisoformat(expires)
            self.current_balance = float(state.get("current_balance", 0.0))
            self.total_pnl = float(state.get("total_pnl", 0.0))
            self.emergency_stop = bool(state.get("emergency_stop", False))
            self.emergency_stop_reason = str(state.get("emergency_stop_reason", ""))
            self.daily_risk_date = state.get("daily_risk_date")
            self.binance_user_stream_journal_ack_seq = int(
                state.get("binance_user_stream_journal_ack_seq", 0)
            )
            self.binance_user_stream_journal_ack_hash = str(
                state.get("binance_user_stream_journal_ack_hash", "")
            )
            if (
                self.binance_user_stream_journal_ack_seq < 0
                or self.binance_user_stream_journal_ack_seq > len(journal_records)
            ):
                journal_integrity_failed = True
            elif self.binance_user_stream_journal_ack_seq:
                acknowledged_record = journal_records[
                    self.binance_user_stream_journal_ack_seq - 1
                ]
                if acknowledged_record.get("event_hash") != self.binance_user_stream_journal_ack_hash:
                    journal_integrity_failed = True
            baseline = state.get("daily_start_equity")
            self.daily_start_equity = float(baseline) if baseline is not None else None
            stream_state = state.get("binance_user_stream", {})
            if not isinstance(stream_state, dict):
                raise ValueError("Invalid persisted Binance user-stream state")
            self.binance_user_stream_state = {
                **new_user_stream_state(),
                **stream_state,
            }
            was_connected = bool(self.binance_user_stream_state.get("connected"))
            self.binance_user_stream_state["connected"] = False
            if was_connected:
                self.binance_user_stream_state["needs_rest_reconciliation"] = True
            self.binance_user_stream_state["connected_at"] = None
            if self.daily_start_equity is not None and (
                not is_valid_number(self.daily_start_equity) or self.daily_start_equity <= 0
            ):
                raise ValueError("Invalid persisted daily equity baseline")
            self.recovery_required = bool(
                self.positions
                or self.pending_orders
                or self.binance_user_stream_state.get("needs_rest_reconciliation")
                or journal_integrity_failed
                or len(journal_records) > self.binance_user_stream_journal_ack_seq
            )
            if journal_integrity_failed or len(journal_records) > self.binance_user_stream_journal_ack_seq:
                self.binance_user_stream_state["needs_rest_reconciliation"] = True
                self.binance_user_stream_state["last_error"] = (
                    "durable_event_journal_integrity_or_checkpoint_failure"
                    if journal_integrity_failed
                    else self.binance_user_stream_state.get("last_error")
                    or "startup_requires_exchange_reconciliation_after_user_stream_journal"
                )
            if self.recovery_required:
                logger.critical(
                    "Recovered %d position(s) and %d pending item(s). "
                    "Trading remains blocked until an operator reconciles the "
                    "persisted state against the exchange.",
                    len(self.positions), len(self.pending_orders),
                )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self.recovery_required = True
            logger.critical(
                "Persisted trading state could not be read; refusing to trade: %s",
                exc,
            )

    def _require_bot_access(self) -> None:
        """Re-check local entitlement before starting or submitting new entries.

        Exit orders deliberately bypass this guard so expiry can never prevent
        reducing existing exposure.
        """
        try:
            from core.user_status import has_bot_access

            allowed = bool(has_bot_access())
        except Exception as exc:
            raise RuntimeError(
                "Unable to verify bot access; new trading is blocked."
            ) from exc
        if not allowed:
            raise PermissionError(
                "Bot access is not active. Renew Premium or activate the bot trial "
                "before starting or placing new entries."
            )

    def _submit_order_with_intent(
        self, symbol: str, side: str, quantity: float, intent: str
    ):
        """Serialize submissions against emergency-stop activation."""
        with self._order_submission_lock:
            return self._submit_order_with_intent_serialized(
                symbol, side, quantity, intent
            )

    def _validate_entry_quote_risk(self, symbol: str, quantity: float) -> Dict[str, float]:
        """Apply conservative Binance Spot quote-exposure and free-balance caps."""
        if str(getattr(self.config, "exchange", "")).strip().lower() != "binance":
            return {}
        if not self.exchange:
            raise RuntimeError("Exchange is unavailable; entry risk cannot be verified.")
        quote_currency = str(getattr(self.config, "quote_currency", "USDT")).strip().upper()
        symbol_parts = str(symbol or "").split("/", 1)
        if len(symbol_parts) == 2:
            symbol_quote = symbol_parts[1].split(":", 1)[0].upper()
        else:
            normalized_symbol = "".join(
                character for character in str(symbol or "").upper() if character.isalnum()
            )
            symbol_quote = quote_currency if quote_currency and normalized_symbol.endswith(quote_currency) else ""
        if not quote_currency or symbol_quote != quote_currency:
            raise RuntimeError(
                f"Entry symbol {symbol} quote asset does not match configured quote currency {quote_currency}."
            )
        configured_symbols = getattr(self.config, "trading_pairs", None)
        if isinstance(configured_symbols, (list, tuple)) and configured_symbols:
            normalize_symbol = lambda value: "".join(
                character for character in str(value or "").upper() if character.isalnum()
            )
            allowed_symbols = {normalize_symbol(value) for value in configured_symbols}
            if normalize_symbol(symbol) not in allowed_symbols:
                raise RuntimeError(
                    f"Entry symbol {symbol} is not in the configured Binance Spot allowlist."
                )
        try:
            requested_qty = float(quantity)
            if not is_valid_number(requested_qty) or requested_qty <= 0:
                raise ValueError("Entry quantity must be positive and finite.")
            ticker = self.exchange.get_ticker(symbol)
            entry_prices = [
                float(value) for value in (
                    ticker.get("ask"), ticker.get("last"), ticker.get("close")
                )
                if value not in (None, "") and is_valid_number(value) and float(value) > 0
            ]
            price = max(entry_prices) if entry_prices else None
            if price is None:
                raise ValueError("A valid ask/last price is required for entry risk checks.")
            requested_quote = requested_qty * price
            max_order = float(getattr(self.config, "max_order_quote", getattr(self.config, "fixed_position_quote", 50.0)))
            max_total = float(getattr(
                self.config, "max_total_exposure_quote",
                max_order * int(getattr(self.config, "max_open_positions", 3)),
            ))
            if not is_valid_number(max_order) or max_order <= 0:
                raise ValueError("Maximum order quote cap is invalid.")
            if not is_valid_number(max_total) or max_total <= 0:
                raise ValueError("Maximum total exposure cap is invalid.")
            if requested_quote > max_order:
                raise RuntimeError(
                    f"Entry quote value {requested_quote:.8f} exceeds per-order cap {max_order:.8f}."
                )

            exposure = 0.0
            for held_symbol, position in self.positions.items():
                held_qty = float(position.get("quantity", 0.0))
                if not is_valid_number(held_qty) or held_qty <= 0:
                    raise ValueError(f"Tracked exposure for {held_symbol} cannot be valued safely.")
                held_ticker = self.exchange.get_ticker(held_symbol)
                held_prices = [
                    float(value) for value in (
                        held_ticker.get("bid"), held_ticker.get("last"),
                        held_ticker.get("close"),
                    )
                    if value not in (None, "") and is_valid_number(value) and float(value) > 0
                ]
                held_price = max(held_prices) if held_prices else None
                if held_price is None:
                    raise ValueError(f"Current market value for tracked position {held_symbol} is unavailable.")
                exposure += held_qty * held_price
            for pending in self.pending_orders.values():
                if str(pending.get("side", "")).lower() != "buy":
                    continue
                pending_qty = float(pending.get("requested_qty", 0.0))
                pending_symbol = str(pending.get("symbol") or "")
                if not is_valid_number(pending_qty) or pending_qty <= 0 or not pending_symbol:
                    raise ValueError("Pending entry exposure cannot be valued safely.")
                pending_ticker = self.exchange.get_ticker(pending_symbol)
                pending_prices = [
                    float(value) for value in (
                        pending_ticker.get("ask"), pending_ticker.get("last"),
                        pending_ticker.get("close"),
                    )
                    if value not in (None, "") and is_valid_number(value) and float(value) > 0
                ]
                pending_price = max(pending_prices) if pending_prices else None
                if pending_price is None:
                    raise ValueError("Pending entry market price is unavailable.")
                pending_quote = pending_qty * pending_price
                recorded_quote = pending.get("requested_quote")
                if recorded_quote is not None:
                    recorded_quote = float(recorded_quote)
                    if not is_valid_number(recorded_quote) or recorded_quote < 0:
                        raise ValueError("Pending entry recorded quote exposure is invalid.")
                    pending_quote = max(pending_quote, recorded_quote)
                exposure += pending_quote
            if exposure + requested_quote > max_total:
                raise RuntimeError(
                    f"Total quote exposure {exposure + requested_quote:.8f} exceeds cap {max_total:.8f}."
                )

            free_quote = float(self.exchange.get_balance(quote_currency))
            if not is_valid_number(free_quote) or free_quote < 0:
                raise ValueError("Free quote-currency balance is unavailable or invalid.")
            fee_rate = float(getattr(self.config, "trading_fee_pct", 0.1)) / 100.0
            if not is_valid_number(fee_rate) or not 0 <= fee_rate < 1:
                raise ValueError("Configured trading fee is invalid.")
            required_quote = requested_quote * (1.0 + fee_rate)
            if required_quote > free_quote:
                raise RuntimeError(
                    f"Insufficient free {quote_currency}: need {required_quote:.8f}, have {free_quote:.8f}."
                )
            return {
                "reference_price": price,
                "requested_quote": requested_quote,
                "existing_quote_exposure": exposure,
                "free_quote_balance": free_quote,
            }
        except Exception as exc:
            if isinstance(exc, (RuntimeError, ValueError)):
                raise
            raise RuntimeError("Could not verify Binance entry risk limits; order refused.") from exc

    def _validate_open_order_limit(self) -> None:
        """Fail closed when exchange and locally pending orders reach the configured cap."""
        maximum = int(getattr(getattr(self, "config", None), "max_open_orders", 3))
        if maximum < 2:
            raise RuntimeError("Maximum open-order limit must allow both protective OCO child orders; entry refused.")
        if not self.exchange or not callable(getattr(self.exchange, "get_open_orders", None)):
            raise RuntimeError("Open orders cannot be inspected; entry refused.")
        remote_orders = self.exchange.get_open_orders()
        if not isinstance(remote_orders, list):
            raise RuntimeError("Exchange open-order response is invalid; entry refused.")

        remote_ids = set()
        remote_client_ids = set()
        for order in remote_orders:
            if not isinstance(order, dict):
                raise RuntimeError("Exchange returned a malformed open order; entry refused.")
            order_id = order.get("order_id") or order.get("id")
            client_id = order.get("client_order_id") or order.get("clientOrderId")
            if order_id not in (None, ""):
                remote_ids.add(str(order_id))
            if client_id not in (None, ""):
                remote_client_ids.add(str(client_id))

        unresolved_local = 0
        terminal_states = {
            "filled", "closed", "canceled", "cancelled", "rejected",
            "expired", "entry_final_status_confirmed",
        }
        for pending in getattr(self, "pending_orders", {}).values():
            if not isinstance(pending, dict):
                raise RuntimeError("Local pending-order state is malformed; entry refused.")
            if str(pending.get("side", "")).lower() != "buy":
                continue
            status = str(pending.get("status", "")).lower()
            if status in terminal_states:
                continue
            order_id = pending.get("order_id")
            client_id = pending.get("client_order_id")
            if order_id not in (None, "") and str(order_id) in remote_ids:
                continue
            if client_id not in (None, "") and str(client_id) in remote_client_ids:
                continue
            unresolved_local += 1

        observed = len(remote_orders) + unresolved_local
        # A new Binance Spot position requires two native OCO child orders.
        # Reserve both slots before entry so the cap cannot be exceeded by the
        # protection that must be installed immediately after a confirmed fill.
        required_protection_orders = 2
        projected = observed + required_protection_orders
        if projected > maximum:
            raise RuntimeError(
                f"Maximum open-order limit reached ({maximum}); "
                f"{observed} exchange or unresolved local orders plus "
                f"{required_protection_orders} required OCO child orders would exceed the cap."
            )

    def _submit_order_with_intent_serialized(
        self, symbol: str, side: str, quantity: float, intent: str
    ):
        """Persist an idempotent order intent before sending any exchange request."""
        # Revalidate at the execution boundary; closing orders remain available.
        if intent != "close":
            self._require_bot_access()
        client_order_id = "cs-" + uuid.uuid4().hex[:24]
        intent_key = f"{intent}-intent-{client_order_id}"
        entry_risk: Dict[str, float] = {}
        with self.lock:
            if side.lower() == "buy":
                if self.recovery_required:
                    raise RuntimeError("Trading is blocked pending exchange reconciliation.")
                if (
                    str(getattr(self.config, "exchange", "")).lower() == "binance"
                    and not bool(getattr(self.config, "futures", False))
                    and (
                        not bool(
                            getattr(self, "binance_user_stream_state", {}).get("connected", False)
                        )
                        or bool(
                            getattr(self, "binance_user_stream_state", {}).get(
                                "needs_rest_reconciliation", False
                            )
                        )
                    )
                ):
                    raise RuntimeError(
                        "Binance Spot Testnet user stream is not authenticated or requires REST reconciliation; new entries are disabled."
                    )
                if getattr(self, "emergency_stop", False):
                    raise RuntimeError("Emergency stop is active; new entries are disabled.")
                if str(getattr(self.config, "exchange", "")).strip().lower() == "binance":
                    self._validate_open_order_limit()
                if symbol in self.positions:
                    raise RuntimeError(f"An open position already exists for {symbol}.")
                same_symbol_confirmations = [
                    item for item in self.pending_orders.values()
                    if item.get("symbol") == symbol and item.get("expires_at") is not None
                ]
                duplicate_entry = any(
                    item.get("symbol") == symbol
                    and str(item.get("side", "")).lower() == "buy"
                    and item.get("expires_at") is None
                    for item in self.pending_orders.values()
                )
                if duplicate_entry:
                    raise RuntimeError(f"An entry order is already pending for {symbol}.")
                pending_entries = [
                    item for item in self.pending_orders.values()
                    if str(item.get("side", "")).lower() == "buy"
                    or item.get("expires_at") is not None
                ]
                active_slots = len(self.positions) + len(pending_entries)
                active_slots -= len(same_symbol_confirmations)
                maximum = int(
                    getattr(getattr(self, "config", None), "max_open_positions", 3)
                )
                if active_slots >= maximum:
                    raise RuntimeError(
                        f"Maximum open-position limit reached ({maximum}); entry rejected."
                    )
                entry_risk = self._validate_entry_quote_risk(symbol, quantity)
            self.pending_orders[intent_key] = {
                "symbol": symbol,
                "side": side,
                "requested_qty": float(quantity),
                "requested_quote": (
                    entry_risk.get("requested_quote") if side.lower() == "buy" else None
                ),
                "client_order_id": client_order_id,
                "status": "submitting",
                "created_at": datetime.now().isoformat(),
            }
            self._persist_state()
        if self.recovery_required:
            self.pending_orders[intent_key]["status"] = "intent_persistence_failed"
            raise RuntimeError(
                "Could not durably persist the order intent; no exchange request was sent."
            )
        try:
            result = self.exchange.place_order(
                symbol=symbol,
                side=side,
                order_type="market",
                quantity=quantity,
                clientOrderId=client_order_id,
            )
        except Exception as exc:
            self.pending_orders[intent_key]["status"] = "submission_unknown"
            self.pending_orders[intent_key]["error"] = _safe_error_summary(exc)
            self.recovery_required = True
            self._persist_state()
            raise

        self.pending_orders[intent_key]["status"] = "response_received"
        self.pending_orders[intent_key]["order_id"] = result.get("order_id")
        self.pending_orders[intent_key]["execution"] = {
            key: result.get(key)
            for key in ("status", "executed_qty", "executed_quantity", "executed_price")
            if result.get(key) is not None
        }
        self._persist_state()
        return result, intent_key

    def _cancel_unfilled_entry_remainder(
        self, symbol: str, order: Dict[str, Any], intent_key: str
    ) -> Dict[str, Any]:
        """Cancel an open entry remainder and reconcile its final executed quantity."""
        status = str(order.get("status") or "").strip().lower().replace(" ", "_")
        if status not in {"open", "new", "partially_filled", "partial"}:
            return order

        pending = self.pending_orders.get(intent_key)
        if pending is None:
            self.recovery_required = True
            self._persist_state()
            return order
        order_id = order.get("order_id")
        if not order_id:
            self.recovery_required = True
            pending["status"] = "cancel_unknown"
            pending["error"] = "Open entry has no exchange order ID."
            self._persist_state()
            return order

        try:
            self.exchange.cancel_order(symbol, str(order_id))
            final_order = self.exchange.get_order_status(symbol, str(order_id))
            if not isinstance(final_order, dict):
                raise RuntimeError("Exchange returned a malformed final order status.")
            final_status = str(final_order.get("status") or "").strip().lower().replace(" ", "_")
            if final_status in {
                "", "not_found", "unknown", "open", "new",
                "partially_filled", "partial",
            }:
                raise RuntimeError(
                    f"Order remainder is not confirmed canceled (status={final_status or 'missing'})."
                )
            order = final_order
            pending["status"] = "entry_final_status_confirmed"
            pending["execution"] = {
                key: order.get(key)
                for key in ("status", "executed_qty", "executed_quantity", "executed_price")
                if order.get(key) is not None
            }
            self._persist_state()
        except Exception as exc:
            self.recovery_required = True
            pending["status"] = "cancel_or_final_status_unknown"
            pending["error"] = _safe_error_summary(exc)
            self._persist_state()
            logger.critical(
                "Could not confirm cancellation/final fill for entry %s (%s); "
                "tracking only the observed fill under recovery lock.",
                symbol, order_id,
            )
        return order

    def _install_exchange_protection(self, symbol: str, position: Dict[str, Any]) -> None:
        """Install and durably record exchange-side protection before normal operation."""
        if str(getattr(self.config, "exchange", "")).lower() != "binance":
            return
        # Legacy test doubles/config snapshots without an explicit environment
        # retain the historical Testnet-only OCO default. Production requires
        # the explicit testnet=False field from a validated BotConfig.
        is_testnet = bool(getattr(self.config, "testnet", True))
        installer_name = (
            "place_protective_oco"
            if is_testnet else "place_production_protective_oco"
        )
        installer = getattr(self.exchange, installer_name, None)
        if not callable(installer):
            self.recovery_required = True
            position["protection_status"] = "unsupported"
            self._persist_state()
            raise RuntimeError("Binance OCO protection adapter is unavailable; trading halted.")

        client_id = "cs-oco-" + uuid.uuid4().hex[:20]
        intent_key = f"protection-intent-{client_id}"
        self.pending_orders[intent_key] = {
            "symbol": symbol,
            "side": "sell",
            "client_order_id": client_id,
            "status": "protection_submitting",
            "created_at": datetime.now().isoformat(),
            "kind": "binance_spot_oco",
        }
        position["protection_status"] = "submitting"
        position["protection_client_order_id"] = client_id
        persisted = self._persist_state()
        if not persisted:
            self.pending_orders[intent_key]["status"] = "protection_intent_persistence_failed"
            raise RuntimeError("Could not durably persist the OCO intent; no exchange request was sent.")
        try:
            result = installer(
                symbol=symbol,
                quantity=float(position["quantity"]),
                stop_price=float(position["stop_loss"]),
                take_profit_price=float(position["take_profit"]),
                client_order_id=client_id,
            )
            list_id = result.get("order_list_id")
            if not list_id:
                raise RuntimeError("Binance did not confirm an OCO order-list ID.")
            list_status = str(result.get("status") or "").upper()
            if list_status != "EXECUTING":
                raise RuntimeError(
                    "Binance OCO was not confirmed active "
                    f"(reported status: {list_status or 'UNKNOWN'}); reconciliation required."
                )

            # An EXECUTING list response alone is not sufficient evidence that
            # both protective child orders are live. Query each child by its
            # exchange ID before marking the position protected.
            status_method = (
                "get_protective_oco_status"
                if is_testnet else "get_production_protective_oco_status_readonly"
            )
            status_reader = getattr(self.exchange, status_method, None)
            if not callable(status_reader):
                raise RuntimeError("Binance OCO child-order status verification is unavailable.")
            snapshot = status_reader(symbol, str(list_id))
            if not isinstance(snapshot, dict):
                raise RuntimeError("Binance OCO status query returned a malformed response.")
            snapshot_status = str(
                snapshot.get("listOrderStatus") or snapshot.get("listStatusType") or ""
            ).upper()
            if snapshot_status != "EXECUTING":
                raise RuntimeError(
                    "Binance OCO list is not confirmed EXECUTING in the status snapshot."
                )
            children = snapshot.get("child_order_statuses")
            if not isinstance(children, list) or len(children) != 2:
                raise RuntimeError(
                    "Binance OCO must expose exactly two verifiable protective child orders."
                )
            child_ids = []
            for child in children:
                if not isinstance(child, dict):
                    raise RuntimeError("Binance OCO returned a malformed child-order status.")
                child_id = str(child.get("order_id") or "").strip()
                child_status = str(child.get("status") or "").upper()
                child_symbol = child.get("symbol")
                try:
                    child_filled = float(child.get("executed_qty") or 0.0)
                except (TypeError, ValueError):
                    raise RuntimeError("Binance OCO child fill quantity is unverifiable.")
                if (
                    not child_id
                    or child_status != "NEW"
                    or not is_valid_number(child_filled)
                    or child_filled != 0
                    or not child_symbol
                    or str(child_symbol).replace("/", "").replace("-", "").upper()
                    != str(symbol).replace("/", "").replace("-", "").upper()
                ):
                    raise RuntimeError(
                        "Binance OCO child orders are not both confirmed NEW, unfilled, "
                        "and matched to the position symbol."
                    )
                child_ids.append(child_id)
            if len(set(child_ids)) != 2:
                raise RuntimeError("Binance OCO child-order IDs are missing or duplicated.")
        except Exception as exc:
            self.pending_orders[intent_key]["status"] = "protection_submission_unknown"
            self.pending_orders[intent_key]["error"] = _safe_error_summary(exc)
            position["protection_status"] = "unknown"
            self.recovery_required = True
            self._persist_state()
            logger.critical(
                "Exchange protection for %s is unconfirmed; new trading is blocked.",
                symbol,
            )
            raise

        position["protection_order_list_id"] = str(list_id)
        position["protection_child_order_ids"] = child_ids
        position["protection_status"] = "active"
        position["dynamic_stop_management"] = "disabled_static_exchange_oco"
        position["protection_confirmed_at"] = datetime.now().isoformat()
        self.pending_orders.pop(intent_key, None)
        self._persist_state()
        logger.info("Binance OCO protection confirmed for %s (list %s).", symbol, list_id)

    def _init_exchange(self) -> None:
        # Validate even direct calls that bypass the normal initialization path.
        config_errors = validate_config(self.config)
        if config_errors:
            raise RuntimeError(f"Invalid bot configuration: {config_errors[0]}")
        exchange_id = (
            getattr(self.config, "exchange", "") or "simulator"
        ).strip().lower()
        quote = (
            getattr(self.config, "quote_currency", "USDT") or "USDT"
        ).strip().upper()

        if exchange_id == "simulator":
            from .exchange_simulator import SimulatorClient
            self.exchange = SimulatorClient(
                quote_currency    = quote,
                symbols           = getattr(self.config, "trading_pairs", []),
                # v3.3: اطمینان از هماهنگی interval تاریخچه با کانفیگ
                history_interval  = getattr(self.config, "candle_interval", "15m"),
                # v3.3: کارمزد واقعی از کانفیگ
                fee_rate          = getattr(self.config, "trading_fee_pct", 0.1) / 100.0,
                state_file        = str(self.state_file.with_name("simulator_exchange_state.json")),
            )
        else:
            # Real-money execution is intentionally blocked until durable
            # position recovery, exchange-native protective orders, and startup
            # reconciliation are implemented and covered by integration tests.
            if not bool(getattr(self.config, "testnet", False)):
                raise RuntimeError(
                    "Live trading is disabled: durable position recovery, "
                    "exchange-side stop protection, and exchange reconciliation "
                    "are not yet implemented. Use the simulator or exchange testnet."
                )
            if exchange_id != "binance":
                raise RuntimeError(
                    "Exchange testnet trading is currently restricted to Binance Spot "
                    "because native protective OCO orders are only implemented there."
                )
            from .exchange_ccxt import CCXTClient
            self.exchange = CCXTClient(
                exchange_id = exchange_id,
                api_key     = self.config.api_key,
                api_secret  = self.config.api_secret,
                testnet     = self.config.testnet,
                futures     = False,
                quote_currency = quote,
            )

        try:
            self.starting_balance = float(self.exchange.get_balance(quote))
            self.current_balance  = self.starting_balance
            logger.info("Starting balance: %.2f %s", self.starting_balance, quote)
        except Exception as e:
            logger.warning("Could not fetch initial balance (%s); details redacted.", _safe_error_summary(e))

    # ──────────────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────────────

    def start_recovery_monitor(self) -> bool:
        """Start only the authenticated Binance Spot stream while recovery remains locked."""
        with self.lock:
            if not self.recovery_required:
                raise RuntimeError("Recovery monitor can only start while an exchange recovery lock is active.")
            if str(getattr(self.config, "exchange", "")).lower() != "binance":
                raise RuntimeError("Recovery stream monitoring is available for Binance Spot only.")
            if bool(getattr(self.config, "futures", False)):
                raise RuntimeError("Binance Futures recovery monitoring is disabled.")
            if not getattr(self.config, "api_key", "") or not getattr(self.config, "api_secret", ""):
                raise RuntimeError("Binance Spot API credentials are required for recovery monitoring.")
            if self._binance_user_stream_client is None:
                stream_class = (
                    BinanceSpotTestnetUserStream
                    if bool(getattr(self.config, "testnet", False))
                    else BinanceSpotProductionUserStream
                )
                self._binance_user_stream_client = stream_class(
                    api_key=self.config.api_key,
                    api_secret=self.config.api_secret,
                    on_event=self.handle_binance_user_stream_event,
                    on_connected=self.mark_binance_user_stream_connected,
                    on_disconnected=self.mark_binance_user_stream_disconnected,
                )
            client = self._binance_user_stream_client
        client.start()
        return True

    def start(self) -> None:
        with self.lock:
            if self.recovery_required:
                raise RuntimeError(
                    "Trading is blocked until persisted positions/orders are "
                    "manually reconciled against the exchange."
                )
            if self.running:
                return
            self._require_bot_access()
            self._stop_event.clear()
            self.running = True
            if str(getattr(self.config, "exchange", "")).lower() == "binance":
                if not getattr(self.config, "api_key", "") or not getattr(self.config, "api_secret", ""):
                    self.running = False
                    raise RuntimeError("Binance Spot user stream requires API credentials.")
                if self._binance_user_stream_client is None:
                    stream_class = (
                        BinanceSpotTestnetUserStream
                        if bool(getattr(self.config, "testnet", False))
                        else BinanceSpotProductionUserStream
                    )
                    self._binance_user_stream_client = stream_class(
                        api_key=self.config.api_key,
                        api_secret=self.config.api_secret,
                        on_event=self.handle_binance_user_stream_event,
                        on_connected=self.mark_binance_user_stream_connected,
                        on_disconnected=self.mark_binance_user_stream_disconnected,
                    )
                self._binance_user_stream_client.start()
            self.thread  = threading.Thread(
                target=self._run_loop_guarded,
                daemon=True,
                name="TradingBot-Loop",
            )
            self.thread.start()
            logger.info("🚀 SmartBot Engine Started (Spot Only)")

    def stop(self) -> None:
        with self.lock:
            was_running = self.running
            self.running = False
            self._stop_event.set()
            stream_client = getattr(self, "_binance_user_stream_client", None)
            self._binance_user_stream_client = None
        if stream_client is not None:
            stream_client.stop(timeout=5)
        if (
            self.thread
            and self.thread.is_alive()
            and self.thread != threading.current_thread()
        ):
            self.thread.join(timeout=10)
        if not was_running and stream_client is None:
            return
        # Never discard exchange-related state on stop. Positions may still be
        # open on the exchange; clearing this cache would make them invisible.
        with self.lock:
            open_positions = len(self.positions)
            pending = len(self.pending_orders)
            self._last_entry_attempt_ts.clear()
        self._persist_state()
        if open_positions or pending:
            logger.critical(
                "Bot stopped with %d tracked position(s) and %d pending order(s). "
                "They were retained in memory; verify/reconcile them on the exchange. "
                "Do not assume they were closed.",
                open_positions, pending,
            )
        logger.info("⏹️ SmartBot Engine Stopped")

    def get_status(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "running":         self.running,
                "positions":       dict(self.positions),
                "current_balance": self.current_balance,
                "total_pnl":       self.total_pnl,
                "open_count":      len(self.positions),
                "pending_count":   len(self.pending_orders),
                "recovery_required": self.recovery_required,
                "emergency_stop": bool(getattr(self, "emergency_stop", False)),
                "emergency_stop_reason": str(getattr(self, "emergency_stop_reason", "")),
                "daily_risk_date": getattr(self, "daily_risk_date", None),
                "daily_start_equity": getattr(self, "daily_start_equity", None),
                "state_file": str(self.state_file),
                "recovery_report_available": self.recovery_report is not None,
                "recovery_report_complete": (
                    bool(self.recovery_report.get("complete"))
                    if self.recovery_report else False
                ),
                "binance_user_stream": {
                    "connected": bool(getattr(self, "binance_user_stream_state", {}).get("connected")),
                    "connected_at": getattr(self, "binance_user_stream_state", {}).get("connected_at"),
                    "last_error": getattr(self, "binance_user_stream_state", {}).get("last_error"),
                    "last_event_at": getattr(self, "binance_user_stream_state", {}).get("last_event_at"),
                    "last_disconnect_at": getattr(self, "binance_user_stream_state", {}).get("last_disconnect_at"),
                    "needs_rest_reconciliation": bool(
                        getattr(self, "binance_user_stream_state", {}).get("needs_rest_reconciliation")
                    ),
                },
            }


    def mark_binance_user_stream_connected(self) -> None:
        """Record a transport's successful authenticated subscription callback."""
        if (
            str(getattr(self.config, "exchange", "")).lower() != "binance"
            or bool(getattr(self.config, "futures", False))
        ):
            raise RuntimeError("User Data Stream integration supports Binance Spot only.")
        self.binance_user_stream_state["connected"] = True
        self.binance_user_stream_state["connected_at"] = datetime.now().isoformat()
        self.binance_user_stream_state["last_error"] = None
        # A socket reconnect proves transport authentication only. It cannot
        # establish what happened in the account while events were missed:
        # manual orders, external fills, and balance changes may be unknown.
        # Preserve every disconnect gap and require the separate recovery
        # workflow even when local positions and intents are currently empty.
        if self.binance_user_stream_state.get("needs_rest_reconciliation"):
            self.recovery_required = True
        self._persist_state()

    def mark_binance_user_stream_disconnected(self, reason: str = "connection_lost") -> None:
        """Fail closed on stream loss; REST reconciliation is required before resume."""
        self.binance_user_stream_state = mark_user_stream_disconnected(
            self.binance_user_stream_state, reason
        )
        # Any authenticated stream gap can hide manual activity or fills,
        # even when this process currently tracks no positions or intents.
        self.recovery_required = True
        self._persist_state()

    def handle_binance_user_stream_event(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Accept a decoded stream event as evidence, never as a position mutation."""
        if (
            str(getattr(self.config, "exchange", "")).lower() != "binance"
            or bool(getattr(self.config, "futures", False))
        ):
            raise RuntimeError("User Data Stream integration supports Binance Spot only.")
        # Persist the raw decoded event before it can affect the in-memory reducer.
        # If durable append fails, lock recovery and do not process the event.
        try:
            self.binance_user_stream_journal.append(payload)
        except (JournalIntegrityError, OSError, TypeError, ValueError) as exc:
            self.recovery_required = True
            self.binance_user_stream_state["needs_rest_reconciliation"] = True
            self.binance_user_stream_state["last_error"] = (
                "durable_event_journal_failure: " + _safe_error_summary(exc)
            )
            self._persist_state()
            raise RuntimeError(
                "Binance user-stream event was not processed because its durable journal append failed; trading remains blocked."
            ) from exc

        updated, result = ingest_user_stream_event(
            self.binance_user_stream_state, payload
        )
        self.binance_user_stream_state = updated
        if not result.get("accepted"):
            self._persist_state()
            return result

        event_type = result.get("event_type")
        if event_type in {"eventStreamTerminated", "serverShutdown"}:
            self.mark_binance_user_stream_disconnected(
                "exchange_" + str(event_type)
            )
            return result

        # Only the transport on_connected callback may establish an authenticated
        # socket state. A queued/late event can arrive after disconnect and must
        # never resurrect the connection flag or bypass the entry guard.
        order_list_id = str(result.get("order_list_id") or "")
        tracked_list_ids = {
            str(position.get("protection_order_list_id") or "")
            for position in self.positions.values()
        }
        pending_order_ids = {
            str(item.get("order_id") or "")
            for item in self.pending_orders.values()
        }
        pending_client_ids = {
            str(item.get("client_order_id") or "")
            for item in self.pending_orders.values()
        }
        event = payload.get("event") if isinstance(payload, dict) and isinstance(
            payload.get("event"), dict
        ) else payload
        event_order_id = str(event.get("i") or "") if isinstance(event, dict) else ""
        event_client_id = str(event.get("c") or "") if isinstance(event, dict) else ""
        event_symbol = str(event.get("s") or "").replace("/", "").upper() if isinstance(event, dict) else ""
        # Every account order/list/balance event can represent external activity
        # or a fill that changes the account snapshot. Until the automatic REST
        # reconciler is independently verified, keep entries locked for review.
        relevant = event_type in {
            "executionReport", "listStatus", "outboundAccountPosition",
            "balanceUpdate", "externalLockUpdate",
        } or bool(
            (order_list_id and order_list_id in tracked_list_ids)
            or event_order_id in pending_order_ids
            or event_client_id in pending_client_ids
        )
        if relevant:
            self.binance_user_stream_state["needs_rest_reconciliation"] = True
            self.recovery_required = True
            for position in self.positions.values():
                if str(position.get("protection_order_list_id") or "") == order_list_id:
                    position["protection_status"] = "stream_event_pending_rest_reconciliation"
            self._persist_state()
            result["requires_reconciliation"] = True
            result["recovery_required"] = True
        else:
            self._persist_state()
        return result

    def inspect_recovery(self) -> Dict[str, Any]:
        """
        Read-only reconciliation snapshot. This method never clears local state,
        cancels orders, or resumes trading. An operator must decide what each
        exchange-side order/fill represents before exposure can be changed.
        """
        if not hasattr(self, "binance_user_stream_state"):
            self.binance_user_stream_state = new_user_stream_state()
        if not self.recovery_required:
            report = {
                "complete": True,
                "recovery_required": False,
                "automatic_clear": False,
                "positions": [],
                "pending_orders": [],
                "errors": [],
            }
            self.recovery_report = report
            return report

        errors: List[str] = []
        balances: Dict[str, float] = {}
        balance_snapshot: Dict[str, Dict[str, float]] = {}
        open_orders: List[Dict[str, Any]] = []
        history: List[Dict[str, Any]] = []

        try:
            snapshot_reader = getattr(self.exchange, "get_balance_snapshot", None)
            if callable(snapshot_reader):
                balance_snapshot = snapshot_reader()
                balances = balance_snapshot.get("free", {}) or {}
            else:
                balances = self.exchange.get_balances()
                balance_snapshot = {"free": balances, "used": {}, "total": balances}
        except Exception as exc:
            errors.append(f"Balance query failed ({_safe_error_summary(exc)}).")

        try:
            open_orders = self.exchange.get_open_orders()
        except Exception as exc:
            errors.append(f"Open-order query failed ({_safe_error_summary(exc)}).")

        symbols = sorted(
            {
                str(item.get("symbol"))
                for item in self.pending_orders.values()
                if item.get("symbol")
            }
            | {str(symbol) for symbol in self.positions}
        )
        for symbol in symbols:
            try:
                history.extend(self.exchange.get_order_history(symbol, limit=100))
            except Exception as exc:
                errors.append(
                    f"Order history query failed for {symbol} ({_safe_error_summary(exc)})." 
                )

        protective_lists: List[Dict[str, Any]] = []
        protective_lists_available = True
        is_binance = str(getattr(self.config, "exchange", "")).lower() == "binance"
        is_testnet = bool(getattr(self.config, "testnet", True))
        if is_binance:
            try:
                if is_testnet:
                    protective_lists = self.exchange.get_open_protective_ocos()
                else:
                    production_reader = getattr(
                        self.exchange, "get_open_production_protective_ocos_readonly", None
                    )
                    if not callable(production_reader):
                        raise RuntimeError(
                            "Read-only Binance Production OCO list query is unsupported"
                        )
                    protective_lists = production_reader()
            except Exception as exc:
                protective_lists_available = False
                errors.append(f"Open protective OCO query failed ({_safe_error_summary(exc)}).")

        # Cross-check the exchange's complete open OCO list against the
        # protective list IDs recorded for tracked positions. A per-ID status
        # lookup alone cannot reveal extra/orphaned lists or list/symbol drift.
        def normalize_market_symbol(value: Any) -> str:
            return "".join(ch for ch in str(value or "").upper() if ch.isalnum())

        open_oco_by_id: Dict[str, List[Dict[str, Any]]] = {}
        for oco in protective_lists:
            oco_id = str(oco.get("orderListId") or oco.get("order_list_id") or "")
            if oco_id:
                open_oco_by_id.setdefault(oco_id, []).append(oco)

        expected_oco_ids: Dict[str, List[str]] = {}
        for tracked_symbol, tracked_position in self.positions.items():
            tracked_id = str(tracked_position.get("protection_order_list_id") or "")
            if tracked_id:
                expected_oco_ids.setdefault(tracked_id, []).append(str(tracked_symbol))

        oco_list_errors: List[str] = []
        for list_id, rows in open_oco_by_id.items():
            if len(rows) > 1:
                oco_list_errors.append(
                    f"Exchange returned duplicate open protective OCO ID {list_id}"
                )
            if list_id not in expected_oco_ids:
                oco_list_errors.append(
                    f"Untracked open protective OCO list found on exchange: {list_id}"
                )
        for list_id, tracked_symbols in expected_oco_ids.items():
            if len(tracked_symbols) > 1:
                oco_list_errors.append(
                    f"Protective OCO ID {list_id} is assigned to multiple tracked positions"
                )
        errors.extend(oco_list_errors)

        untracked_open_ocos = [
            {
                "order_list_id": list_id,
                "symbol": rows[0].get("symbol"),
                "status": rows[0].get("listOrderStatus") or rows[0].get("listStatusType"),
                "tracked_position_match": False,
                "operator_review_required": True,
            }
            for list_id, rows in open_oco_by_id.items()
            if list_id not in expected_oco_ids
        ]

        known_orders = list(open_orders) + list(history)
        pending_report: List[Dict[str, Any]] = []
        for key, item in self.pending_orders.items():
            client_id = str(item.get("client_order_id") or "")
            order_id = str(item.get("order_id") or "")
            matches = []
            for order in known_orders:
                raw = order.get("raw") or {}
                raw_info = raw.get("info") if isinstance(raw, dict) else {}
                raw_info = raw_info if isinstance(raw_info, dict) else {}
                candidate_client = str(
                    order.get("client_order_id")
                    or raw.get("clientOrderId")
                    or raw_info.get("clientOrderId")
                    or raw_info.get("clientOrderID")
                    or ""
                )
                candidate_id = str(order.get("order_id") or "")
                if (client_id and candidate_client == client_id) or (
                    order_id and candidate_id == order_id
                ):
                    matches.append(order)

            if not matches and order_id:
                try:
                    status_order = self.exchange.get_order_status(
                        str(item.get("symbol") or ""), order_id
                    )
                    if status_order:
                        matches.append(status_order)
                except Exception as exc:
                    errors.append(
                        f"Order-status query failed for {item.get('symbol')} ({_safe_error_summary(exc)})." 
                    )

            if len(matches) == 1:
                matched = matches[0]
                pending_report.append({
                    "local_key": key,
                    "match": "exact_exchange_order_match",
                    "order_id": matched.get("order_id"),
                    "client_order_id": client_id or None,
                    "symbol": matched.get("symbol") or item.get("symbol"),
                    "side": matched.get("side") or item.get("side"),
                    "status": matched.get("status"),
                    "executed_qty": matched.get("executed_qty"),
                    "executed_price": matched.get("executed_price"),
                })
            elif len(matches) > 1:
                pending_report.append({
                    "local_key": key,
                    "match": "ambiguous_multiple_exchange_orders",
                    "match_count": len(matches),
                })
            else:
                pending_report.append({
                    "local_key": key,
                    "match": "not_found_in_returned_orders",
                    "symbol": item.get("symbol"),
                    "client_order_id": client_id or None,
                    "order_id": order_id or None,
                })

        position_report: List[Dict[str, Any]] = []
        quote = str(getattr(self.config, "quote_currency", "USDT")).upper()
        for symbol, position in self.positions.items():
            base = str(symbol).split("/", 1)[0].split(":", 1)[0].upper()
            protection_id = str(position.get("protection_order_list_id") or "")
            protection_report: Dict[str, Any] = {
                "expected_order_list_id": protection_id or None,
                "status": "not_recorded" if not protection_id else "unverified",
                "verified": False,
            }
            if str(getattr(self.config, "exchange", "")).lower() == "binance":
                if not protection_id:
                    errors.append(f"No recorded protective OCO ID for tracked position {symbol}")
                    protection_report["status"] = "not_recorded"
                else:
                    status_method = (
                        "get_protective_oco_status"
                        if is_testnet
                        else "get_production_protective_oco_status_readonly"
                    )
                    status_reader = getattr(self.exchange, status_method, None)
                    if not callable(status_reader):
                        protection_report["status"] = "status_api_unsupported"
                        errors.append(f"Protective OCO status query unsupported for {symbol}")
                    else:
                        try:
                            raw_status = status_reader(symbol, protection_id)
                            returned_id = str(raw_status.get("orderListId") or "")
                            list_status = str(
                                raw_status.get("listOrderStatus")
                                or raw_status.get("listStatusType")
                                or "UNKNOWN"
                            ).upper()
                            matching_open_rows = open_oco_by_id.get(protection_id, [])
                            open_list_present = (
                                len(matching_open_rows) == 1
                                if protective_lists_available else None
                            )
                            exchange_symbol = (
                                raw_status.get("symbol")
                                or (matching_open_rows[0].get("symbol") if matching_open_rows else None)
                            )
                            symbol_matches = (
                                normalize_market_symbol(exchange_symbol)
                                == normalize_market_symbol(symbol)
                                if exchange_symbol else None
                            )
                            child_orders = raw_status.get("child_order_statuses") or []
                            child_ids = [
                                str(item.get("order_id") or "")
                                for item in child_orders
                            ]
                            child_statuses = [
                                str(item.get("status") or "UNKNOWN").upper()
                                for item in child_orders
                            ]
                            child_symbols_match = all(
                                not item.get("symbol")
                                or normalize_market_symbol(item.get("symbol"))
                                == normalize_market_symbol(symbol)
                                for item in child_orders
                            )
                            child_ids_valid = (
                                len(child_orders) == 2
                                and all(child_ids)
                                and len(set(child_ids)) == 2
                            )
                            child_states_known = (
                                child_ids_valid
                                and all(
                                    state in {
                                        "NEW", "PARTIALLY_FILLED", "FILLED",
                                        "CANCELED", "CANCELLED", "EXPIRED", "REJECTED",
                                    }
                                    for state in child_statuses
                                )
                                and not any(item.get("query_error") for item in child_orders)
                            )
                            terminal_states = {"CANCELED", "CANCELLED", "EXPIRED", "REJECTED"}
                            filled_indexes = [
                                index for index, state in enumerate(child_statuses)
                                if state == "FILLED"
                            ]
                            sibling_live_after_fill = any(
                                state in {"NEW", "PARTIALLY_FILLED"}
                                for index, state in enumerate(child_statuses)
                                if filled_indexes and index not in filled_indexes
                            )
                            partial_fill = any(
                                state == "PARTIALLY_FILLED" for state in child_statuses
                            )
                            completed_fill = (
                                len(filled_indexes) == 1
                                and all(
                                    state == "FILLED" or state in terminal_states
                                    for state in child_statuses
                                )
                            )
                            children_active = (
                                child_states_known
                                and child_statuses == ["NEW", "NEW"]
                            )
                            stream_state = getattr(self, "binance_user_stream_state", {}) or {}
                            stream_symbol = normalize_market_symbol(symbol)
                            stream_list_event = (
                                (stream_state.get("order_lists") or {}).get(
                                    f"{stream_symbol}:{protection_id}"
                                )
                            )
                            stream_child_events = [
                                (stream_state.get("orders") or {}).get(
                                    f"{stream_symbol}:{child_id}"
                                )
                                for child_id in child_ids
                            ]
                            stream_event_mismatches = []
                            if stream_list_event:
                                stream_list_status = str(
                                    stream_list_event.get("status") or "UNKNOWN"
                                ).upper()
                                if stream_list_event.get("conflict") or (
                                    stream_list_status not in {"UNKNOWN", list_status}
                                ):
                                    stream_event_mismatches.append({
                                        "kind": "order_list_status",
                                        "stream": stream_list_status,
                                        "rest": list_status,
                                    })
                            for index, stream_order in enumerate(stream_child_events):
                                if not stream_order:
                                    continue
                                stream_status = str(
                                    stream_order.get("status") or "UNKNOWN"
                                ).upper()
                                rest_status = child_statuses[index]
                                if stream_order.get("conflict") or (
                                    stream_status not in {"UNKNOWN", rest_status}
                                ):
                                    stream_event_mismatches.append({
                                        "kind": "child_order_status",
                                        "order_id": child_ids[index],
                                        "stream": stream_status,
                                        "rest": rest_status,
                                    })
                            stream_events_consistent = not stream_event_mismatches
                            active = (
                                returned_id == protection_id
                                and list_status == "EXECUTING"
                                and open_list_present is True
                                and symbol_matches is not False
                                and child_symbols_match
                                and children_active
                                and stream_events_consistent
                            )
                            execution_state = "unknown"
                            if stream_event_mismatches:
                                execution_state = "stream_rest_status_mismatch"
                            elif not child_states_known:
                                execution_state = "child_state_unknown"
                            elif sibling_live_after_fill:
                                execution_state = "sibling_live_after_fill"
                            elif completed_fill:
                                execution_state = "completed_fill_pending_position_reconciliation"
                            elif partial_fill:
                                execution_state = "partial_fill_operator_review_required"
                            elif children_active:
                                execution_state = "both_children_open"
                            elif all(state in terminal_states for state in child_statuses):
                                execution_state = "both_children_terminal_without_fill"
                            protection_report.update({
                                "returned_order_list_id": returned_id or None,
                                "status": list_status,
                                "verified": returned_id == protection_id,
                                "active": active,
                                "present_in_open_oco_lists": open_list_present,
                                "exchange_symbol": exchange_symbol,
                                "symbol_matches": symbol_matches,
                                "child_orders": child_orders,
                                "child_order_ids_valid": child_ids_valid,
                                "child_symbols_match": child_symbols_match,
                                "stream_order_list_event": stream_list_event,
                                "stream_child_order_events": [
                                    item for item in stream_child_events if item
                                ],
                                "stream_event_mismatches": stream_event_mismatches,
                                "execution_state": execution_state,
                                "orders": raw_status.get("orders") or raw_status.get("orderReports") or [],
                            })
                            if returned_id != protection_id:
                                errors.append(f"Protective OCO ID mismatch for {symbol}")
                            elif protective_lists_available and open_list_present is False:
                                errors.append(
                                    f"Recorded protective OCO for {symbol} is absent from the exchange open-list snapshot"
                                )
                            elif symbol_matches is False or not child_symbols_match:
                                errors.append(
                                    f"Protective OCO symbol mismatch for {symbol}: exchange returned {exchange_symbol}"
                                )
                            elif stream_event_mismatches:
                                errors.append(
                                    f"Binance user-stream and REST order states disagree for {symbol}"
                                )
                            elif sibling_live_after_fill:
                                errors.append(
                                    f"Protective OCO for {symbol} has a filled child while its sibling remains live"
                                )
                            elif completed_fill:
                                errors.append(
                                    f"Protective OCO for {symbol} completed a fill; tracked position requires operator reconciliation"
                                )
                            elif partial_fill:
                                errors.append(
                                    f"Protective OCO for {symbol} has a partial child fill; residual exposure requires operator review"
                                )
                            elif not child_states_known:
                                errors.append(
                                    f"Protective OCO child order states are incomplete or ambiguous for {symbol}"
                                )
                            elif not active:
                                errors.append(
                                    f"Protective OCO for {symbol} is not confirmed active in both list and child-order snapshots (status={list_status})"
                                )
                        except Exception as exc:
                            protection_report["status"] = "query_failed"
                            protection_report["error"] = _safe_error_summary(exc)
                            errors.append(
                                f"Protective OCO status query failed for {symbol} ({_safe_error_summary(exc)})." 
                            )
            entry_order_id = str(position.get("entry_order_id") or "")
            entry_client_order_id = str(position.get("entry_client_order_id") or "")
            entry_matches = []
            for historical_order in history:
                raw = historical_order.get("raw") or {}
                raw_info = raw.get("info") if isinstance(raw, dict) else {}
                raw_info = raw_info if isinstance(raw_info, dict) else {}
                historical_client_id = str(
                    historical_order.get("client_order_id")
                    or raw.get("clientOrderId")
                    or raw_info.get("clientOrderId")
                    or raw_info.get("clientOrderID")
                    or ""
                )
                id_match = bool(
                    entry_order_id
                    and str(historical_order.get("order_id") or "") == entry_order_id
                )
                client_match = bool(
                    entry_client_order_id
                    and historical_client_id == entry_client_order_id
                )
                if id_match or client_match:
                    entry_matches.append(historical_order)

            entry_order_report = {
                "status": "not_recorded" if not (entry_order_id or entry_client_order_id) else "not_found_in_recent_history",
                "order_id": entry_order_id or None,
                "client_order_id": entry_client_order_id or None,
                "verified": False,
                "operator_review_required": True,
            }
            if len(entry_matches) == 1:
                matched_entry = entry_matches[0]
                exchange_symbol = matched_entry.get("symbol")
                exchange_side = str(matched_entry.get("side") or "").lower()
                symbol_matches = (
                    normalize_market_symbol(exchange_symbol)
                    == normalize_market_symbol(symbol)
                    if exchange_symbol else False
                )
                side_matches = exchange_side == "buy"
                recorded_entry_qty = position.get("entry_executed_qty")
                exchange_entry_qty = (
                    matched_entry.get("executed_qty")
                    if matched_entry.get("executed_qty") is not None
                    else matched_entry.get("executed_quantity")
                )
                quantity_matches = None
                try:
                    recorded_qty_value = float(recorded_entry_qty)
                    exchange_qty_value = float(exchange_entry_qty)
                    if (
                        is_valid_number(recorded_qty_value)
                        and recorded_qty_value > 0
                        and is_valid_number(exchange_qty_value)
                        and exchange_qty_value > 0
                    ):
                        tolerance = max(
                            1e-12,
                            max(abs(recorded_qty_value), abs(exchange_qty_value)) * 1e-8,
                        )
                        quantity_matches = (
                            abs(recorded_qty_value - exchange_qty_value) <= tolerance
                        )
                except (TypeError, ValueError):
                    pass
                identity_matches = symbol_matches and side_matches
                verified = identity_matches and quantity_matches is True
                if verified:
                    entry_status = "matched"
                elif not identity_matches:
                    entry_status = "identity_mismatch"
                elif quantity_matches is False:
                    entry_status = "entry_quantity_mismatch"
                else:
                    entry_status = "entry_quantity_unverifiable"
                entry_order_report.update({
                    "status": entry_status,
                    "exchange_symbol": exchange_symbol,
                    "exchange_side": exchange_side,
                    "executed_qty": matched_entry.get("executed_qty"),
                    "recorded_entry_executed_qty": recorded_entry_qty,
                    "exchange_entry_executed_qty": exchange_entry_qty,
                    "quantity_matches": quantity_matches,
                    "executed_price": matched_entry.get("executed_price"),
                    "exchange_status": matched_entry.get("status"),
                    "symbol_matches": symbol_matches,
                    "side_matches": side_matches,
                    "verified": verified,
                    "operator_review_required": not verified,
                })
                if not identity_matches:
                    errors.append(f"Entry order identity mismatch for tracked position {symbol}")
                elif quantity_matches is False:
                    errors.append(f"Entry executed quantity mismatch for tracked position {symbol}")
                elif quantity_matches is None:
                    errors.append(f"Entry executed quantity could not be verified for tracked position {symbol}")
            elif len(entry_matches) > 1:
                entry_order_report.update({
                    "status": "ambiguous_multiple_history_matches",
                    "match_count": len(entry_matches),
                })
                errors.append(f"Multiple historical entry orders match tracked position {symbol}")
            elif entry_order_id or entry_client_order_id:
                errors.append(f"Recorded entry order for {symbol} was not found in recent exchange history")

            position_report.append({
                "symbol": symbol,
                "entry_order": entry_order_report,
                "local_quantity": position.get("quantity"),
                "exchange_free_base_balance": balance_snapshot.get("free", {}).get(base),
                "exchange_locked_base_balance": balance_snapshot.get("used", {}).get(base),
                "exchange_total_base_balance": balance_snapshot.get("total", {}).get(base),
                "base_asset": base,
                "protective_oco": protection_report,
                "balance_is_attributable_to_bot": False,
                "note": (
                    "Free, locked and total Spot balances are observations only. "
                    "They may include manually held assets or other strategies; "
                    "a balance match does not prove ownership or trade attribution."
                ),
            })

        # Every currently open exchange order must be attributable to a local
        # pending intent or to a tracked position's recorded protective OCO.
        # Unknown/manual orders are reported for operator review; they are never
        # canceled or adopted automatically.
        tracked_order_ids: Dict[str, Dict[str, Any]] = {}
        tracked_client_ids: Dict[str, Dict[str, Any]] = {}
        for local_key, local_item in self.pending_orders.items():
            local_order_id = str(local_item.get("order_id") or "")
            local_client_id = str(local_item.get("client_order_id") or "")
            if local_order_id:
                tracked_order_ids[local_order_id] = {
                    "source": "pending_intent",
                    "local_key": local_key,
                    "symbol": local_item.get("symbol"),
                    "side": local_item.get("side"),
                    "order_id": local_order_id or None,
                    "client_order_id": local_client_id or None,
                }
            if local_client_id:
                tracked_client_ids[local_client_id] = {
                    "source": "pending_intent",
                    "local_key": local_key,
                    "symbol": local_item.get("symbol"),
                    "side": local_item.get("side"),
                    "order_id": local_order_id or None,
                    "client_order_id": local_client_id or None,
                }

        for position in position_report:
            protective = position.get("protective_oco") or {}
            for child in protective.get("child_orders") or []:
                child_id = str(child.get("order_id") or "")
                child_client_id = str(child.get("client_order_id") or "")
                child_ref = {
                    "source": "protective_oco",
                    "symbol": position.get("symbol"),
                    "side": child.get("side"),
                    "order_list_id": protective.get("expected_order_list_id"),
                    "order_id": child_id or None,
                    "client_order_id": child_client_id or None,
                }
                if child_id:
                    tracked_order_ids[child_id] = child_ref
                if child_client_id:
                    tracked_client_ids[child_client_id] = child_ref

        untracked_open_orders: List[Dict[str, Any]] = []
        mismatched_open_orders: List[Dict[str, Any]] = []
        seen_open_order_ids: Dict[str, int] = {}
        seen_open_client_ids: Dict[str, int] = {}
        for order in open_orders:
            raw = order.get("raw") or {}
            raw_info = raw.get("info") if isinstance(raw, dict) else {}
            raw_info = raw_info if isinstance(raw_info, dict) else {}
            exchange_order_id = str(order.get("order_id") or "")
            client_order_id = str(
                order.get("client_order_id")
                or raw.get("clientOrderId")
                or raw_info.get("clientOrderId")
                or raw_info.get("clientOrderID")
                or ""
            )
            if exchange_order_id:
                seen_open_order_ids[exchange_order_id] = seen_open_order_ids.get(exchange_order_id, 0) + 1
            if client_order_id:
                seen_open_client_ids[client_order_id] = seen_open_client_ids.get(client_order_id, 0) + 1

            local_ref = (
                tracked_order_ids.get(exchange_order_id) if exchange_order_id else None
            ) or (
                tracked_client_ids.get(client_order_id) if client_order_id else None
            )
            order_symbol = normalize_market_symbol(order.get("symbol"))
            order_side = str(order.get("side") or "").lower()
            if local_ref:
                expected_symbol = normalize_market_symbol(local_ref.get("symbol"))
                expected_side = str(local_ref.get("side") or "").lower()
                mismatch_reasons = []
                if expected_symbol and order_symbol and expected_symbol != order_symbol:
                    mismatch_reasons.append("symbol_mismatch")
                if expected_side and order_side and expected_side != order_side:
                    mismatch_reasons.append("side_mismatch")
                expected_order_id = str(local_ref.get("order_id") or "")
                expected_client_id = str(local_ref.get("client_order_id") or "")
                if expected_order_id and exchange_order_id and expected_order_id != exchange_order_id:
                    mismatch_reasons.append("order_id_mismatch")
                if expected_client_id and client_order_id and expected_client_id != client_order_id:
                    mismatch_reasons.append("client_order_id_mismatch")
                if mismatch_reasons:
                    mismatched_open_orders.append({
                        "order_id": exchange_order_id or None,
                        "client_order_id": client_order_id or None,
                        "matched_source": local_ref.get("source"),
                        "expected_symbol": local_ref.get("symbol"),
                        "exchange_symbol": order.get("symbol"),
                        "expected_side": local_ref.get("side"),
                        "exchange_side": order.get("side"),
                        "reasons": mismatch_reasons,
                        "operator_review_required": True,
                    })
            else:
                untracked_open_orders.append({
                    "order_id": exchange_order_id or None,
                    "client_order_id": client_order_id or None,
                    "symbol": order.get("symbol"),
                    "side": order.get("side"),
                    "type": order.get("type"),
                    "status": order.get("status"),
                    "operator_review_required": True,
                })

        duplicate_open_order_ids = [
            order_id for order_id, count in seen_open_order_ids.items() if count > 1
        ]
        duplicate_open_client_order_ids = [
            client_id for client_id, count in seen_open_client_ids.items() if count > 1
        ]
        for order_id in duplicate_open_order_ids:
            errors.append(f"Exchange returned duplicate open order ID {order_id}")
        for client_id in duplicate_open_client_order_ids:
            errors.append(f"Exchange returned duplicate open client order ID {client_id}")
        if untracked_open_orders:
            errors.append(
                f"{len(untracked_open_orders)} open exchange order(s) have no matching local intent or tracked protective order"
            )
        if mismatched_open_orders:
            errors.append(
                f"{len(mismatched_open_orders)} open exchange order(s) have mismatched local identity fields"
            )

        stream_gap_reconciled = bool(
            self.binance_user_stream_state.get("needs_rest_reconciliation")
            and self.binance_user_stream_state.get("connected")
            and self.binance_user_stream_state.get("connected_at")
        )
        if (
            self.binance_user_stream_state.get("needs_rest_reconciliation")
            and not (
                self.binance_user_stream_state.get("connected")
                and self.binance_user_stream_state.get("connected_at")
            )
        ):
            errors.append(
                "Binance user-stream gap cannot be acknowledged until an authenticated "
                "stream is connected and a fresh REST reconciliation succeeds."
            )
        try:
            journal_records = self.binance_user_stream_journal.read_verified_records()
            journal_latest_seq = len(journal_records)
            journal_latest_hash = (
                str(journal_records[-1].get("event_hash") or "")
                if journal_records else ""
            )
        except JournalIntegrityError as exc:
            journal_latest_seq = -1
            journal_latest_hash = ""
            errors.append(f"User-stream journal integrity check failed ({_safe_error_summary(exc)}).")

        report = {
            "checked_at": datetime.now().isoformat(),
            "complete": not errors,
            "journal_latest_seq": journal_latest_seq,
            "journal_latest_hash": journal_latest_hash,
            "stream_last_event_time": self.binance_user_stream_state.get("last_event_time"),
            "stream_gap_reconciled_by_rest_snapshot": stream_gap_reconciled,
            "recovery_required": True,
            "automatic_clear": False,
            "balances_available": not any(e.startswith("Balance query") for e in errors),
            "open_orders_available": not any(e.startswith("Open-order query") for e in errors),
            "untracked_open_orders": untracked_open_orders,
            "mismatched_open_orders": mismatched_open_orders,
            "duplicate_open_order_ids": duplicate_open_order_ids,
            "duplicate_open_client_order_ids": duplicate_open_client_order_ids,
            "protective_order_lists_available": protective_lists_available,
            "binance_user_stream": {
                "connected": bool(self.binance_user_stream_state.get("connected")),
                "last_event_at": self.binance_user_stream_state.get("last_event_at"),
                "last_event_time": self.binance_user_stream_state.get("last_event_time"),
                "last_disconnect_at": self.binance_user_stream_state.get("last_disconnect_at"),
                "disconnect_reason": self.binance_user_stream_state.get("disconnect_reason"),
                "needs_rest_reconciliation": bool(
                    self.binance_user_stream_state.get("needs_rest_reconciliation")
                ),
                "tracked_order_event_count": len(
                    self.binance_user_stream_state.get("orders") or {}
                ),
                "tracked_order_list_event_count": len(
                    self.binance_user_stream_state.get("order_lists") or {}
                ),
            },
            "open_protective_order_lists": protective_lists,
            "untracked_open_protective_order_lists": untracked_open_ocos,
            "protective_oco_list_errors": oco_list_errors,
            "order_history_symbols_checked": symbols,
            "pending_orders": pending_report,
            "positions": position_report,
            "open_protective_order_candidates": [
                {
                    "symbol": order.get("symbol"),
                    "side": order.get("side"),
                    "type": order.get("type"),
                    "order_id": order.get("order_id"),
                    "status": order.get("status"),
                }
                for order in open_orders
                if any(token in str(order.get("type") or "").lower()
                       for token in ("stop", "trigger", "take_profit"))
            ],
            "errors": errors,
            "operator_action": (
                "Compare each order and fill with the exchange UI, verify remaining "
                "base-asset exposure and protective orders, then document the decision. "
                "This report is read-only and never unlocks trading."
            ),
            "quote_currency": quote,
        }
        self.recovery_report = report
        return report

    def record_recovery_review(self, operator: str, notes: str) -> Dict[str, Any]:
        """
        Append an operator review record without changing trading state.
        A review is an audit event, never an authorization to resume trading.
        """
        operator = str(operator or "").strip()
        notes = str(notes or "").strip()
        if not operator or not notes:
            raise ValueError("Operator identity and review notes are required.")
        if self.recovery_report is None:
            raise RuntimeError("Run exchange recovery inspection before recording a review.")

        report_json = json.dumps(
            self.recovery_report,
            sort_keys=True,
            ensure_ascii=False,
            default=self._json_default,
        )
        record = {
            "reviewed_at": datetime.now().isoformat(),
            "operator": operator[:120],
            "notes": notes[:2000],
            "report_sha256": hashlib.sha256(report_json.encode("utf-8")).hexdigest(),
            "report_complete": bool(self.recovery_report.get("complete")),
            "pending_order_count": len(self.recovery_report.get("pending_orders", [])),
            "position_count": len(self.recovery_report.get("positions", [])),
            "trading_unlocked": False,
        }
        audit_file = self.state_file.with_name("trading_recovery_audit.jsonl")
        try:
            audit_file.parent.mkdir(parents=True, exist_ok=True)
            with audit_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise RuntimeError(f"Could not persist recovery review audit: {exc}") from exc

        logger.warning(
            "Recovery review recorded by %s; trading remains blocked.",
            operator,
        )
        return {"audit_file": str(audit_file), **record}

    def acknowledge_recovery(
        self, operator: str, notes: str, confirmation: str
    ) -> Dict[str, Any]:
        """Unlock only after an explicit operator acknowledgement of a clean REST snapshot."""
        operator = str(operator or "").strip()
        notes = str(notes or "").strip()
        if not operator or not notes:
            raise ValueError("Operator identity and reconciliation notes are required.")
        if confirmation != "I HAVE VERIFIED THE EXCHANGE STATE":
            raise ValueError("Explicit recovery confirmation phrase does not match.")
        report = getattr(self, "recovery_report", None)
        if not isinstance(report, dict) or not report.get("complete") or report.get("errors"):
            raise RuntimeError("A complete, error-free exchange recovery inspection is required.")
        stream_state = getattr(self, "binance_user_stream_state", {}) or {}
        if str(getattr(self.config, "exchange", "")).lower() == "binance":
            if not stream_state.get("connected") or not stream_state.get("connected_at"):
                raise RuntimeError("Authenticated Binance Spot User Data Stream must be connected.")
        if stream_state.get("last_event_time") != report.get("stream_last_event_time"):
            raise RuntimeError("A new stream event arrived after the recovery snapshot; inspect again.")
        try:
            records = self.binance_user_stream_journal.read_verified_records()
        except JournalIntegrityError as exc:
            raise RuntimeError("User-stream journal integrity failed; recovery cannot be acknowledged.") from exc
        latest_seq = len(records)
        latest_hash = str(records[-1].get("event_hash") or "") if records else ""
        if (
            latest_seq != report.get("journal_latest_seq")
            or latest_hash != report.get("journal_latest_hash")
        ):
            raise RuntimeError("The durable event journal changed after the recovery snapshot; inspect again.")

        report_json = json.dumps(
            report, sort_keys=True, ensure_ascii=False, default=self._json_default
        )
        record = {
            "reviewed_at": datetime.now().isoformat(),
            "operator": operator[:120],
            "notes": notes[:2000],
            "report_sha256": hashlib.sha256(report_json.encode("utf-8")).hexdigest(),
            "journal_ack_seq": latest_seq,
            "journal_ack_hash": latest_hash,
            "report_complete": True,
            "acknowledgement_status": "approved_pending_persistence",
            "trading_unlocked": False,
        }
        audit_file = self.state_file.with_name("trading_recovery_audit.jsonl")

        def append_audit(item: Dict[str, Any]) -> None:
            with audit_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

        try:
            audit_file.parent.mkdir(parents=True, exist_ok=True)
            append_audit(record)
        except OSError as exc:
            raise RuntimeError(f"Could not persist recovery acknowledgement audit: {exc}") from exc

        with self.lock:
            previous_ack_seq = int(getattr(self, "binance_user_stream_journal_ack_seq", 0))
            previous_ack_hash = str(getattr(self, "binance_user_stream_journal_ack_hash", ""))
            self.binance_user_stream_journal_ack_seq = latest_seq
            self.binance_user_stream_journal_ack_hash = latest_hash
            self.binance_user_stream_state["needs_rest_reconciliation"] = False
            self.recovery_required = False
            if not self._persist_state():
                self.binance_user_stream_journal_ack_seq = previous_ack_seq
                self.binance_user_stream_journal_ack_hash = previous_ack_hash
                self.binance_user_stream_state["needs_rest_reconciliation"] = True
                self.recovery_required = True
                raise RuntimeError("Recovery acknowledgement could not be durably persisted; trading remains blocked.")

            committed_record = {
                **record,
                "acknowledgement_status": "committed",
                "trading_unlocked": True,
            }
            try:
                append_audit(committed_record)
            except OSError as exc:
                self.binance_user_stream_journal_ack_seq = previous_ack_seq
                self.binance_user_stream_journal_ack_hash = previous_ack_hash
                self.binance_user_stream_state["needs_rest_reconciliation"] = True
                self.recovery_required = True
                self._persist_state()
                raise RuntimeError(
                    f"Recovery audit commit failed; trading was re-locked: {exc}"
                ) from exc
        logger.warning("Recovery acknowledged by %s after explicit exchange review.", operator)
        return {"audit_file": str(audit_file), **committed_record}

    # ──────────────────────────────────────────────────────────────────
    # Main Loop
    # ──────────────────────────────────────────────────────────────────

    def _run_loop_guarded(self) -> None:
        try:
            self._run_loop()
        except Exception as e:
            logger.critical("Fatal error in bot thread (%s); details redacted.", _safe_error_summary(e))
        finally:
            with self.lock:
                self.running = False

    def _run_loop(self) -> None:
        while self.running and not self._stop_event.is_set():
            if self.recovery_required:
                logger.critical("Trading loop halted: unresolved persisted execution state.")
                self.running = False
                break
            try:
                # شبیه‌ساز را جلو ببر (time-aware)
                if hasattr(self.exchange, "update_prices"):
                    from .exchange_simulator import SimulatorClient
                    interval_ms = SimulatorClient.INTERVAL_MAP.get(
                        self.config.candle_interval, 900_000
                    )
                    self.exchange.update_prices(interval_ms)

                # Circuit breaker
                daily_limit_active = self._check_daily_drawdown()
                if daily_limit_active:
                    logger.critical(
                        "🛑 Entry circuit breaker active; existing positions will continue to be monitored."
                    )

                # ریست شمارنده ورودهای هر سیکل
                self._entries_this_cycle = 0

                self._check_positions()
                if not getattr(self, "emergency_stop", False):
                    self._process_pending_orders()
                    self._scan_for_signals()
                self._update_performance()

            except Exception as e:
                logger.error("Error in bot loop (%s); details redacted.", _safe_error_summary(e))

            interval = max(1, getattr(self.config, "check_interval_seconds", 60))
            for _ in range(interval):
                if not self.running or self._stop_event.is_set():
                    break
                time.sleep(1)

    def _calculate_account_equity(self) -> float:
        """Estimate Spot equity from quote cash plus tracked positions at mark price."""
        if not self.exchange:
            raise RuntimeError("Exchange unavailable; account equity cannot be verified.")
        quote_balance = float(self.exchange.get_balance(self.config.quote_currency))
        if not is_valid_number(quote_balance) or quote_balance < 0:
            raise ValueError("Invalid quote-currency balance.")
        equity = quote_balance
        fee_rate = float(getattr(self.config, "trading_fee_pct", 0.1)) / 100.0
        if not is_valid_number(fee_rate) or not 0.0 <= fee_rate < 1.0:
            raise ValueError("Invalid trading fee; account equity cannot be estimated safely.")
        for symbol, position in self.positions.items():
            quantity = float(position.get("quantity", 0.0))
            if not is_valid_number(quantity) or quantity <= 0:
                raise ValueError("Invalid tracked quantity for " + symbol + ".")
            ticker = self.exchange.get_ticker(symbol)
            price = float(ticker.get("last") or ticker.get("close") or 0.0)
            if not is_valid_number(price) or price <= 0:
                raise ValueError("Cannot value tracked position " + symbol + ".")
            equity += quantity * price * (1.0 - fee_rate)
        if not is_valid_number(equity) or equity <= 0:
            raise ValueError("Account equity is not finite and positive.")
        return equity

    def emergency_stop_trading(self, reason: str = "operator") -> bool:
        """Persistently block entries; halt the loop if the stop cannot be saved."""
        with self._order_submission_lock:
            with self.lock:
                self.emergency_stop = True
                self.emergency_stop_reason = str(reason or "operator")[:200]
                for key, order in list(self.pending_orders.items()):
                    if order.get("expires_at") is not None:
                        self.pending_orders.pop(key, None)
                persisted = bool(self._persist_state())
                if not persisted:
                    # If the stop cannot be durably recorded, do not continue
                    # automated management under a state that may disappear
                    # after a process crash. Existing exchange orders remain
                    # untouched and require manual exchange inspection.
                    self.recovery_required = True
                    self.running = False
                    stop_event = getattr(self, "_stop_event", None)
                    if stop_event is not None:
                        stop_event.set()
        if not persisted:
            logger.critical(
                "EMERGENCY STOP is active in memory but could not be persisted. "
                "Trading loop halted; inspect exchange orders manually before any restart."
            )
            return False
        logger.critical(
            "EMERGENCY STOP active (%s). New entries are disabled; existing positions remain managed.",
            self.emergency_stop_reason,
        )
        return True

    def reset_emergency_stop(self) -> None:
        """Explicit operator reset; unresolved exchange state cannot be bypassed."""
        with self._order_submission_lock:
            with self.lock:
                if self.recovery_required:
                    raise RuntimeError("Cannot reset emergency stop while exchange recovery is required.")
                previous_stop = bool(getattr(self, "emergency_stop", False))
                previous_reason = str(getattr(self, "emergency_stop_reason", ""))
                self.emergency_stop = False
                self.emergency_stop_reason = ""
                if not self._persist_state():
                    # Never show an unlocked state in memory when the cleared
                    # state could not be durably committed. Keep entries locked.
                    self.emergency_stop = True
                    self.emergency_stop_reason = previous_reason or "reset_persistence_failed"
                    self.recovery_required = True
                    raise RuntimeError(
                        "Emergency-stop reset could not be persisted. The stop remains active "
                        "and exchange recovery is required."
                    )

    def _check_daily_drawdown(self) -> bool:
        if getattr(self, "emergency_stop", False):
            return True
        max_dd = float(getattr(self.config, "max_drawdown_percent", 10.0))
        if not is_valid_number(max_dd) or max_dd <= 0 or max_dd > 100:
            self.emergency_stop_trading("invalid_daily_loss_limit")
            return True
        try:
            today = datetime.now().date().isoformat()
            equity = self._calculate_account_equity()
            if (
                getattr(self, "daily_risk_date", None) != today
                or not is_valid_number(getattr(self, "daily_start_equity", None))
                or self.daily_start_equity <= 0
            ):
                with self.lock:
                    self.daily_risk_date = today
                    self.daily_start_equity = equity
                    self._persist_state()
            baseline = float(self.daily_start_equity)
            dd_pct = max(0.0, (baseline - equity) / baseline * 100.0)
            if dd_pct >= max_dd:
                logger.critical(
                    "DAILY LOSS LIMIT reached: %.2f%% >= %.2f%% (equity %.8f; baseline %.8f).",
                    dd_pct, max_dd, equity, baseline,
                )
                self.emergency_stop_trading("daily_loss_limit")
                return True
            return bool(getattr(self, "emergency_stop", False))
        except Exception as exc:
            logger.critical("Daily risk check failed closed (%s); details redacted.", _safe_error_summary(exc))
            self.emergency_stop_trading("daily_equity_unavailable")
            return True

    # ──────────────────────────────────────────────────────────────────
    # Position Management
    # ──────────────────────────────────────────────────────────────────

    def _check_positions(self) -> None:
        if not self.exchange:
            return

        now      = datetime.now()
        max_hold = int(getattr(self.config, "max_hold_minutes", 0))

        for symbol, pos in list(self.positions.items()):
            try:
                ticker = self.exchange.get_ticker(symbol)
                current_price = float(
                    ticker.get("last") or ticker.get("close") or 0
                )
                if not is_valid_number(current_price) or current_price <= 0:
                    continue

                side  = pos.get("side", "long")
                entry = float(pos["entry_price"])
                pnl_pct = (
                    (current_price - entry) / entry * 100
                    if side == "long"
                    else (entry - current_price) / entry * 100
                )

                # ── Time-Stop ─────────────────────────────────────
                if max_hold > 0:
                    try:
                        entry_time = datetime.fromisoformat(pos["entry_time"])
                        elapsed    = (now - entry_time).total_seconds() / 60.0
                        if elapsed >= max_hold:
                            logger.info(
                                "⏱️ Time-stop triggered for %s (held %.0f min)",
                                symbol, elapsed,
                            )
                            self._close_position(symbol, reason="time_stop")
                            continue
                    except Exception:
                        pass

                # Exchange-native Binance OCO child orders are static. Do not
                # mutate local stop/target values unless an exchange-side
                # cancel/replace operation has been confirmed.
                native_static_oco = (
                    str(getattr(self.config, "exchange", "")).strip().lower() == "binance"
                    and bool(getattr(self.config, "testnet", False))
                    and pos.get("protection_status") == "active"
                    and bool(pos.get("protection_order_list_id"))
                )
                if not native_static_oco:
                    # ── Break-Even (R-multiple based) ─────────────────
                    if not pos.get("break_even_active"):
                        be_r     = float(getattr(self.config, "breakeven_at_r", 0.0))
                        sl_dist  = abs(entry - float(pos["stop_loss"]))
                        if be_r > 0 and sl_dist > 0:
                            be_trigger_pct = be_r * (sl_dist / entry) * 100
                        else:
                            be_trigger_pct = float(
                                getattr(self.config, "break_even_pct", 1.5)
                            )
    
                        if pnl_pct >= be_trigger_pct:
                            pos["stop_loss"] = (
                                entry * 1.002 if side == "long" else entry * 0.998
                            )
                            pos["break_even_active"] = True
                            logger.info("🛡️ Break-Even activated for %s", symbol)
    
                    # ── Trailing Stop ─────────────────────────────────
                    if getattr(self.config, "trailing_stop", True):
                        trail_trigger  = float(
                            getattr(self.config, "trailing_activation_pct", 2.0)
                        )
                        trail_distance = float(
                            pos.get(
                                "trailing_distance_pct",
                                getattr(
                                    self.config,
                                    "trailing_distance_pct",
                                    getattr(self.config, "stop_loss_percent", 2.0),
                                ),
                            )
                        )
                        if pnl_pct >= trail_trigger:
                            if side == "long":
                                highest = float(pos.setdefault("highest_price", entry))
                                if current_price > highest:
                                    pos["highest_price"] = current_price
                                    new_sl = current_price * (1 - trail_distance / 100.0)
                                    if new_sl > pos["stop_loss"]:
                                        pos["stop_loss"] = new_sl
    
    
                else:
                    if pos.get("dynamic_stop_management") != "disabled_static_exchange_oco":
                        pos["dynamic_stop_management"] = "disabled_static_exchange_oco"
                        logger.warning(
                            "Dynamic break-even/trailing updates are disabled for %s while its static Binance OCO is active.",
                            symbol,
                        )
                # Persist trailing-stop / break-even changes every monitoring pass.
                self._persist_state()

                # ── SL / TP ───────────────────────────────────────
                if (side == "long" and current_price <= pos["stop_loss"]) or (
                    side == "short" and current_price >= pos["stop_loss"]
                ):
                    self._close_position(symbol, reason="stop_loss")
                elif (side == "long" and current_price >= pos["take_profit"]) or (
                    side == "short" and current_price <= pos["take_profit"]
                ):
                    self._close_position(symbol, reason="take_profit")

            except Exception as e:
                logger.error("Error checking position %s (%s); details redacted.", symbol, _safe_error_summary(e))

    @staticmethod
    def _fee_in_quote(order: Dict[str, Any], symbol: str, price: float, quote_currency: str) -> Optional[float]:
        """Convert exchange-reported fill commissions into the quote currency.

        Returns None when the exchange did not report a fee or when a fee
        currency cannot be valued safely; callers must not silently estimate it.
        """
        raw = order.get("fee")
        if raw is None:
            raw = order.get("fees")
        if isinstance(raw, dict):
            fees = [raw]
        elif isinstance(raw, list):
            fees = raw
        else:
            return None
        quote = (quote_currency or "").upper()
        normalized = symbol.replace("/", "").upper()
        base = normalized[:-len(quote)] if quote and normalized.endswith(quote) else ""
        total = 0.0
        if not fees:
            return None
        for fee in fees:
            if not isinstance(fee, dict) or fee.get("cost") is None:
                return None
            try:
                cost = float(fee["cost"])
            except (TypeError, ValueError):
                return None
            currency = str(fee.get("currency") or "").upper()
            if currency == quote:
                total += cost
            elif currency == base and price > 0:
                total += cost * price
            else:
                return None
        return total

    def _finalize_exchange_protective_fill(
        self, symbol: str, pos: Dict[str, Any], executed_qty: float,
        exit_price: float, exchange_fee: Any = None,
    ) -> None:
        """Record a fully executed native OCO exit without submitting a second sell."""
        quantity = float(pos.get("quantity") or 0)
        if executed_qty + 1e-9 < quantity:
            self.recovery_required = True
            pos["protection_status"] = "partial_exit_reconciliation_required"
            self._persist_state()
            return
        entry = float(pos["entry_price"])
        gross = (exit_price - entry) * executed_qty
        exit_fee = self._fee_in_quote(
            {"fee": exchange_fee}, symbol, exit_price, getattr(self.config, "quote_currency", "USDT")
        )
        entry_fee = pos.get("entry_fee_quote")
        if exit_fee is None or entry_fee is None:
            self.recovery_required = True
            pos["protection_status"] = "fee_reconciliation_required"
            pos["fee_reconciliation"] = {
                "exit_fee_reported": exit_fee is not None,
                "entry_fee_reported": entry_fee is not None,
                "exit_order_fee": exchange_fee,
            }
            self._persist_state()
            logger.critical(
                "Cannot finalize OCO PnL for %s: actual entry/exit commission is unavailable.",
                symbol,
            )
            return
        net = gross - float(entry_fee) - float(exit_fee)
        with self.lock:
            self.positions.pop(symbol, None)
            self.total_pnl += net
            self.pending_orders = {
                key: value for key, value in self.pending_orders.items()
                if not (
                    value.get("kind") == "binance_spot_oco"
                    and value.get("symbol") == symbol
                )
            }
            if (
                not self.positions
                and not self.pending_orders
                and not getattr(self, "binance_user_stream_state", {}).get(
                    "needs_rest_reconciliation", False
                )
            ):
                self.recovery_required = False
            self._persist_state()
        log_trade({
            "symbol": symbol, "side": pos.get("side", "long"),
            "price": exit_price, "pnl": net, "action": "close",
            "reason": "exchange_oco", "trade_id": pos.get("trade_id", ""),
        }, self.trade_log_file)
        logger.info("Binance OCO exit reconciled for %s at %.8f; net PnL %.4f", symbol, exit_price, net)

    def _close_position(self, symbol: str, reason: str = "manual") -> None:
        # Serialize the complete cancel-close-reprotect lifecycle. The lock is
        # re-entrant because order submission also acquires it.
        with self._order_submission_lock:
            self._close_position_serialized(symbol, reason)

    def _close_position_serialized(self, symbol: str, reason: str = "manual") -> None:
        with self.lock:
            pos = self.positions.get(symbol)
        if not pos:
            return

        exchange_side = "sell" if pos["side"] == "long" else "buy"
        qty           = pos["quantity"]

        logger.info(
            "📉 Closing %s on %s (%s)", pos["side"].upper(), symbol, reason
        )
        protection_id = pos.get("protection_order_list_id")
        if protection_id:
            # Match the protection-install path: missing legacy environment
            # metadata must never be interpreted as Production.
            is_testnet = bool(getattr(self.config, "testnet", True))
            cancel_method = (
                "cancel_protective_oco"
                if is_testnet else "cancel_production_protective_oco"
            )
            status_method = (
                "get_protective_oco_status"
                if is_testnet else "get_production_protective_oco_status_readonly"
            )
            cancel_protection = getattr(self.exchange, cancel_method, None)
            if not callable(cancel_protection):
                self.recovery_required = True
                pos["protection_status"] = "cancel_unsupported"
                self._persist_state()
                logger.critical("Cannot safely close %s: OCO cancellation is unsupported.", symbol)
                return
            try:
                cancel_protection(symbol, str(protection_id))
                status_reader = getattr(self.exchange, status_method, None)
                if not callable(status_reader):
                    raise RuntimeError("OCO cancellation status verification is unavailable.")
                snapshot = status_reader(symbol, str(protection_id))
                if not isinstance(snapshot, dict):
                    raise RuntimeError("OCO cancellation status query returned a malformed response.")
                returned_list_id = str(snapshot.get("orderListId") or snapshot.get("order_list_id") or "")
                if returned_list_id != str(protection_id):
                    raise RuntimeError("OCO cancellation status returned a different order-list ID.")
                list_status = str(
                    snapshot.get("listOrderStatus") or snapshot.get("listStatusType") or ""
                ).upper()
                children = snapshot.get("child_order_statuses")
                if list_status != "ALL_DONE" or not isinstance(children, list) or len(children) != 2:
                    raise RuntimeError(
                        "OCO cancellation is not confirmed terminal with exactly two child orders."
                    )
                child_ids = []
                for child in children:
                    if not isinstance(child, dict):
                        raise RuntimeError("OCO cancellation returned a malformed child-order status.")
                    child_id = str(child.get("order_id") or "").strip()
                    child_status = str(child.get("status") or "").upper()
                    child_symbol = child.get("symbol")
                    try:
                        child_filled = float(child.get("executed_qty") or 0.0)
                    except (TypeError, ValueError):
                        raise RuntimeError("OCO child fill quantity is unverifiable after cancellation.")
                    if (
                        not child_id
                        or child_status != "CANCELED"
                        or not is_valid_number(child_filled)
                        or child_filled != 0
                        or not child_symbol
                        or str(child_symbol).replace("/", "").replace("-", "").upper()
                        != str(symbol).replace("/", "").replace("-", "").upper()
                    ):
                        raise RuntimeError(
                            "OCO children are not both confirmed canceled, unfilled, and matched to the position."
                        )
                    child_ids.append(child_id)
                if len(set(child_ids)) != 2:
                    raise RuntimeError("OCO cancellation child-order IDs are missing or duplicated.")
                recorded_child_ids = pos.get("protection_child_order_ids")
                if recorded_child_ids and set(map(str, recorded_child_ids)) != set(child_ids):
                    raise RuntimeError("OCO cancellation child-order IDs do not match the recorded protection.")
                pos["protection_status"] = "cancelled_for_manual_close"
                pos["protection_cancel_confirmed_at"] = datetime.now().isoformat()
                pos.pop("protection_order_list_id", None)
                pos.pop("protection_child_order_ids", None)
                self._persist_state()
            except Exception as exc:
                self.recovery_required = True
                pos["protection_status"] = "cancel_unknown"
                pos["protection_error"] = _safe_error_summary(exc)
                self._persist_state()
                logger.critical(
                    "OCO cancellation for %s is uncertain or a child may have executed; refusing a second sell order.",
                    symbol,
                )
                return
        requested_qty = float(qty)
        try:
            order, intent_key = self._submit_order_with_intent(
                symbol, exchange_side, requested_qty, "close"
            )
        except Exception as e:
            # The prior OCO has already been canceled. The market-close request
            # may or may not have reached Binance, so never retry or claim that
            # the residual remains protected.
            self.recovery_required = True
            pos["protection_status"] = "close_submission_unknown"
            pos["close_submission_error"] = _safe_error_summary(e)
            self._persist_state()
            logger.critical(
                "Close submission for %s is uncertain after OCO cancellation; "
                "position retained and trading locked for exchange reconciliation (%s); details redacted.",
                symbol, _safe_error_summary(e),
            )
            return

        # A reported fill quantity is not final until the exchange order is terminal.
        order_status = str(order.get("status") or "").strip().lower()
        terminal_statuses = {
            "closed", "filled", "canceled", "cancelled", "expired", "rejected"
        }
        if order_status not in terminal_statuses:
            self.recovery_required = True
            with self.lock:
                pos["protection_status"] = "close_order_nonterminal"
                pos["close_order_uncertain"] = {
                    "order_id": order.get("order_id"),
                    "status": order.get("status"),
                    "requested_qty": requested_qty,
                    "client_order_id": self.pending_orders.get(intent_key, {}).get("client_order_id"),
                }
                if intent_key in self.pending_orders:
                    self.pending_orders[intent_key]["status"] = "execution_unknown"
            self._persist_state()
            logger.critical(
                "Close order for %s is not terminal (status=%s); position and PnL "
                "are unchanged pending exchange reconciliation.",
                symbol, order_status or "UNKNOWN",
            )
            return

        executed_qty = float(order.get("executed_qty") or order.get("executed_quantity") or 0.0)
        exit_price = float(order.get("executed_price") or 0.0)
        if (
            executed_qty <= 0
            or exit_price <= 0
            or executed_qty > requested_qty * 1.000001
        ):
            self.recovery_required = True
            with self.lock:
                pos["close_order_uncertain"] = {
                    "order_id": order.get("order_id"),
                    "status": order.get("status"),
                    "requested_qty": requested_qty,
                    "executed_qty": executed_qty,
                    "client_order_id": self.pending_orders.get(intent_key, {}).get("client_order_id"),
                }
                if intent_key in self.pending_orders:
                    self.pending_orders[intent_key]["status"] = "execution_unknown"
            self._persist_state()
            logger.critical(
                "Close result for %s is uncertain (order=%s); retaining local "
                "position and blocking further trading pending reconciliation.",
                symbol, order.get("order_id"),
            )
            return

        qty = executed_qty
        # Realized PnL uses actual exchange commissions; never estimate a missing fee.
        original_qty = float(pos["quantity"])
        entry_fee_total = pos.get("entry_fee_quote")
        exit_fee = self._fee_in_quote(
            order, symbol, exit_price,
            getattr(self.config, "quote_currency", "USDT")
        )
        gross_pnl = (
            (exit_price - pos["entry_price"]) * qty
            if pos["side"] == "long"
            else (pos["entry_price"] - exit_price) * qty
        )
        fully_closed = executed_qty + 1e-12 >= original_qty
        fee_missing = entry_fee_total is None or exit_fee is None
        entry_fee = (
            float(entry_fee_total) * (executed_qty / original_qty)
            if entry_fee_total is not None else 0.0
        )
        exit_fee_value = float(exit_fee) if exit_fee is not None else 0.0
        net_pnl = (
            gross_pnl - entry_fee - exit_fee_value
            if not fee_missing else 0.0
        )
        pnl_pct = (
            (exit_price - pos["entry_price"]) / pos["entry_price"] * 100
            if pos["side"] == "long"
            else (pos["entry_price"] - exit_price) / pos["entry_price"] * 100
        )
        if fee_missing:
            self.recovery_required = True
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "fee_reconciliation_required"
                self.pending_orders[intent_key]["fee_reconciliation"] = {
                    "entry_fee_quote": entry_fee_total,
                    "exit_fee": order.get("fee"),
                    "executed_qty": executed_qty,
                    "executed_price": exit_price,
                    "gross_pnl": gross_pnl,
                }
            logger.critical(
                "Actual commission is unavailable for %s; realized PnL was not estimated and trading is locked.",
                symbol,
            )
        if not fully_closed:
            pos["quantity"] = original_qty - executed_qty
            if entry_fee_total is not None:
                pos["entry_fee_quote"] = float(entry_fee_total) - entry_fee
            pos["close_order_uncertain"] = {
                "order_id": order.get("order_id"),
                "status": order.get("status"),
                "requested_qty": float(qty),
                "executed_qty": executed_qty,
                "client_order_id": self.pending_orders.get(intent_key, {}).get("client_order_id"),
            }
            if intent_key in self.pending_orders and not fee_missing:
                self.pending_orders[intent_key]["status"] = "partial_close_review"
        else:
            with self.lock:
                self.positions.pop(symbol, None)
                if not fee_missing:
                    self.pending_orders.pop(intent_key, None)

        with self.lock:
            if not fee_missing:
                self.total_pnl += net_pnl
            self._persist_state()

        if not fully_closed:
            status = str(order.get("status") or "").lower()
            is_terminal_fill = status in ("closed", "filled", "canceled", "cancelled", "expired", "rejected")
            if (
                str(getattr(self.config, "exchange", "")).lower() == "binance"
                and is_terminal_fill
            ):
                # The old OCO was canceled before the market close. Re-protect
                # only the confirmed residual after the close order is terminal.
                try:
                    self._install_exchange_protection(symbol, pos)
                    self.recovery_required = True
                    self._persist_state()
                    logger.critical(
                        "Partial close for %s: residual %.12g is protected by a new OCO; "
                        "trading remains locked for operator reconciliation.",
                        symbol, float(pos["quantity"]),
                    )
                except Exception as exc:
                    self.recovery_required = True
                    pos["protection_status"] = "residual_protection_failed"
                    pos["protection_error"] = _safe_error_summary(exc)
                    self._persist_state()
                    logger.critical(
                        "Partial close for %s left residual exposure without confirmed OCO protection (%s); details redacted.",
                        symbol, _safe_error_summary(exc),
                    )
            else:
                self.recovery_required = True
                pos["protection_status"] = (
                    "residual_unprotected_close_nonterminal"
                    if str(getattr(self.config, "exchange", "")).lower() == "binance"
                    else "partial_close_requires_reconciliation"
                )
                self._persist_state()
                logger.critical(
                    "Partial close for %s is not a confirmed terminal fill; residual exposure "
                    "remains locked for manual reconciliation.",
                    symbol,
                )

        icon = "✅" if net_pnl > 0 else "❌"
        logger.info(
            "%s Closed %s @ %.6f | gross=%.2f fee=%.2f net=%.2f (%.2f%%)",
            icon, symbol, exit_price,
            gross_pnl, entry_fee + exit_fee_value, net_pnl, pnl_pct,
        )

        # ── Cooldown بعد از نتیجه ─────────────────────────────────
        if reason == "stop_loss":
            cd_min = int(getattr(self.config, "cooldown_after_loss_min", 0))
            if cd_min > 0:
                self._global_cooldown_until = time.time() + cd_min * 60
                logger.info("⏳ Cooldown after loss: %d min", cd_min)
        elif reason == "take_profit":
            cd_min = int(getattr(self.config, "cooldown_after_win_min", 0))
            if cd_min > 0:
                self._global_cooldown_until = time.time() + cd_min * 60
                logger.info("⏳ Cooldown after win: %d min", cd_min)

        log_trade(
            {
                "symbol":   symbol,
                "side":     pos["side"],
                "price":    exit_price,
                "pnl":      None if fee_missing else net_pnl,
                "action":   "close",
                "reason":   reason,
                "trade_id": pos.get("trade_id", ""),
            },
            self.trade_log_file,
        )

        # Live exchange fills are intentionally excluded from learning.
        # The opportunity model is trained only from paper outcomes, observed
        # scanner signals, and explicitly imported backtest samples.

    # ──────────────────────────────────────────────────────────────────
    # Pending Confirmation Orders
    # ──────────────────────────────────────────────────────────────────

    def _process_pending_orders(self) -> None:
        if not self.pending_orders:
            return
        try:
            self._require_bot_access()
        except (PermissionError, RuntimeError) as exc:
            # Keep confirmations queued until access can be verified again.
            logger.warning("Pending entries paused (%s); details redacted.", _safe_error_summary(exc))
            return
        now = datetime.now()
        for order_id, order in list(self.pending_orders.items()):

            # منقضی شده
            if now >= order["expires_at"]:
                logger.info("Pending order expired for %s", order["symbol"])
                del self.pending_orders[order_id]
                self._persist_state()
                # کول‌داون invalidation
                cd_min = int(
                    getattr(self.config, "cooldown_after_invalidation_min", 0)
                )
                if cd_min > 0:
                    self._global_cooldown_until = time.time() + cd_min * 60
                continue

            try:
                ticker    = self.exchange.get_ticker(order["symbol"])
                cur_price = float(
                    ticker.get("last") or ticker.get("close") or 0
                )
            except Exception:
                continue

            conf_price  = order["entry_price"] * (
                1 + order["confirmation_pct"] / 100
            )
            inval_price = order["entry_price"] * (
                1 - order["invalidation_pct"] / 100
            )

            if cur_price >= conf_price:
                logger.info(
                    "✅ Confirming entry for %s at %.6f",
                    order["symbol"], cur_price,
                )
                self._execute_confirmed_order(order, cur_price)
                del self.pending_orders[order_id]
                self._persist_state()

            elif cur_price <= inval_price:
                logger.info(
                    "❌ Invalidating pending order for %s", order["symbol"]
                )
                del self.pending_orders[order_id]
                self._persist_state()
                cd_min = int(
                    getattr(self.config, "cooldown_after_invalidation_min", 0)
                )
                if cd_min > 0:
                    self._global_cooldown_until = time.time() + cd_min * 60

    def _execute_confirmed_order(
        self, order: Dict, current_price: float
    ) -> None:
        try:
            balance = float(
                self.exchange.get_balance(self.config.quote_currency)
            )
        except Exception:
            balance = self.current_balance

        sl  = order["stop_loss_price"]
        tp  = order["take_profit_price"]
        actual_stop_pct = abs(float(current_price) - float(sl)) / float(current_price) * 100.0
        qty = calculate_position_size(
            symbol            = order["symbol"],
            entry_price       = current_price,
            balance           = balance,
            risk_percent      = self.config.risk_per_trade,
            stop_loss_percent = actual_stop_pct,
            mode              = getattr(self.config, "position_size_mode", "risk_percent"),
            fixed_amount      = getattr(self.config, "fixed_position_quote", 100.0),
        )
        if qty <= 0:
            logger.warning(
                "Calculated qty <= 0 for confirmed %s — skipping.", order["symbol"]
            )
            return

        try:
            execution, intent_key = self._submit_order_with_intent(
                order["symbol"], "buy", qty, "confirmed-entry"
            )
        except Exception as e:
            logger.error(
                "Failed to execute confirmed order for %s (%s); details redacted.",
                order["symbol"], _safe_error_summary(e),
            )
            return

        execution = self._cancel_unfilled_entry_remainder(
            order["symbol"], execution, intent_key
        )
        filled_qty = float(
            execution.get("executed_qty") or execution.get("executed_quantity") or 0.0
        )
        fill_price = float(execution.get("executed_price") or 0.0)
        if filled_qty <= 0 or fill_price <= 0:
            self.recovery_required = True
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "execution_unknown"
            self._persist_state()
            logger.critical(
                "Confirmed entry %s has no verifiable fill; trading blocked for reconciliation.",
                order["symbol"],
            )
            return
        if filled_qty > qty * 1.000001:
            self.recovery_required = True
            self._persist_state()
            logger.critical("Exchange reported an impossible fill quantity for %s.", order["symbol"])
            return
        if filled_qty + 1e-12 < qty or str(execution.get("status") or "").lower() not in ("closed", "filled"):
            self.recovery_required = True
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "partial_fill_review"
            logger.critical(
                "Entry %s is partial or unconfirmed; only the confirmed fill is tracked "
                "and new trading is blocked pending reconciliation.", order["symbol"],
            )
        qty = filled_qty
        current_price = fill_price
        # Anchor exchange-side protection to the confirmed fill, not the signal.
        # Re-anchor levels only when the config explicitly defines the
        # percentages. Legacy callers may supply already-computed levels.
        stop_pct = getattr(self.config, "stop_loss_percent", None)
        take_pct = getattr(self.config, "take_profit_percent", None)
        if stop_pct is not None:
            sl = calculate_stop_loss(current_price, stop_pct, "long")
        if take_pct is not None:
            tp = calculate_take_profit(current_price, take_pct, "long")

        trade_id = str(uuid.uuid4())
        with self.lock:
            if not self.recovery_required:
                self.pending_orders.pop(intent_key, None)
            self.positions[order["symbol"]] = {
                "trade_id":            trade_id,
                "side":                "long",
                "entry_price":         current_price,
                "quantity":            qty,
                # Preserve exchange identity after the submission intent is
                # removed, so later recovery can attribute historical fills.
                "entry_order_id":      execution.get("order_id"),
                "entry_client_order_id": execution.get("client_order_id"),
                "entry_executed_qty":  filled_qty,
                "entry_fee_quote":     self._fee_in_quote(
                    execution, order["symbol"], fill_price,
                    getattr(self.config, "quote_currency", "USDT")
                ),
                "stop_loss":           sl,
                "take_profit":         tp,
                "highest_price":       current_price,
                "break_even_active":   False,
                "entry_time":          datetime.now().isoformat(),
                "trailing_distance_pct": float(
                    getattr(self.config, "trailing_distance_pct", 1.5)
                ),
            }
            if self.positions[order["symbol"]]["entry_fee_quote"] is None:
                self.recovery_required = True
                self.positions[order["symbol"]]["fee_status"] = "entry_fee_unavailable"
            self._persist_state()

        # Protect every confirmed fill, including partial fills. The recovery
        # lock remains active for operator reconciliation but must not prevent
        # the exchange-side stop/target from covering existing exposure.
        try:
            self._install_exchange_protection(
                order["symbol"], self.positions[order["symbol"]]
            )
        except Exception as exc:
            logger.critical("Position %s remains under recovery lock (%s); details redacted.", order["symbol"], _safe_error_summary(exc))

        log_trade(
            {
                "symbol":   order["symbol"],
                "side":     "long",
                "price":    current_price,
                "action":   "open",
                "trade_id": trade_id,
            },
            self.trade_log_file,
        )
        logger.info(
            "📈 Opened (confirmed) LONG %s @ %.6f | Qty=%.4f SL=%.6f TP=%.6f",
            order["symbol"], current_price, qty, sl, tp,
        )

        # Live exchange fills are intentionally not written to the learner.
        # Keep the paper/signal learning dataset isolated from real-money outcomes.

    # ──────────────────────────────────────────────────────────────────
    # Signal Scanning
    # ──────────────────────────────────────────────────────────────────

    def _scan_for_signals(self) -> None:
        if not getattr(self.config, "enable_auto_trading", False):
            return

        # بررسی سقف پوزیشن‌های باز
        active_count = len(self.positions) + len(self.pending_orders)
        if active_count >= getattr(self.config, "max_open_positions", 3):
            return

        # کول‌داون سراسری
        remaining_cd = self._global_cooldown_until - time.time()
        if remaining_cd > 0:
            logger.debug(
                "Global cooldown active: %.0f sec remaining", remaining_cd
            )
            return

        max_new = int(getattr(self.config, "max_new_entries_per_cycle", 99))
        min_rr  = float(getattr(self.config, "min_reward_risk", 0.0))

        for raw_symbol, resolved_symbol in self.trading_pairs_resolved.items():

            if self._entries_this_cycle >= max_new:
                logger.debug("max_new_entries_per_cycle (%d) reached.", max_new)
                break

            # اگر پوزیشن یا سفارش pending روی این نماد هست، رد شو
            if resolved_symbol in self.positions:
                continue
            if resolved_symbol in [
                o["symbol"] for o in self.pending_orders.values()
            ]:
                continue

            # کول‌داون per-symbol
            cooldown = getattr(self.config, "entry_cooldown_seconds", 300)
            if (
                time.time() - self._last_entry_attempt_ts.get(resolved_symbol, 0)
            ) < cooldown:
                continue

            self._last_entry_attempt_ts[resolved_symbol] = time.time()

            try:
                # ── دریافت کندل‌ها ────────────────────────────────
                klines = self.exchange.get_klines(
                    resolved_symbol,
                    interval=self.config.candle_interval,
                    limit=100,
                )
                if not klines or len(klines) < 30:
                    continue

                df = pd.DataFrame(klines)

                # ── غنی‌سازی داده: اندیکاتور + سیگنال + ریسک ─────
                indicator_cfg = {
                    "rsi_period": self.config.rsi_period,
                    "macd_fast": self.config.macd_fast,
                    "macd_slow": self.config.macd_slow,
                    "macd_signal": self.config.macd_signal,
                    "bb_period": self.config.bb_period,
                    "bb_std": self.config.bb_std,
                    "stoch_k": self.config.stoch_k,
                    "stoch_d": self.config.stoch_d,
                    "adx_period": self.config.adx_period,
                }
                indicator_cfg.update(
                    getattr(self.config, "indicator_config", {}) or {}
                )

                enriched_df = enrich_market_data(
                    df,
                    calculate_signals = True,
                    calculate_risk    = True,
                    strategy          = self.config.strategy,
                    min_candles       = getattr(
                        self.config, "min_candles_warmup", 50
                    ),
                    timeframe         = self.config.candle_interval,
                    symbol            = raw_symbol,
                    cfg               = indicator_cfg,
                )
                if enriched_df.empty:
                    continue

                last_row = enriched_df.iloc[-1].to_dict()
                signal   = last_row.get("Signal", "Neutral")
                if signal not in ("Buy Signal", "Strong Buy"):
                    continue

                # ── فیلتر ریسک ────────────────────────────────────
                risk_level = last_row.get(
                    "risk_level", last_row.get("Risk", "Medium")
                )
                blocked_levels = list(
                    getattr(
                        self.config, "blocked_risk_levels", ["High", "Extreme"]
                    )
                )
                if risk_level in blocked_levels:
                    logger.info(
                        "⛔ Skipping %s — risk level %s", raw_symbol, risk_level
                    )
                    continue

                # ── AI Validation ─────────────────────────────────
                if self.learning_enabled and self.learner:
                    validation = self.learner.validate_signal(
                        last_row,
                        {"btc_change_24h": last_row.get("btc_change_24h", 0)},
                        "long",
                    )
                    if not validation["allowed"]:
                        logger.info(
                            "🚫 AI blocked %s: %s",
                            raw_symbol,
                            [b.get("type") for b in validation.get("blocked_by", [])],
                        )
                        continue
                    if validation.get("warnings"):
                        logger.debug(
                            "⚠️ AI warnings for %s: %s",
                            raw_symbol,
                            [w.get("type") for w in validation["warnings"]],
                        )

                # ── قیمت واقعی ورود از ask ────────────────────────
                ticker = self.exchange.get_ticker(resolved_symbol)
                entry_price = float(
                    ticker.get("ask")
                    or ticker.get("last")
                    or ticker.get("close")
                    or 0
                )
                if not is_valid_number(entry_price) or entry_price <= 0:
                    logger.warning(
                        "Invalid entry price for %s — skipping", raw_symbol
                    )
                    continue

                sl = calculate_stop_loss(
                    entry_price, self.config.stop_loss_percent, "long"
                )
                tp = calculate_take_profit(
                    entry_price, self.config.take_profit_percent, "long"
                )

                # ── فیلتر حداقل R:R ───────────────────────────────
                if min_rr > 0:
                    risk_dist   = abs(entry_price - sl)
                    reward_dist = abs(tp - entry_price)
                    actual_rr   = (
                        reward_dist / risk_dist if risk_dist > 0 else 0.0
                    )
                    if actual_rr < min_rr:
                        logger.info(
                            "⛔ Skipping %s — R:R %.2f < min %.2f",
                            raw_symbol, actual_rr, min_rr,
                        )
                        continue

                # ── Confirmation یا ورود مستقیم ───────────────────
                if getattr(self.config, "confirmation_enabled", False):
                    conf_pct    = float(getattr(self.config, "confirmation_pct",   2.0))
                    inval_pct   = float(getattr(self.config, "invalidation_pct",   2.5))
                    max_minutes = int(  getattr(self.config, "confirmation_max_minutes", 45))

                    order = {
                        "symbol":           resolved_symbol,
                        "entry_price":      entry_price,
                        "confirmation_pct": conf_pct,
                        "invalidation_pct": inval_pct,
                        "stop_loss_price":  sl,
                        "take_profit_price": tp,
                        # v3.3: کل last_row برای یادگیری
                        "indicators":       last_row,
                        "market_data":      {
                            "btc_change_24h": last_row.get("btc_change_24h", 0)
                        },
                        "expires_at": datetime.now() + timedelta(minutes=max_minutes),
                    }
                    order_id = str(uuid.uuid4())
                    with self.lock:
                        self.pending_orders[order_id] = order
                        self._persist_state()

                    risk_dist   = abs(entry_price - sl)
                    reward_dist = abs(tp - entry_price)
                    logger.info(
                        "⏳ PENDING: LONG %s @ %.6f "
                        "(conf=%.2f%% SL=%.2f%% TP=%.2f%% RR=%.2f)",
                        raw_symbol, entry_price, conf_pct,
                        self.config.stop_loss_percent,
                        self.config.take_profit_percent,
                        reward_dist / risk_dist if risk_dist > 0 else 0,
                    )
                else:
                    # ورود مستقیم
                    self._open_position(resolved_symbol, "long", last_row)
                    self._entries_this_cycle += 1

            except Exception as e:
                logger.error("Error scanning %s (%s); details redacted.", raw_symbol, _safe_error_summary(e))

    # ──────────────────────────────────────────────────────────────────
    # Open Position
    # ──────────────────────────────────────────────────────────────────

    def _open_position(
        self,
        symbol: str,
        side: str,
        signal_data: Dict[str, Any],
    ) -> None:
        if side != "long":
            return  # Spot-only

        # v3.3: قیمت واقعی از ask
        try:
            ticker = self.exchange.get_ticker(symbol)
            entry_price = float(
                ticker.get("ask")
                or ticker.get("last")
                or ticker.get("close")
                or 0
            )
            if not is_valid_number(entry_price) or entry_price <= 0:
                logger.warning(
                    "Invalid price for %s — skipping open.", symbol
                )
                return
        except Exception as e:
            logger.error("Failed to get ticker for %s (%s); details redacted.", symbol, _safe_error_summary(e))
            return

        try:
            balance = float(
                self.exchange.get_balance(self.config.quote_currency)
            )
        except Exception:
            balance = self.current_balance

        sl  = calculate_stop_loss(entry_price,  self.config.stop_loss_percent,  side)
        tp  = calculate_take_profit(entry_price, self.config.take_profit_percent, side)
        actual_stop_pct = abs(float(entry_price) - float(sl)) / float(entry_price) * 100.0
        qty = calculate_position_size(
            symbol            = symbol,
            entry_price       = entry_price,
            balance           = balance,
            risk_percent      = self.config.risk_per_trade,
            stop_loss_percent = actual_stop_pct,
            mode              = getattr(self.config, "position_size_mode", "risk_percent"),
            fixed_amount      = getattr(self.config, "fixed_position_quote", 100.0),
        )
        if qty <= 0:
            logger.warning("Calculated qty <= 0 for %s — skipping.", symbol)
            return

        try:
            order, intent_key = self._submit_order_with_intent(
                symbol, "buy", qty, "entry"
            )
        except Exception as e:
            logger.error("Order placement failed for %s (%s); details redacted.", symbol, _safe_error_summary(e))
            return

        order = self._cancel_unfilled_entry_remainder(symbol, order, intent_key)
        executed_price = float(order.get("executed_price") or 0.0)
        executed_qty = float(order.get("executed_qty") or order.get("executed_quantity") or 0.0)
        if executed_price <= 0 or executed_qty <= 0 or executed_qty > qty * 1.000001:
            self.recovery_required = True
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "execution_unknown"
            self._persist_state()
            logger.critical(
                "Entry result for %s is not verifiable; trading blocked pending reconciliation.",
                symbol,
            )
            return
        if executed_qty + 1e-12 < qty or str(order.get("status") or "").lower() not in ("closed", "filled"):
            self.recovery_required = True
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "partial_fill_review"
            logger.critical("Partial/unconfirmed entry for %s; trading is halted for reconciliation.", symbol)
        # Recalculate stop and target from the actual exchange fill price.
        # Direct entries derive initial levels from config and re-anchor them
        # to the exchange-confirmed fill rather than the pre-submit quote.
        sl = calculate_stop_loss(
            executed_price, getattr(self.config, "stop_loss_percent", 2.0), side
        )
        tp = calculate_take_profit(
            executed_price, getattr(self.config, "take_profit_percent", 5.0), side
        )
        trade_id       = str(uuid.uuid4())

        with self.lock:
            if not self.recovery_required:
                self.pending_orders.pop(intent_key, None)
            self.positions[symbol] = {
                "trade_id":            trade_id,
                "side":                side,
                "entry_price":         executed_price,
                "quantity":            executed_qty,
                # Preserve exchange identity so restart recovery can attribute
                # this direct-entry fill just like a confirmation-based entry.
                "entry_order_id":      order.get("order_id"),
                "entry_client_order_id": order.get("client_order_id"),
                "entry_executed_qty":  executed_qty,
                "entry_fee_quote":     self._fee_in_quote(
                    order, symbol, executed_price,
                    getattr(self.config, "quote_currency", "USDT")
                ),
                "stop_loss":           float(sl),
                "take_profit":         float(tp),
                "highest_price":       executed_price,
                "break_even_active":   False,
                "entry_time":          datetime.now().isoformat(),
                "trailing_distance_pct": float(
                    getattr(self.config, "trailing_distance_pct", 1.5)
                ),
            }
            if self.positions[symbol]["entry_fee_quote"] is None:
                self.recovery_required = True
                self.positions[symbol]["fee_status"] = "entry_fee_unavailable"
            self._persist_state()

        # A direct entry must receive the same exchange-side protection as a
        # confirmation-based entry. Protect observed partial exposure as well.
        try:
            self._install_exchange_protection(symbol, self.positions[symbol])
        except Exception as exc:
            logger.critical("Position %s remains under recovery lock (%s); details redacted.", symbol, _safe_error_summary(exc))

        log_trade(
            {
                "symbol":   symbol,
                "side":     side,
                "price":    executed_price,
                "action":   "open",
                "trade_id": trade_id,
            },
            self.trade_log_file,
        )
        logger.info(
            "📈 Opened LONG %s @ %.6f | Qty=%.4f SL=%.6f TP=%.6f",
            symbol, executed_price, executed_qty, sl, tp,
        )

        # Live exchange fills are intentionally not written to the learner.
        # Keep the paper/signal learning dataset isolated from real-money outcomes.

    # ──────────────────────────────────────────────────────────────────
    # Performance Update
    # ──────────────────────────────────────────────────────────────────

    def _update_performance(self) -> None:
        if not self.exchange:
            return
        try:
            self.current_balance = float(
                self.exchange.get_balance(self.config.quote_currency)
            )
        except Exception:
            pass