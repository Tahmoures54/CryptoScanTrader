import hashlib
import hmac
import json
import threading
import time

import pytest

from trading.binance_user_stream_transport import (
    BinanceSpotProductionUserStream,
    PRODUCTION_WS_API_URL,
    build_signed_subscription,
)


def test_signed_subscription_uses_sorted_hmac_sha256_parameters():
    request = build_signed_subscription("production-test-key", "test-secret", 1700000000000, 5000)
    params = request["params"]
    payload = (
        "apiKey=production-test-key&recvWindow=5000&timestamp=1700000000000"
    )
    expected = hmac.new(
        b"test-secret", payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    assert request["method"] == "userDataStream.subscribe.signature"
    assert params["signature"] == expected
    assert params["apiKey"] == "production-test-key"
    assert params["timestamp"] == 1700000000000
    assert PRODUCTION_WS_API_URL == "wss://ws-api.binance.com/ws-api/v3"
    assert "binance.com/ws-api" not in PRODUCTION_WS_API_URL


@pytest.mark.parametrize(
    "api_key,api_secret,timestamp,recv_window",
    [
        ("", "secret", 1700000000000, 5000),
        ("key", "", 1700000000000, 5000),
        ("key", "secret", 0, 5000),
        ("key", "secret", 1700000000000, 60001),
    ],
)
def test_signed_subscription_rejects_invalid_inputs(api_key, api_secret, timestamp, recv_window):
    with pytest.raises(ValueError):
        build_signed_subscription(api_key, api_secret, timestamp, recv_window)


class _FakeWebSocketApp:
    def __init__(self, url, on_open, on_message, on_error, on_close):
        self.url = url
        self.on_open = on_open
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.sent = []
        self.closed = threading.Event()

    def send(self, message):
        self.sent.append(message)

    def run_forever(self, **kwargs):
        assert self.url == PRODUCTION_WS_API_URL
        assert kwargs["ping_interval"] == 20
        assert kwargs["ping_timeout"] == 10
        self.on_open(self)
        request = json.loads(self.sent[0])
        self.on_message(
            self,
            json.dumps({
                "id": request["id"],
                "status": 200,
                "result": {"subscriptionId": 4},
            }),
        )
        self.on_message(
            self,
            json.dumps({
                "subscriptionId": 4,
                "event": {"e": "outboundAccountPosition", "E": 1700000000000, "u": 1700000000000, "B": []},
            }),
        )
        self.closed.wait(2)

    def close(self):
        self.closed.set()


def test_transport_authenticates_before_forwarding_events_and_stops_cleanly():
    connected = threading.Event()
    event_received = threading.Event()
    disconnected_reasons = []
    events = []
    apps = []

    def factory(*args, **kwargs):
        app = _FakeWebSocketApp(*args, **kwargs)
        apps.append(app)
        return app

    stream = BinanceSpotProductionUserStream(
        "production-test-key",
        "test-secret",
        on_event=lambda event: (events.append(event), event_received.set()),
        on_connected=connected.set,
        on_disconnected=disconnected_reasons.append,
        backoff_initial=0.01,
        backoff_max=0.02,
        websocket_app_factory=factory,
    )
    stream.start()
    try:
        assert connected.wait(1)
        assert event_received.wait(1)
        assert stream.connected is True
        assert len(apps) == 1
        assert json.loads(apps[0].sent[0])["method"] == "userDataStream.subscribe.signature"
        assert events[0]["event"]["e"] == "outboundAccountPosition"
    finally:
        stream.stop()
    assert stream.connected is False
    assert disconnected_reasons == ["client_stopped"]


def test_transport_ignores_events_before_subscription_acknowledgement():
    received = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=received.append,
        on_connected=lambda: None, on_disconnected=lambda reason: None,
    )
    socket = object()
    stream._app = socket
    stream._active_request_id = "active-request"
    stream._on_message(socket, json.dumps({
        "subscriptionId": 4,
        "event": {"e": "outboundAccountPosition", "E": 1700000000000, "u": 1700000000000, "B": []},
    }))
    assert received == []
    assert stream.connected is False


def test_transport_ignores_late_subscription_ack_from_superseded_socket():
    connected = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=lambda event: None,
        on_connected=lambda: connected.append(True), on_disconnected=lambda reason: None,
    )
    old_socket = object()
    current_socket = object()
    stream._app = current_socket
    stream._active_request_id = "current-request"
    stream._on_message(old_socket, json.dumps({
        "id": "current-request", "status": 200,
        "result": {"subscriptionId": 9},
    }))
    assert connected == []
    assert stream.connected is False
    assert stream._subscribed is False


def test_transport_ignores_close_callback_from_superseded_socket():
    disconnected = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=lambda event: None,
        on_connected=lambda: None, on_disconnected=disconnected.append,
    )
    old_socket = object()
    current_socket = object()
    stream._app = current_socket
    stream._connected = True
    stream._subscribed = True
    stream._on_close(old_socket, 1000, "late close")
    assert stream.connected is True
    assert disconnected == []


def test_transport_forwards_events_only_from_authenticated_current_socket():
    received = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=received.append,
        on_connected=lambda: None, on_disconnected=lambda reason: None,
    )
    old_socket = object()
    current_socket = object()
    stream._app = current_socket
    stream._subscribed = True
    stream._active_subscription_id = 4
    event = {"subscriptionId": 4, "event": {"e": "outboundAccountPosition", "E": 1700000000000, "u": 1700000000000, "B": []}}
    stream._on_message(old_socket, json.dumps(event))
    stream._on_message(current_socket, json.dumps(event))
    assert len(received) == 1
    assert received[0]["subscriptionId"] == 4


def test_transport_ignores_events_from_an_unrecognized_subscription_id():
    received = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=received.append,
        on_connected=lambda: None, on_disconnected=lambda reason: None,
    )
    socket = object()
    stream._app = socket
    stream._subscribed = True
    stream._active_subscription_id = 4
    stream._on_message(socket, json.dumps({
        "subscriptionId": 5,
        "event": {"e": "outboundAccountPosition", "E": 1700000000000, "u": 1700000000000, "B": []},
    }))
    assert received == []


def test_transport_ignores_events_without_subscription_id():
    received = []
    stream = BinanceSpotProductionUserStream(
        "production-test-key", "test-secret", on_event=received.append,
        on_connected=lambda: None, on_disconnected=lambda reason: None,
    )
    socket = object()
    stream._app = socket
    stream._subscribed = True
    stream._active_subscription_id = 4
    stream._on_message(socket, json.dumps({
        "event": {"e": "outboundAccountPosition", "E": 1700000000000, "u": 1700000000000, "B": []},
    }))
    assert received == []
