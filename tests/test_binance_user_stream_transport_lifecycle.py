from trading.binance_user_stream import ingest_user_stream_event, new_user_stream_state


def test_server_shutdown_requires_rest_reconciliation():
    state, result = ingest_user_stream_event(
        new_user_stream_state(),
        {"event": {"e": "serverShutdown", "E": 1700000000100, "T": 1700000000200}},
    )

    assert result["accepted"] is True
    assert result["requires_reconciliation"] is True
    assert state["connected"] is False
    assert state["needs_rest_reconciliation"] is True
    assert state["disconnect_reason"] == "exchange_serverShutdown"
