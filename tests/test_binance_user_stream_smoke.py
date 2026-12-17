from trading.binance_user_stream_transport import BinanceSpotTestnetUserStream
from scripts.binance_spot_testnet_stream_smoke import verify_user_stream_subscription


class _AuthenticatedFakeStream:
    def __init__(self, *, on_connected, **_kwargs):
        self._on_connected = on_connected
        self.connected = False
        self.stopped = False

    def start(self):
        self.connected = True
        self._on_connected()

    def stop(self, timeout=5.0):
        self.stopped = True
        self.connected = False


class _UnauthenticatedFakeStream(_AuthenticatedFakeStream):
    def start(self):
        self.connected = False


def test_readonly_stream_smoke_passes_only_after_subscription_ack():
    assert verify_user_stream_subscription(
        "test-key", "test-secret", timeout=0.1, stream_factory=_AuthenticatedFakeStream
    )


def test_readonly_stream_smoke_fails_without_subscription_ack():
    assert not verify_user_stream_subscription(
        "test-key", "test-secret", timeout=0.01, stream_factory=_UnauthenticatedFakeStream
    )
