from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from analysis.market_context import analyze_market_context


def make_frame(count=300, direction="up", freq="h"):
    timestamps = pd.date_range("2025-01-01", periods=count, freq=freq, tz="UTC")
    progress = np.linspace(0.0, 1.0, count)
    # Accelerating trend makes the MACD histogram direction unambiguous.
    base = (
        100 + 80 * progress ** 1.5
        if direction == "up"
        else 180 - 80 * progress ** 1.5
    )
    close = base + np.sin(np.arange(count) / 5.0) * 0.02
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": close,
        "high": close + 1.0,
        "low": close - 1.0,
        "close": close,
        "volume": np.full(count, 1000.0),
    })


def test_multi_timeframe_context_detects_aligned_uptrend():
    one_hour = make_frame(300, "up")
    four_hour = make_frame(300, "up", "4h")
    as_of = four_hour["timestamp"].iloc[-1] + pd.Timedelta(hours=4)
    result = analyze_market_context(
        {"1h": one_hour, "4h": four_hour}, as_of=as_of
    )
    assert result["overall_direction"] == "bullish"
    assert result["bullish_timeframes"] == 2
    assert result["alignment_score"] == pytest.approx(1.0)
    assert result["is_trade_signal"] is False


def test_unknown_short_history_is_not_counted_as_neutral_vote():
    frame = make_frame(80, "up")
    as_of = frame["timestamp"].iloc[-1] + pd.Timedelta(hours=1)
    result = analyze_market_context({"1h": frame}, as_of=as_of)
    assert result["timeframe_count"] == 0
    assert result["overall_direction"] == "unknown"
    assert result["alignment_score"] == 0.0


def test_incomplete_candle_is_excluded_from_all_context():
    frame = make_frame(300, "up")
    as_of = frame["timestamp"].iloc[-1] + pd.Timedelta(hours=1)
    incomplete = pd.DataFrame([{
        "timestamp": as_of - pd.Timedelta(minutes=30),
        "open": 500.0, "high": 501.0, "low": 499.0,
        "close": 500.0, "volume": 1000.0,
    }])
    frame = pd.concat([frame, incomplete], ignore_index=True)
    result = analyze_market_context({"1h": frame}, as_of=as_of)
    assert result["timeframes"]["1h"]["close"] == pytest.approx(
        float(frame.iloc[-2]["close"])
    )
    assert result["timeframes"]["1h"]["last_candle_open"] == frame.iloc[-2]["timestamp"].isoformat()


def test_price_structure_uses_confirmed_pivot_and_detects_close_breakout():
    count = 70
    timestamps = pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC")
    close = np.full(count, 100.0)
    close[-2] = 109.0
    close[-1] = 112.0
    high = close + 1.0
    low = close - 1.0
    high[30] = 110.0
    low[30] = 99.0
    frame = pd.DataFrame({
        "timestamp": timestamps, "open": close, "high": high,
        "low": low, "close": close, "volume": np.full(count, 1000.0),
    })
    as_of = timestamps[-1] + pd.Timedelta(hours=1)
    result = analyze_market_context(
        {"1h": frame}, as_of=as_of, structure_timeframe="1h", pivot_window=2
    )
    structure = result["price_structure"]
    assert 110.0 in structure["confirmed_swing_highs"]
    assert structure["breakout_up_candidate"] is True
    assert structure["breakout_level"] == pytest.approx(110.0)


@pytest.mark.parametrize("mutation, message", [
    ("duplicate", "Duplicate"),
    ("unordered", "chronological"),
    ("negative_volume", "Volume"),
    ("invalid_range", "high/low"),
])
def test_market_context_rejects_corrupt_ohlcv(mutation, message):
    frame = make_frame(230, "up")
    if mutation == "duplicate":
        frame.loc[10, "timestamp"] = frame.loc[9, "timestamp"]
    elif mutation == "unordered":
        frame.loc[10, "timestamp"], frame.loc[11, "timestamp"] = (
            frame.loc[11, "timestamp"], frame.loc[10, "timestamp"]
        )
    elif mutation == "negative_volume":
        frame.loc[10, "volume"] = -1
    else:
        frame.loc[10, "high"] = frame.loc[10, "low"] - 1
    as_of = frame["timestamp"].max() + pd.Timedelta(hours=1)
    with pytest.raises(ValueError, match=message):
        analyze_market_context({"1h": frame}, as_of=as_of)


def test_market_context_requires_timezone_aware_decision_time():
    frame = make_frame(230, "up")
    with pytest.raises(ValueError, match="timezone-aware"):
        analyze_market_context({"1h": frame}, as_of="2026-01-01T00:00:00")


def test_unknown_timeframe_and_invalid_weights_are_rejected():
    frame = make_frame(230, "up")
    as_of = frame["timestamp"].iloc[-1] + pd.Timedelta(hours=1)
    with pytest.raises(ValueError, match="Unsupported timeframe"):
        analyze_market_context({"2h": frame}, as_of=as_of)
    with pytest.raises(ValueError, match="Invalid timeframe weight"):
        analyze_market_context({"1h": frame}, as_of=as_of, weights={"1h": 0})
