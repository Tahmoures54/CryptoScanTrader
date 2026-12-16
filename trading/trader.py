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
from .utils import (
    calculate_position_size,
    calculate_stop_loss,
    calculate_take_profit,
    is_valid_number,
    log_trade,
    load_trade_history,
)

logger = logging.getLogger("TradingBot")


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
                    logger.error("BotRegistry.release: %s", e)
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

        # State
        self.positions:     Dict[str, Dict] = {}
        self.pending_orders: Dict[str, Dict] = {}
        self.recovery_required = False
        self.recovery_report: Optional[Dict[str, Any]] = None
        self.state_file = self._resolve_state_file()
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
                    "errors": [str(exc)[:300]],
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
            logger.critical("Could not persist trading state safely: %s", exc)
            return False

    def _load_persistent_state(self) -> None:
        if not self.state_file.exists():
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
            self.recovery_required = bool(self.positions or self.pending_orders)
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

    def _submit_order_with_intent(
        self, symbol: str, side: str, quantity: float, intent: str
    ):
        """Persist an idempotent order intent before sending any exchange request."""
        if self.recovery_required:
            raise RuntimeError("Trading is blocked pending exchange reconciliation.")
        client_order_id = "cs-" + uuid.uuid4().hex[:24]
        intent_key = f"{intent}-intent-{client_order_id}"
        self.pending_orders[intent_key] = {
            "symbol": symbol,
            "side": side,
            "requested_qty": float(quantity),
            "client_order_id": client_order_id,
            "status": "submitting",
            "created_at": datetime.now().isoformat(),
        }
        persisted = self._persist_state()
        if not persisted:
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
            self.pending_orders[intent_key]["error"] = str(exc)[:500]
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

        order_id = order.get("order_id")
        if not order_id:
            self.recovery_required = True
            self.pending_orders[intent_key]["status"] = "cancel_unknown"
            self.pending_orders[intent_key]["error"] = "Open entry has no exchange order ID."
            self._persist_state()
            return order

        try:
            self.exchange.cancel_order(symbol, str(order_id))
            final_order = self.exchange.get_order_status(symbol, str(order_id))
            final_status = str(final_order.get("status") or "").strip().lower().replace(" ", "_")
            if final_status in {"", "not_found", "unknown", "open", "new", "partially_filled", "partial"}:
                raise RuntimeError(f"Order remainder is not confirmed canceled (status={final_status or 'missing'}).")
            order = final_order
            self.pending_orders[intent_key]["status"] = "entry_final_status_confirmed"
            self.pending_orders[intent_key]["execution"] = {
                key: order.get(key)
                for key in ("status", "executed_qty", "executed_quantity", "executed_price")
                if order.get(key) is not None
            }
            self._persist_state()
        except Exception as exc:
            self.recovery_required = True
            self.pending_orders[intent_key]["status"] = "cancel_or_final_status_unknown"
            self.pending_orders[intent_key]["error"] = str(exc)[:500]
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
        installer = getattr(self.exchange, "place_protective_oco", None)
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
        except Exception as exc:
            self.pending_orders[intent_key]["status"] = "protection_submission_unknown"
            self.pending_orders[intent_key]["error"] = str(exc)[:500]
            position["protection_status"] = "unknown"
            self.recovery_required = True
            self._persist_state()
            logger.critical(
                "Exchange protection for %s is unconfirmed; new trading is blocked.",
                symbol,
            )
            raise

        position["protection_order_list_id"] = str(list_id)
        position["protection_status"] = "active"
        position["protection_confirmed_at"] = datetime.now().isoformat()
        self.pending_orders.pop(intent_key, None)
        self._persist_state()
        logger.info("Binance OCO protection confirmed for %s (list %s).", symbol, list_id)

    def _init_exchange(self) -> None:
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
            logger.warning("Could not fetch initial balance: %s", e)

    # ──────────────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────────────

    def start(self) -> None:
        with self.lock:
            if self.recovery_required:
                raise RuntimeError(
                    "Trading is blocked until persisted positions/orders are "
                    "manually reconciled against the exchange."
                )
            if self.running:
                return
            self._stop_event.clear()
            self.running = True
            self.thread  = threading.Thread(
                target=self._run_loop_guarded,
                daemon=True,
                name="TradingBot-Loop",
            )
            self.thread.start()
            logger.info("🚀 SmartBot Engine Started (Spot Only)")

    def stop(self) -> None:
        with self.lock:
            if not self.running:
                return
            self.running = False
            self._stop_event.set()
        if (
            self.thread
            and self.thread.is_alive()
            and self.thread != threading.current_thread()
        ):
            self.thread.join(timeout=10)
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
                "state_file": str(self.state_file),
                "recovery_report_available": self.recovery_report is not None,
                "recovery_report_complete": (
                    bool(self.recovery_report.get("complete"))
                    if self.recovery_report else False
                ),
            }

    def inspect_recovery(self) -> Dict[str, Any]:
        """
        Read-only reconciliation snapshot. This method never clears local state,
        cancels orders, or resumes trading. An operator must decide what each
        exchange-side order/fill represents before exposure can be changed.
        """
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
        open_orders: List[Dict[str, Any]] = []
        history: List[Dict[str, Any]] = []

        try:
            balances = self.exchange.get_balances()
        except Exception as exc:
            errors.append(f"Balance query failed: {str(exc)[:200]}")

        try:
            open_orders = self.exchange.get_open_orders()
        except Exception as exc:
            errors.append(f"Open-order query failed: {str(exc)[:200]}")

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
                    f"Order history query failed for {symbol}: {str(exc)[:200]}"
                )

        protective_lists: List[Dict[str, Any]] = []
        protective_lists_available = True
        if str(getattr(self.config, "exchange", "")).lower() == "binance":
            try:
                protective_lists = self.exchange.get_open_protective_ocos()
            except Exception as exc:
                protective_lists_available = False
                errors.append(f"Open protective OCO query failed: {str(exc)[:200]}")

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
                        f"Order-status query failed for {item.get('symbol')}: {str(exc)[:200]}"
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
            position_report.append({
                "symbol": symbol,
                "local_quantity": position.get("quantity"),
                "exchange_free_base_balance": balances.get(base),
                "base_asset": base,
                "balance_is_attributable_to_bot": False,
                "note": (
                    "Spot balances may include manually held assets or other strategies; "
                    "a balance match does not prove ownership or trade attribution."
                ),
            })

        report = {
            "checked_at": datetime.now().isoformat(),
            "complete": not errors,
            "recovery_required": True,
            "automatic_clear": False,
            "balances_available": not any(e.startswith("Balance query") for e in errors),
            "open_orders_available": not any(e.startswith("Open-order query") for e in errors),
            "protective_order_lists_available": protective_lists_available,
            "open_protective_order_lists": protective_lists,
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

    # ──────────────────────────────────────────────────────────────────
    # Main Loop
    # ──────────────────────────────────────────────────────────────────

    def _run_loop_guarded(self) -> None:
        try:
            self._run_loop()
        except Exception as e:
            logger.exception("💥 Fatal error in bot thread: %s", e)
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
                if self._check_daily_drawdown():
                    logger.critical("🛑 Max drawdown reached. Bot halted.")
                    break

                # ریست شمارنده ورودهای هر سیکل
                self._entries_this_cycle = 0

                self._check_positions()
                self._process_pending_orders()
                self._scan_for_signals()
                self._update_performance()

            except Exception as e:
                logger.error("Error in bot loop: %s", e)

            interval = max(1, getattr(self.config, "check_interval_seconds", 60))
            for _ in range(interval):
                if not self.running or self._stop_event.is_set():
                    break
                time.sleep(1)

    def _account_equity(self) -> float:
        """Value total (free + locked) spot balances in the configured quote asset."""
        balances_getter = getattr(self.exchange, "get_total_balances", None)
        balances = balances_getter() if callable(balances_getter) else self.exchange.get_balances()
        quote = str(getattr(self.config, "quote_currency", "USDT")).upper()
        equity = float(balances.get(quote, 0.0) or 0.0)
        for asset, raw_amount in balances.items():
            asset = str(asset).upper()
            amount = float(raw_amount or 0.0)
            if asset == quote or amount == 0:
                continue
            pair = f"{asset}/{quote}"
            try:
                ticker = self.exchange.get_ticker(pair)
                price = float(ticker.get("last") or ticker.get("close") or 0)
            except Exception as exc:
                raise RuntimeError(f"Cannot value {asset} balance in {quote}: {exc}") from exc
            if not is_valid_number(price) or price <= 0:
                raise RuntimeError(f"Cannot value {asset} balance in {quote}: invalid market price")
            equity += amount * price
        return equity

    def _check_daily_drawdown(self) -> bool:
        max_dd = float(getattr(self.config, "max_drawdown_percent", 10.0))
        if self.starting_balance <= 0:
            return False
        try:
            equity = self._account_equity()
        except Exception as exc:
            logger.critical("Equity valuation failed; circuit breaker is fail-closed: %s", exc)
            return True
        self.current_balance = equity
        dd_pct = (self.starting_balance - equity) / self.starting_balance * 100
        if dd_pct >= max_dd:
            logger.critical(
                "🛑 CIRCUIT BREAKER: equity drawdown %.2f%% >= %.2f%%",
                dd_pct, max_dd,
            )
            return True
        return False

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
                if not self._refresh_exchange_protection_status(symbol, pos):
                    continue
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

                # Binance OCO is the authoritative stop/target on the exchange.
                # Until Binance exposes a verified atomic OCO amend operation,
                # never move only the local stop: that would create a false
                # protection state after a process/network interruption.
                exchange_managed_protection = bool(
                    pos.get("protection_order_list_id")
                    and str(getattr(self.config, "exchange", "")).lower() == "binance"
                )
                if exchange_managed_protection:
                    pos["trailing_sync_status"] = "disabled_until_atomic_oco_replace"
                # ── Break-Even (R-multiple based) ─────────────────
                if not exchange_managed_protection and not pos.get("break_even_active"):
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
                if not exchange_managed_protection and getattr(self.config, "trailing_stop", True):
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
                logger.error("Error checking position %s: %s", symbol, e)

    def _refresh_exchange_protection_status(self, symbol: str, pos: Dict[str, Any]) -> bool:
        """Check native Binance OCO state; return False when reconciliation is required."""
        list_id = pos.get("protection_order_list_id")
        if not list_id or str(getattr(self.config, "exchange", "")).lower() != "binance":
            return True
        getter = getattr(self.exchange, "get_protective_oco_status", None)
        if not callable(getter):
            self.recovery_required = True
            pos["protection_status"] = "status_query_unsupported"
            self._persist_state()
            return False
        try:
            status = getter(symbol, str(list_id))
        except Exception as exc:
            self.recovery_required = True
            pos["protection_status"] = "status_query_unknown"
            pos["protection_error"] = str(exc)[:300]
            self._persist_state()
            logger.critical("Cannot verify Binance OCO for %s; trading halted.", symbol)
            return False

        list_status = str(
            status.get("listOrderStatus") or status.get("listStatusType") or ""
        ).upper()
        if list_status in {"EXECUTING", "NEW"}:
            return True
        if list_status in {"ALL_DONE", "DONE", "REJECT"}:
            reports = status.get("orderReports") or status.get("orders") or []
            filled_ids = []
            for item in reports:
                if not isinstance(item, dict):
                    continue
                order_id = item.get("orderId") or item.get("id")
                if order_id is not None:
                    filled_ids.append(str(order_id))
            history = self.exchange.get_order_history(symbol, limit=100)
            fills = [
                item for item in history
                if str(item.get("order_id") or "") in filled_ids
                and str(item.get("status") or "").lower() in {"closed", "filled"}
                and float(item.get("executed_qty") or 0) > 0
            ]
            if len(fills) == 1:
                fill = fills[0]
                qty = float(fill.get("executed_qty") or 0)
                price = float(fill.get("executed_price") or 0)
                if qty > 0 and price > 0 and qty + 1e-9 >= float(pos.get("quantity") or 0):
                    self._finalize_exchange_protective_fill(symbol, pos, qty, price, fill.get("fee"))
                    return False
            self.recovery_required = True
            pos["protection_status"] = "triggered_reconciliation_required"
            pos["protection_terminal_status"] = list_status
            self._persist_state()
            logger.critical(
                "Binance OCO for %s is terminal but the exact exit fill is not safely attributable; manual reconciliation required.",
                symbol,
            )
            return False

        self.recovery_required = True
        pos["protection_status"] = "unexpected_exchange_status"
        pos["protection_terminal_status"] = list_status or "MISSING"
        self._persist_state()
        logger.critical("Unexpected Binance OCO status for %s: %s", symbol, list_status)
        return False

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
            if not self.positions and not self.pending_orders:
                self.recovery_required = False
            self._persist_state()
        log_trade({
            "symbol": symbol, "side": pos.get("side", "long"),
            "price": exit_price, "pnl": net, "action": "close",
            "reason": "exchange_oco", "trade_id": pos.get("trade_id", ""),
        }, self.trade_log_file)
        logger.info("Binance OCO exit reconciled for %s at %.8f; net PnL %.4f", symbol, exit_price, net)

    def _close_position(self, symbol: str, reason: str = "manual") -> None:
        with self.lock:
            pos = self.positions.get(symbol)
        if not pos:
            return

        exchange_side = "sell" if pos["side"] == "long" else "buy"
        qty           = pos["quantity"]
        fee_rate      = float(getattr(self.config, "trading_fee_pct", 0.1)) / 100.0

        logger.info(
            "📉 Closing %s on %s (%s)", pos["side"].upper(), symbol, reason
        )
        protection_id = pos.get("protection_order_list_id")
        if protection_id:
            cancel_protection = getattr(self.exchange, "cancel_protective_oco", None)
            if not callable(cancel_protection):
                self.recovery_required = True
                pos["protection_status"] = "cancel_unsupported"
                self._persist_state()
                logger.critical("Cannot safely close %s: OCO cancellation is unsupported.", symbol)
                return
            try:
                cancel_protection(symbol, str(protection_id))
                pos["protection_status"] = "cancelled_for_manual_close"
                pos.pop("protection_order_list_id", None)
                self._persist_state()
            except Exception as exc:
                self.recovery_required = True
                pos["protection_status"] = "cancel_unknown"
                pos["protection_error"] = str(exc)[:300]
                self._persist_state()
                logger.critical(
                    "OCO cancellation for %s is uncertain; refusing a second sell order.",
                    symbol,
                )
                return
        try:
            order, intent_key = self._submit_order_with_intent(
                symbol, exchange_side, qty, "close"
            )
        except Exception as e:
            logger.error("Failed to close position for %s: %s", symbol, e)
            return

        executed_qty = float(order.get("executed_qty") or order.get("executed_quantity") or 0.0)
        exit_price = float(order.get("executed_price") or 0.0)
        if (
            executed_qty <= 0
            or exit_price <= 0
            or executed_qty > float(qty) * 1.000001
        ):
            self.recovery_required = True
            with self.lock:
                pos["close_order_uncertain"] = {
                    "order_id": order.get("order_id"),
                    "status": order.get("status"),
                    "requested_qty": float(qty),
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
        # Realized PnL must use exchange-reported commissions, never a fee-rate estimate.
        original_qty = float(pos["quantity"])
        entry_fee_total = pos.get("entry_fee_quote")
        exit_fee = self._fee_in_quote(
            order, symbol, exit_price, getattr(self.config, "quote_currency", "USDT")
        )
        gross_pnl = (
            (exit_price - pos["entry_price"]) * qty
            if pos["side"] == "long"
            else (pos["entry_price"] - exit_price) * qty
        )
        fully_closed = executed_qty + 1e-12 >= original_qty
        if entry_fee_total is None or exit_fee is None:
            self.recovery_required = True
            if not fully_closed:
                pos["quantity"] = original_qty - executed_qty
                if entry_fee_total is not None:
                    pos["entry_fee_quote"] = float(entry_fee_total) * (
                        pos["quantity"] / original_qty
                    )
            else:
                with self.lock:
                    self.positions.pop(symbol, None)
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "fee_reconciliation_required"
                self.pending_orders[intent_key]["fee_reconciliation"] = {
                    "entry_fee_quote": entry_fee_total,
                    "exit_fee": order.get("fee"),
                    "executed_qty": executed_qty,
                    "executed_price": exit_price,
                    "gross_pnl": gross_pnl,
                }
            self._persist_state()
            logger.critical(
                "Actual commission is unavailable for %s; realized PnL was not estimated and trading is locked.",
                symbol,
            )
            return
        entry_fee = float(entry_fee_total) * (executed_qty / original_qty)
        net_pnl = gross_pnl - entry_fee - float(exit_fee)
        pnl_pct = (
            (exit_price - pos["entry_price"]) / pos["entry_price"] * 100
            if pos["side"] == "long"
            else (pos["entry_price"] - exit_price) / pos["entry_price"] * 100
        )
        if not fully_closed:
            pos["quantity"] = original_qty - executed_qty
            pos["entry_fee_quote"] = float(entry_fee_total) - entry_fee
            pos["close_order_uncertain"] = {
                "order_id": order.get("order_id"),
                "status": order.get("status"),
                "requested_qty": float(qty),
                "executed_qty": executed_qty,
                "client_order_id": self.pending_orders.get(intent_key, {}).get("client_order_id"),
            }
            if intent_key in self.pending_orders:
                self.pending_orders[intent_key]["status"] = "partial_close_review"
            self.recovery_required = True
            # Re-protect the remaining confirmed exposure after the old OCO
            # was cancelled for this close attempt. Never leave the remainder
            # relying only on local stop checks.
            try:
                self._install_exchange_protection(symbol, pos)
            except Exception as exc:
                logger.critical("Remaining quantity for %s is not protected: %s", symbol, exc)
        else:
            with self.lock:
                self.positions.pop(symbol, None)
                self.pending_orders.pop(intent_key, None)

        with self.lock:
            self.total_pnl += net_pnl
            self._persist_state()

        icon = "✅" if net_pnl > 0 else "❌"
        logger.info(
            "%s Closed %s @ %.6f | gross=%.2f fee=%.2f net=%.2f (%.2f%%)",
            icon, symbol, exit_price,
            gross_pnl, entry_fee + exit_fee, net_pnl, pnl_pct,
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
                "pnl":      net_pnl,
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
                self.exchange.get_balance(getattr(self.config, "quote_currency", "USDT"))
            )
        except Exception:
            balance = self.current_balance

        sl  = order["stop_loss_price"]
        tp  = order["take_profit_price"]
        qty = calculate_position_size(
            symbol            = order["symbol"],
            entry_price       = current_price,
            balance           = balance,
            risk_percent      = self.config.risk_per_trade,
            stop_loss_percent = self.config.stop_loss_percent,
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
                "Failed to execute confirmed order for %s: %s",
                order["symbol"], e,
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

        # Anchor protective levels to the actual fill, not the earlier signal
        # or confirmation quote.
        sl = calculate_stop_loss(current_price, self.config.stop_loss_percent, "long")
        tp = calculate_take_profit(current_price, self.config.take_profit_percent, "long")
        trade_id = str(uuid.uuid4())
        with self.lock:
            if not self.recovery_required:
                self.pending_orders.pop(intent_key, None)
            self.positions[order["symbol"]] = {
                "trade_id":            trade_id,
                "side":                "long",
                "entry_price":         current_price,
                "quantity":            qty,
                "entry_fee_quote":     self._fee_in_quote(execution, order["symbol"], fill_price, getattr(self.config, "quote_currency", "USDT")),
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

        # A fully filled Binance Spot entry is not considered operational until
        # its exchange-native OCO protection is confirmed and persisted.
        # Even when a partial fill has raised the recovery lock, protect the
        # confirmed exchange exposure before returning. The lock still blocks
        # every new entry until an operator reconciles the remainder.
        try:
            self._install_exchange_protection(
                order["symbol"], self.positions[order["symbol"]]
            )
        except Exception as exc:
            logger.critical("Position %s remains under recovery lock: %s", order["symbol"], exc)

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
                logger.error("Error scanning %s: %s", raw_symbol, e)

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
            logger.error("Failed to get ticker for %s: %s", symbol, e)
            return

        try:
            balance = float(
                self.exchange.get_balance(getattr(self.config, "quote_currency", "USDT"))
            )
        except Exception:
            balance = self.current_balance

        sl  = calculate_stop_loss(entry_price,  self.config.stop_loss_percent,  side)
        tp  = calculate_take_profit(entry_price, self.config.take_profit_percent, side)
        qty = calculate_position_size(
            symbol            = symbol,
            entry_price       = entry_price,
            balance           = balance,
            risk_percent      = self.config.risk_per_trade,
            stop_loss_percent = self.config.stop_loss_percent,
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
            logger.error("Order placement failed for %s: %s", symbol, e)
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
        # Recalculate SL/TP from the exchange-confirmed fill price so that
        # the native OCO levels are aligned with the actual entry.
        sl = calculate_stop_loss(executed_price, self.config.stop_loss_percent, side)
        tp = calculate_take_profit(executed_price, self.config.take_profit_percent, side)
        trade_id       = str(uuid.uuid4())

        with self.lock:
            if not self.recovery_required:
                self.pending_orders.pop(intent_key, None)
            self.positions[symbol] = {
                "trade_id":            trade_id,
                "side":                side,
                "entry_price":         executed_price,
                "quantity":            executed_qty,
                "entry_fee_quote":     self._fee_in_quote(order, symbol, executed_price, getattr(self.config, "quote_currency", "USDT")),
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

        # Direct and confirmation-based entries must use the same protection
        # path. A partial fill is protected at its confirmed quantity while the
        # recovery lock remains active.
        try:
            self._install_exchange_protection(symbol, self.positions[symbol])
        except Exception as exc:
            logger.critical("Position %s remains under recovery lock: %s", symbol, exc)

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
            self.current_balance = self._account_equity()
        except Exception as exc:
            logger.error("Could not update account equity: %s", exc)