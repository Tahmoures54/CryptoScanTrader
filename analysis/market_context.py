"""Point-in-time multi-timeframe and price-structure context for spot analysis.

This module describes market context; it does not create trade orders or claim
that a confluence score is a calibrated probability.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd


_TIMEFRAME = {
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}
_DEFAULT_WEIGHTS = {"1d": 2.0, "4h": 1.5, "1h": 1.0, "15m": 0.5}


def _utc(value: Any) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return ts.tz_convert("UTC")


def _validated_frame(frame: pd.DataFrame, timeframe: str, as_of: pd.Timestamp) -> pd.DataFrame:
    if timeframe not in _TIMEFRAME:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    required = ("timestamp", "open", "high", "low", "close", "volume")
    missing = [c for c in required if c not in frame.columns]
    if missing:
        raise ValueError(f"Missing OHLCV columns: {', '.join(missing)}")
    out = frame.loc[:, required].copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
    if out["timestamp"].isna().any():
        raise ValueError("Invalid candle timestamp.")
    if out["timestamp"].duplicated().any():
        raise ValueError("Duplicate candle timestamps.")
    if not out["timestamp"].is_monotonic_increasing:
        raise ValueError("Candles must be strictly chronological.")
    for col in ("open", "high", "low", "close", "volume"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    values = out[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("OHLCV values must be finite.")
    if (out[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("OHLC prices must be positive.")
    if (out["volume"] < 0).any():
        raise ValueError("Volume cannot be negative.")
    invalid = (
        (out["high"] < out[["open", "close", "low"]].max(axis=1))
        | (out["low"] > out[["open", "close", "high"]].min(axis=1))
    )
    if invalid.any():
        raise ValueError("Candle high/low does not contain open and close.")
    duration = pd.Timedelta(_TIMEFRAME[timeframe])
    out = out.loc[out["timestamp"] + duration <= as_of].reset_index(drop=True)
    return out


def _timeframe_context(frame: pd.DataFrame) -> Dict[str, Any]:
    close = frame["close"]
    ema20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    ema50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema200 = close.ewm(span=200, adjust=False, min_periods=200).mean()
    macd = close.ewm(span=12, adjust=False, min_periods=12).mean() - close.ewm(
        span=26, adjust=False, min_periods=26
    ).mean()
    macd_signal = macd.ewm(span=9, adjust=False, min_periods=9).mean()
    hist = macd - macd_signal
    high, low = frame["high"], frame["low"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low).abs(), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    if any(pd.isna(series.iloc[-1]) for series in (ema20, ema50, ema200, hist, atr)):
        return {"direction": "unknown", "reason": "Insufficient history for EMA200/MACD/ATR."}
    last = float(close.iloc[-1])
    if last > float(ema50.iloc[-1]) > float(ema200.iloc[-1]) and hist.iloc[-1] > 0:
        direction = "bullish"
    elif last < float(ema50.iloc[-1]) < float(ema200.iloc[-1]) and hist.iloc[-1] < 0:
        direction = "bearish"
    else:
        direction = "neutral"
    return {
        "direction": direction,
        "close": last,
        "ema20": float(ema20.iloc[-1]),
        "ema50": float(ema50.iloc[-1]),
        "ema200": float(ema200.iloc[-1]),
        "macd_histogram": float(hist.iloc[-1]),
        "atr": float(atr.iloc[-1]),
        "last_candle_open": frame["timestamp"].iloc[-1].isoformat(),
        "reason": "Direction requires price/EMA50/EMA200 alignment and MACD histogram confirmation.",
    }


def _price_structure(frame: pd.DataFrame, pivot_window: int, max_levels: int) -> Dict[str, Any]:
    if pivot_window < 1 or max_levels < 1:
        raise ValueError("pivot_window and max_levels must be positive.")
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    close = float(frame["close"].iloc[-1])
    confirmed_highs = []
    confirmed_lows = []
    for i in range(pivot_window, len(frame) - pivot_window):
        left_h, right_h = high[i-pivot_window:i], high[i+1:i+pivot_window+1]
        left_l, right_l = low[i-pivot_window:i], low[i+1:i+pivot_window+1]
        if high[i] >= left_h.max() and high[i] >= right_h.max() and (
            high[i] > left_h.max() or high[i] > right_h.max()
        ):
            confirmed_highs.append((i, float(high[i])))
        if low[i] <= left_l.min() and low[i] <= right_l.min() and (
            low[i] < left_l.min() or low[i] < right_l.min()
        ):
            confirmed_lows.append((i, float(low[i])))
    all_resistance = sorted({p for _, p in confirmed_highs})
    all_support = sorted({p for _, p in confirmed_lows}, reverse=True)
    resistance = [p for p in all_resistance if p > close][:max_levels]
    support = [p for p in all_support if p < close][:max_levels]
    last_resistance = resistance[0] if resistance else None
    last_support = support[0] if support else None
    prev_close = float(frame["close"].iloc[-2]) if len(frame) > 1 else close
    crossed_highs = [p for p in all_resistance if prev_close <= p < close]
    crossed_lows = [p for p in all_support if prev_close >= p > close]
    breakout_level = crossed_highs[-1] if crossed_highs else crossed_lows[-1] if crossed_lows else None
    volume = frame["volume"]
    vol_ma = volume.rolling(20, min_periods=20).mean()
    rel_vol = (
        float(volume.iloc[-1] / vol_ma.iloc[-1])
        if pd.notna(vol_ma.iloc[-1]) and float(vol_ma.iloc[-1]) > 0
        else None
    )
    breakout_up = bool(crossed_highs)
    breakout_down = bool(crossed_lows)
    return {
        "last_close": close,
        "confirmed_swing_highs": [p for _, p in confirmed_highs[-max_levels:]],
        "confirmed_swing_lows": [p for _, p in confirmed_lows[-max_levels:]],
        "resistance_levels": resistance,
        "support_levels": support,
        "nearest_resistance": last_resistance,
        "nearest_support": last_support,
        "relative_volume": rel_vol,
        "breakout_up_candidate": breakout_up,
        "breakout_down_candidate": breakout_down,
        "breakout_volume_confirmed": bool(rel_vol is not None and rel_vol >= 1.2),
        "breakout_status": "up_candidate" if breakout_up else "down_candidate" if breakout_down else "none",
        "breakout_level": breakout_level,
        "note": "Swing points are confirmed only after right-side candles close. Breakout is a candidate, not an execution signal.",
    }


def analyze_market_context(
    frames: Dict[str, pd.DataFrame],
    as_of: Any,
    weights: Optional[Dict[str, float]] = None,
    structure_timeframe: str = "1h",
    pivot_window: int = 2,
    max_levels: int = 3,
) -> Dict[str, Any]:
    """Build timestamp-safe MTF trend alignment and confirmed swing context."""
    if not isinstance(frames, dict) or not frames:
        raise ValueError("At least one timeframe frame is required.")
    decision_time = _utc(as_of)
    weight_map = dict(_DEFAULT_WEIGHTS)
    if weights is not None:
        for key, value in weights.items():
            if key not in _TIMEFRAME or not np.isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"Invalid timeframe weight: {key}")
            weight_map[key] = float(value)
    contexts: Dict[str, Dict[str, Any]] = {}
    valid_frames: Dict[str, pd.DataFrame] = {}
    for timeframe, raw in frames.items():
        clean = _validated_frame(raw, timeframe, decision_time)
        valid_frames[timeframe] = clean
        contexts[timeframe] = (
            _timeframe_context(clean) if len(clean) >= 220
            else {"direction": "unknown", "reason": "Fewer than 220 completed candles."}
        )
    usable = {tf: ctx for tf, ctx in contexts.items()
              if ctx.get("direction") in {"bullish", "bearish", "neutral"}}
    total_weight = sum(weight_map.get(tf, 1.0) for tf in usable)
    signed_weight = sum(
        weight_map.get(tf, 1.0) * (1 if ctx["direction"] == "bullish" else -1 if ctx["direction"] == "bearish" else 0)
        for tf, ctx in usable.items()
    )
    alignment = signed_weight / total_weight if total_weight else 0.0
    bullish = sum(1 for c in usable.values() if c["direction"] == "bullish")
    bearish = sum(1 for c in usable.values() if c["direction"] == "bearish")
    if not usable:
        overall = "unknown"
    elif alignment >= 0.35:
        overall = "bullish"
    elif alignment <= -0.35:
        overall = "bearish"
    else:
        overall = "mixed_or_neutral"
    structure = None
    if structure_timeframe in valid_frames and len(valid_frames[structure_timeframe]) >= pivot_window * 2 + 2:
        structure = _price_structure(valid_frames[structure_timeframe], pivot_window, max_levels)
    return {
        "as_of": decision_time.isoformat(),
        "timeframes": contexts,
        "timeframe_count": len(usable),
        "bullish_timeframes": bullish,
        "bearish_timeframes": bearish,
        "alignment_score": round(float(alignment), 4),
        "overall_direction": overall,
        "price_structure_timeframe": structure_timeframe,
        "price_structure": structure,
        "is_trade_signal": False,
        "limitations": [
            "Requires completed candles only; timestamps are candle-open UTC.",
            "Unknown timeframes are excluded, never treated as neutral votes.",
            "Alignment is a descriptive weighted score, not a win probability.",
            "Breakout candidates require separate risk, liquidity, and execution checks.",
        ],
    }
