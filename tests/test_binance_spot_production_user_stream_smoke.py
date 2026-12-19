from scripts.binance_spot_production_user_stream_smoke import summarize_event


def test_summarize_execution_event_excludes_sensitive_amount_fields():
    summary = summarize_event({
        "subscriptionId": 2,
        "event": {
            "e": "executionReport",
            "s": "BTCUSDT",
            "X": "PARTIALLY_FILLED",
            "x": "TRADE",
            "q": "0.01",
            "z": "0.005",
            "p": "65000",
            "Z": "325",
        },
    })

    assert summary == {
        "event_type": "executionReport",
        "symbol": "BTCUSDT",
        "order_status": "PARTIALLY_FILLED",
        "execution_type": "TRADE",
    }
    assert not ({"q", "z", "p", "Z", "price", "quantity"} & set(summary))


def test_summarize_unknown_payload_is_safe():
    assert summarize_event({"event": "not-an-object"}) == {"event_type": "unknown"}
