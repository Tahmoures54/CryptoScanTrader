"""Deterministic, fail-closed reducer for Binance Spot User Data Stream events.

This module deliberately does not open sockets or issue exchange commands. A
transport may pass decoded Binance events to this reducer; events are evidence
for REST reconciliation, never authority to mutate positions or cancel orders.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Optional, Tuple


TERMINAL_ORDER_STATES = {"FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}

TERMINAL_LIST_STATES = {"ALL_DONE"}
_LIST_STATUS_RANK = {"EXEC_STARTED": 0, "EXECUTING": 1, "ALL_DONE": 2}


def _order_status_regresses(previous: str, current: str) -> bool:
    """Reject clear non-terminal execution-status regressions at equal fill."""
    previous = str(previous or "").upper()
    current = str(current or "").upper()
    return (
        previous == "PARTIALLY_FILLED" and current in {"NEW", "PENDING_NEW"}
    ) or (
        previous == "NEW" and current == "PENDING_NEW"
    )


def new_user_stream_state() -> Dict[str, Any]:
    return {
        "connected": False,
        "connected_at": None,
        "last_event_at": None,
        "last_event_time": None,
        "last_disconnect_at": None,
        "disconnect_reason": None,
        "needs_rest_reconciliation": False,
        "orders": {},
        "order_lists": {},
        "seen_event_ids": [],
        "last_error": None,
    }


def _number(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() and result >= 0 else None


def _event_time(event: Dict[str, Any]) -> int:
    try:
        return int(event.get("T") or event.get("E") or 0)
    except (TypeError, ValueError):
        return 0


def _fingerprint(event: Dict[str, Any]) -> str:
    payload = json.dumps(event, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ingest_user_stream_event(
    current: Optional[Dict[str, Any]], payload: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply one decoded Binance event without changing trading exposure."""
    state = dict(current or new_user_stream_state())
    state.setdefault("orders", {})
    state.setdefault("order_lists", {})
    state.setdefault("seen_event_ids", [])
    state.setdefault("needs_rest_reconciliation", False)

    if not isinstance(payload, dict):
        return state, {"accepted": False, "reason": "invalid_payload"}

    event = payload.get("event") if isinstance(payload.get("event"), dict) else payload
    if not isinstance(event, dict):
        return state, {"accepted": False, "reason": "invalid_event"}
    event_type = str(event.get("e") or "").strip()
    if event_type not in {
        "executionReport", "listStatus", "outboundAccountPosition",
        "balanceUpdate", "externalLockUpdate", "eventStreamTerminated",
        "serverShutdown",
    }:
        return state, {"accepted": False, "reason": "unsupported_event_type"}

    event_id = _fingerprint(event)
    seen = list(state.get("seen_event_ids") or [])
    if event_id in seen:
        return state, {
            "accepted": False, "duplicate": True, "event_type": event_type,
            "reason": "duplicate_event",
        }

    seen.append(event_id)
    state["seen_event_ids"] = seen[-2000:]
    now = datetime.now(timezone.utc).isoformat()
    state["last_event_at"] = now
    event_time = _event_time(event)
    state["last_event_time"] = max(int(state.get("last_event_time") or 0), event_time)

    if event_type in {"eventStreamTerminated", "serverShutdown"}:
        state["connected"] = False
        state["connected_at"] = None
        state["last_disconnect_at"] = now
        state["disconnect_reason"] = "exchange_" + event_type
        state["needs_rest_reconciliation"] = True
        return state, {
            "accepted": True, "event_type": event_type,
            "requires_reconciliation": True,
        }

    if event_type == "executionReport":
        symbol = str(event.get("s") or "").upper()
        order_id = event.get("i")
        status = str(event.get("X") or "UNKNOWN").upper()
        execution_type = str(event.get("x") or "UNKNOWN").upper()
        cumulative = _number(event.get("z"))
        if not symbol or order_id is None or not status or cumulative is None or event_time <= 0:
            state["last_error"] = "malformed_execution_report"
            return state, {
                "accepted": False, "event_type": event_type,
                "reason": "missing_or_invalid_order_fields",
            }
        key = f"{symbol}:{order_id}"
        previous = dict((state["orders"]).get(key) or {})
        previous_time = int(previous.get("transaction_time") or 0)
        previous_fill = _number(previous.get("cumulative_filled_qty")) or Decimal("0")
        stale = event_time > 0 and previous_time > event_time
        conflict = bool(previous.get("conflict"))
        merged_status = status
        if cumulative < previous_fill:
            stale = True
            cumulative = previous_fill
        elif previous.get("status") in TERMINAL_ORDER_STATES and status != previous.get("status"):
            conflict = True
            merged_status = "CONFLICT"
        elif (
            cumulative == previous_fill
            and _order_status_regresses(str(previous.get("status") or ""), status)
        ):
            stale = True
        elif stale:
            merged_status = str(previous.get("status") or status)
        if stale and not conflict:
            return state, {
                "accepted": False, "stale": True, "event_type": event_type,
                "order_key": key, "reason": "out_of_order_event",
            }

        if conflict:
            merged_status = "CONFLICT"

        list_id = event.get("g")
        try:
            list_id = str(int(list_id)) if list_id is not None and int(list_id) >= 0 else None
        except (TypeError, ValueError):
            list_id = None
        record = {
            "symbol": symbol,
            "order_id": str(order_id),
            "client_order_id": event.get("c"),
            "order_list_id": list_id,
            "side": event.get("S"),
            "order_type": event.get("o"),
            "execution_type": execution_type,
            "status": merged_status,
            "cumulative_filled_qty": str(cumulative),
            "last_executed_qty": str(_number(event.get("l")) or Decimal("0")),
            "last_executed_price": event.get("L"),
            "transaction_time": max(previous_time, event_time),
            "trade_id": event.get("t"),
            "event_id": event_id,
            "conflict": conflict,
        }
        state["orders"][key] = record
        if len(state["orders"]) > 2000:
            state["orders"] = dict(sorted(
                state["orders"].items(),
                key=lambda item: int(item[1].get("transaction_time") or 0),
            )[-2000:])
        if list_id is not None:
            return state, {
                "accepted": True, "event_type": event_type,
                "order_key": key, "order_list_id": list_id,
                "requires_reconciliation": True,
            }
        return state, {
            "accepted": True, "event_type": event_type,
            "order_key": key, "requires_reconciliation": False,
        }

    if event_type == "listStatus":
        symbol = str(event.get("s") or "").upper()
        list_id = event.get("g")
        if not symbol or list_id is None or event_time <= 0:
            return state, {
                "accepted": False, "event_type": event_type,
                "reason": "missing_order_list_identity",
            }
        list_id = str(list_id)
        key = f"{symbol}:{list_id}"
        previous = dict((state["order_lists"]).get(key) or {})
        previous_time = int(previous.get("transaction_time") or 0)
        if event_time > 0 and previous_time > event_time:
            return state, {
                "accepted": False, "stale": True, "event_type": event_type,
                "order_list_key": key, "reason": "out_of_order_event",
            }
        status = str(event.get("L") or "UNKNOWN").upper()
        previous_status = str(previous.get("status") or "").upper()
        if (
            previous_status not in TERMINAL_LIST_STATES
            and _LIST_STATUS_RANK.get(previous_status, -1)
            > _LIST_STATUS_RANK.get(status, -1)
        ):
            return state, {
                "accepted": False, "stale": True, "event_type": event_type,
                "order_list_key": key, "reason": "order_list_status_regression",
            }
        children = event.get("O") if isinstance(event.get("O"), list) else []
        child_ids = []
        for child in children:
            if isinstance(child, dict) and child.get("i") is not None:
                child_ids.append(str(child["i"]))
        conflict = bool(previous.get("conflict"))
        if previous.get("status") in TERMINAL_LIST_STATES and status != previous.get("status"):
            conflict = True
        if conflict:
            status = "CONFLICT"
        state["order_lists"][key] = {
            "symbol": symbol,
            "order_list_id": list_id,
            "contingency_type": event.get("c"),
            "list_status_type": event.get("l"),
            "status": status,
            "child_order_ids": sorted(set(child_ids)),
            "transaction_time": max(previous_time, event_time),
            "event_id": event_id,
            "conflict": conflict,
        }
        if len(state["order_lists"]) > 1000:
            state["order_lists"] = dict(sorted(
                state["order_lists"].items(),
                key=lambda item: int(item[1].get("transaction_time") or 0),
            )[-1000:])
        return state, {
            "accepted": True, "event_type": event_type,
            "order_list_key": key, "order_list_id": list_id,
            "requires_reconciliation": True,
        }

    if event_type in {"outboundAccountPosition", "balanceUpdate", "externalLockUpdate"}:
        return state, {
            "accepted": True, "event_type": event_type,
            "requires_reconciliation": False,
        }
    return state, {"accepted": False, "reason": "unsupported_event_type"}


def mark_user_stream_disconnected(
    current: Optional[Dict[str, Any]], reason: str = "connection_lost"
) -> Dict[str, Any]:
    state = dict(current or new_user_stream_state())
    state["connected"] = False
    state["connected_at"] = None
    state["last_disconnect_at"] = datetime.now(timezone.utc).isoformat()
    state["disconnect_reason"] = str(reason or "connection_lost")[:200]
    state["needs_rest_reconciliation"] = True
    return state
