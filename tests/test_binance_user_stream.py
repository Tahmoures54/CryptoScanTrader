from trading.binance_user_stream import (
    ingest_user_stream_event,
    mark_user_stream_disconnected,
    new_user_stream_state,
)


def _execution_report(**overrides):
    event = {
        "e": "executionReport",
        "E": 1700000000100,
        "T": 1700000000100,
        "s": "BTCUSDT",
        "i": 101,
        "c": "take-profit-client",
        "S": "SELL",
        "o": "LIMIT_MAKER",
        "g": 987,
        "x": "TRADE",
        "X": "PARTIALLY_FILLED",
        "z": "0.004",
        "l": "0.004",
        "L": "65000",
        "t": 9001,
    }
    event.update(overrides)
    return {"subscriptionId": 1, "event": event}


def test_user_stream_deduplicates_identical_execution_reports():
    state, first = ingest_user_stream_event(new_user_stream_state(), _execution_report())
    state, second = ingest_user_stream_event(state, _execution_report())

    assert first["accepted"] is True
    assert second["accepted"] is False
    assert second["duplicate"] is True
    assert len(state["orders"]) == 1


def test_user_stream_ignores_out_of_order_lower_cumulative_fill():
    state, _ = ingest_user_stream_event(new_user_stream_state(), _execution_report())
    state, stale = ingest_user_stream_event(
        state,
        _execution_report(E=1700000000200, T=1700000000200, z="0.002", l="0.0", t=9002),
    )

    assert stale["accepted"] is False
    assert stale["stale"] is True
    order = state["orders"]["BTCUSDT:101"]
    assert order["cumulative_filled_qty"] == "0.004"


def test_user_stream_terminal_state_conflict_fails_closed():
    state, _ = ingest_user_stream_event(
        new_user_stream_state(),
        _execution_report(X="CANCELED", x="CANCELED", z="0.0", l="0.0"),
    )
    state, result = ingest_user_stream_event(
        state,
        _execution_report(E=1700000000200, T=1700000000200, X="FILLED", x="TRADE",
                          z="0.01", l="0.01", t=9002),
    )

    assert result["accepted"] is True
    order = state["orders"]["BTCUSDT:101"]
    assert order["status"] == "CONFLICT"
    assert order["conflict"] is True
    assert order["cumulative_filled_qty"] == "0.01"


def test_user_stream_list_status_records_child_order_ids():
    payload = {
        "event": {
            "e": "listStatus",
            "E": 1700000000100,
            "T": 1700000000100,
            "s": "BTCUSDT",
            "g": 987,
            "c": "OCO",
            "l": "EXEC_STARTED",
            "L": "EXECUTING",
            "O": [{"s": "BTCUSDT", "i": 101}, {"s": "BTCUSDT", "i": 102}],
        }
    }
    state, result = ingest_user_stream_event(new_user_stream_state(), payload)

    assert result["accepted"] is True
    assert result["order_list_id"] == "987"
    assert state["order_lists"]["BTCUSDT:987"]["child_order_ids"] == ["101", "102"]


def test_user_stream_rejects_malformed_execution_report_without_order_state():
    state, result = ingest_user_stream_event(
        new_user_stream_state(),
        {"e": "executionReport", "s": "BTCUSDT", "i": 101, "X": "NEW"},
    )

    assert result["accepted"] is False
    assert result["reason"] == "missing_or_invalid_order_fields"
    assert state["orders"] == {}


def test_user_stream_disconnect_requires_rest_reconciliation():
    state = mark_user_stream_disconnected(new_user_stream_state(), "socket_closed")

    assert state["connected"] is False
    assert state["needs_rest_reconciliation"] is True
    assert state["disconnect_reason"] == "socket_closed"



def test_user_stream_rejects_same_timestamp_execution_status_regression():
    state, first = ingest_user_stream_event(
        new_user_stream_state(),
        _execution_report(X="PARTIALLY_FILLED", z="0.004", l="0.004"),
    )
    state, stale = ingest_user_stream_event(
        state,
        _execution_report(X="NEW", z="0.004", l="0.0", t=9002),
    )

    assert first["accepted"] is True
    assert stale["accepted"] is False
    assert stale["stale"] is True
    order = state["orders"]["BTCUSDT:101"]
    assert order["status"] == "PARTIALLY_FILLED"
    assert order["cumulative_filled_qty"] == "0.004"


def test_user_stream_rejects_same_timestamp_oco_list_status_regression():
    first_event = {
        "e": "listStatus", "E": 1700000000100, "T": 1700000000100,
        "s": "BTCUSDT", "g": 987, "c": "OCO",
        "l": "EXEC_STARTED", "L": "EXECUTING",
        "O": [{"s": "BTCUSDT", "i": 101}, {"s": "BTCUSDT", "i": 102}],
    }
    regressed_event = {
        **first_event,
        "l": "EXEC_STARTED", "L": "EXEC_STARTED",
    }
    state, first = ingest_user_stream_event(new_user_stream_state(), {"event": first_event})
    state, stale = ingest_user_stream_event(state, {"event": regressed_event})

    assert first["accepted"] is True
    assert stale["accepted"] is False
    assert stale["stale"] is True
    assert state["order_lists"]["BTCUSDT:987"]["status"] == "EXECUTING"



def test_user_stream_terminal_conflict_remains_sticky():
    state, _ = ingest_user_stream_event(
        new_user_stream_state(),
        _execution_report(X="CANCELED", x="CANCELED", z="0.0", l="0.0"),
    )
    state, conflict = ingest_user_stream_event(
        state,
        _execution_report(E=1700000000200, T=1700000000200,
                          X="FILLED", x="TRADE", z="0.01", l="0.01", t=9002),
    )
    state, later = ingest_user_stream_event(
        state,
        _execution_report(E=1700000000300, T=1700000000300,
                          X="NEW", x="NEW", z="0.01", l="0.0", t=9003),
    )

    assert conflict["accepted"] is True
    assert later["accepted"] is True
    assert state["orders"]["BTCUSDT:101"]["status"] == "CONFLICT"
    assert state["orders"]["BTCUSDT:101"]["conflict"] is True


def test_user_stream_oco_list_conflict_remains_sticky():
    base = {
        "e": "listStatus", "E": 1700000000100, "T": 1700000000100,
        "s": "BTCUSDT", "g": 987, "c": "OCO",
        "l": "EXEC_STARTED", "L": "ALL_DONE",
        "O": [{"s": "BTCUSDT", "i": 101}, {"s": "BTCUSDT", "i": 102}],
    }
    state, _ = ingest_user_stream_event(new_user_stream_state(), {"event": base})
    conflicting = {**base, "E": 1700000000200, "T": 1700000000200, "L": "EXECUTING"}
    state, conflict = ingest_user_stream_event(state, {"event": conflicting})
    later = {**base, "E": 1700000000300, "T": 1700000000300, "L": "EXEC_STARTED"}
    state, _ = ingest_user_stream_event(state, {"event": later})

    assert conflict["accepted"] is True
    assert state["order_lists"]["BTCUSDT:987"]["status"] == "CONFLICT"
    assert state["order_lists"]["BTCUSDT:987"]["conflict"] is True
