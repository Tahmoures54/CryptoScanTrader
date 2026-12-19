"""Authenticated Binance Spot Production User Data Stream transport.

This transport uses the signed WebSocket API subscription. It is deliberately
pinned to the Spot Production endpoint and never submits or changes orders.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

PRODUCTION_WS_API_URL = "wss://ws-api.binance.com:443/ws-api/v3"
logger = logging.getLogger("BinanceSpotProductionUserStream")


def build_signed_subscription(
    api_key: str, api_secret: str, timestamp_ms: int, recv_window: int = 5000
) -> Dict[str, Any]:
    """Build the HMAC-SHA256 signed USER_STREAM subscription request."""
    if not api_key or not api_secret:
        raise ValueError("Binance Production API credentials are required.")
    if not isinstance(timestamp_ms, int) or timestamp_ms <= 0:
        raise ValueError("A positive millisecond timestamp is required.")
    if not isinstance(recv_window, int) or not 1 <= recv_window <= 60000:
        raise ValueError("recv_window must be between 1 and 60000 milliseconds.")

    params = {
        "apiKey": api_key,
        "recvWindow": recv_window,
        "timestamp": timestamp_ms,
    }
    signing_payload = "&".join(
        f"{key}={params[key]}" for key in sorted(params)
    )
    signature = hmac.new(
        api_secret.encode("utf-8"),
        signing_payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    request_id = uuid.uuid4().hex
    return {
        "id": request_id,
        "method": "userDataStream.subscribe.signature",
        "params": {**params, "signature": signature},
    }


class BinanceSpotProductionUserStream:
    """Reconnectable, callback-based Spot Production account event transport."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        on_event: Callable[[Dict[str, Any]], Any],
        on_connected: Callable[[], Any],
        on_disconnected: Callable[[str], Any],
        *,
        recv_window: int = 5000,
        backoff_initial: float = 1.0,
        backoff_max: float = 30.0,
        websocket_app_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        if not api_key or not api_secret:
            raise ValueError("Binance Spot Production credentials are required.")
        if not callable(on_event) or not callable(on_connected) or not callable(on_disconnected):
            raise TypeError("All user stream callbacks must be callable.")
        if not 1 <= int(recv_window) <= 60000:
            raise ValueError("recv_window must be between 1 and 60000 milliseconds.")
        if backoff_initial <= 0 or backoff_max < backoff_initial:
            raise ValueError("Invalid reconnect backoff configuration.")

        self._api_key = api_key
        self._api_secret = api_secret
        self._on_event = on_event
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected
        self._recv_window = int(recv_window)
        self._backoff_initial = float(backoff_initial)
        self._backoff_max = float(backoff_max)
        self._websocket_app_factory = websocket_app_factory
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._app: Any = None
        self._lock = threading.RLock()
        self._connected = False
        self._active_request_id: Optional[str] = None
        self._active_subscription_id: Any = None
        self._subscribed = False
        self._successful_subscriptions = 0

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run, name="Binance-Spot-Production-UserStream", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        with self._lock:
            app = self._app
        if app is not None:
            try:
                app.close()
            except Exception:
                logger.debug("User stream socket close raised during shutdown.")
        self._set_connected(False, "client_stopped")
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, float(timeout)))

    def _set_connected(self, connected: bool, reason: str = "connection_lost") -> None:
        callback = None
        with self._lock:
            if connected and not self._connected:
                self._connected = True
                callback = self._on_connected
            elif not connected and self._connected:
                self._connected = False
                callback = lambda: self._on_disconnected(reason)
        if callback:
            try:
                callback()
            except Exception:
                logger.exception("User stream state callback failed.")

    def _run(self) -> None:
        delay = self._backoff_initial
        while not self._stop_event.is_set():
            try:
                with self._lock:
                    successful_before = self._successful_subscriptions
                factory = self._websocket_app_factory
                if factory is None:
                    import websocket
                    factory = websocket.WebSocketApp
                app = factory(
                    PRODUCTION_WS_API_URL,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                )
                with self._lock:
                    self._app = app
                    self._subscribed = False
                    self._active_request_id = None
                    self._active_subscription_id = None
                app.run_forever(ping_interval=20, ping_timeout=10)
                with self._lock:
                    authenticated_this_cycle = self._successful_subscriptions > successful_before
                if authenticated_this_cycle:
                    delay = self._backoff_initial
                if not self._stop_event.is_set():
                    self._set_connected(False, "websocket_closed")
            except Exception as exc:
                logger.warning("Binance Production user stream transport failed: %s", type(exc).__name__)
                self._set_connected(False, "transport_error")
            finally:
                with self._lock:
                    self._app = None
                    self._subscribed = False
                    self._active_request_id = None
                    self._active_subscription_id = None
            if self._stop_event.wait(delay):
                break
            delay = min(delay * 2.0, self._backoff_max)

    def _is_active_socket(self, ws: Any) -> bool:
        with self._lock:
            return ws is self._app and not self._stop_event.is_set()

    def _on_open(self, ws: Any) -> None:
        if not self._is_active_socket(ws):
            return
        request = build_signed_subscription(
            self._api_key, self._api_secret, int(time.time() * 1000), self._recv_window
        )
        with self._lock:
            self._active_request_id = request["id"]
            self._subscribed = False
        ws.send(json.dumps(request, separators=(",", ":"), ensure_ascii=True))

    def _on_message(self, ws: Any, message: str) -> None:
        if not self._is_active_socket(ws):
            return
        try:
            payload = json.loads(message)
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed Binance user stream frame.")
            return
        if not isinstance(payload, dict):
            return

        with self._lock:
            request_id = self._active_request_id
        if request_id and str(payload.get("id")) == request_id:
            result = payload.get("result")
            if payload.get("status") != 200 or not isinstance(result, dict) or result.get("subscriptionId") is None:
                logger.error("Binance Production user stream subscription was rejected.")
                self._set_connected(False, "subscription_rejected")
                try:
                    ws.close()
                except Exception:
                    pass
                return
            with self._lock:
                if ws is not self._app or self._stop_event.is_set():
                    return
                self._active_subscription_id = result["subscriptionId"]
                self._subscribed = True
                self._successful_subscriptions += 1
            self._set_connected(True)
            return

        with self._lock:
            if ws is not self._app or not self._subscribed or self._stop_event.is_set():
                return
            # Binance WS API events are scoped to the subscription that
            # produced them. Never accept frames from an unknown/stale id.
            if payload.get("subscriptionId") != self._active_subscription_id:
                return
        event = payload.get("event") if isinstance(payload.get("event"), dict) else payload
        if not isinstance(event, dict):
            return
        event_type = str(event.get("e") or "")
        if event_type not in {
            "executionReport", "listStatus", "outboundAccountPosition",
            "balanceUpdate", "externalLockUpdate", "eventStreamTerminated",
            "serverShutdown",
        }:
            return
        try:
            self._on_event(payload)
        except Exception:
            logger.exception("Binance user stream event callback failed.")
            self._set_connected(False, "event_callback_error")
            try:
                ws.close()
            except Exception:
                pass
            return
        if event_type in {"eventStreamTerminated", "serverShutdown"}:
            self._set_connected(False, event_type)
            try:
                ws.close()
            except Exception:
                pass

    def _on_error(self, ws: Any, error: Any) -> None:
        if not self._is_active_socket(ws):
            return
        logger.warning("Binance Production user stream socket error: %s", type(error).__name__)

    def _on_close(self, ws: Any, close_status_code: Any, close_msg: Any) -> None:
        if self._is_active_socket(ws):
            self._set_connected(False, "websocket_closed")
