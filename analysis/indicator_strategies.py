"""Rule-based indicator strategies for the shared signal engine.

These strategies consume the canonical indicator columns produced by
analysis.indicators.calculate_indicators_df. They never place orders and
return the same normalized signal contract as the existing strategies.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional


def _number(row: Any, *keys: str) -> Optional[float]:
    for key in keys:
        try:
            value = row.get(key) if hasattr(row, "get") else None
            if value is None or isinstance(value, bool):
                continue
            number = float(value)
            if math.isfinite(number):
                return number
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _result(direction: int, reason: str, confidence: int = 72) -> Dict[str, Any]:
    if direction > 0:
        signal, action, score = "Buy Signal", "BUY", 28.0
    elif direction < 0:
        signal, action, score = "Sell Signal", "SELL", -28.0
    else:
        signal, action, score = "Neutral", "WAIT", 0.0
    return {
        "signal": signal,
        "Signal": signal,
        "score": score,
        "confidence": confidence if direction else 35,
        "risk": "Medium",
        "risk_level": "Medium",
        "reasons": reason,
        "action": action,
        "quality": 1.0,
        "long_score": max(0.0, score),
        "tradable_long": direction > 0,
        "completeness": 1.0 if direction else 0.0,
        "components": {"indicator_strategy": score},
    }


def rsi_strategy(row: Any) -> Dict[str, Any]:
    """Trade RSI re-entry from oversold/overbought zones (30/70)."""
    current = _number(row, "RSI", "rsi")
    previous = _number(row, "RSI_prev", "rsi_prev")
    if current is None or previous is None:
        return _result(0, "RSI strategy: current and previous RSI values are required.")
    if previous <= 30.0 and current > 30.0:
        return _result(1, f"RSI crossed back above 30 ({previous:.1f} → {current:.1f}).")
    if previous >= 70.0 and current < 70.0:
        return _result(-1, f"RSI crossed back below 70 ({previous:.1f} → {current:.1f}).")
    return _result(0, f"No RSI re-entry signal (RSI {current:.1f}).")


def macd_strategy(row: Any) -> Dict[str, Any]:
    """Trade MACD/signal-line crossovers."""
    macd = _number(row, "MACD", "macd")
    signal = _number(row, "MACD Signal", "MACD_Signal", "macd_signal")
    prev_macd = _number(row, "MACD_prev", "macd_prev")
    prev_signal = _number(row, "MACD_Signal_prev", "macd_signal_prev")
    if None in (macd, signal, prev_macd, prev_signal):
        return _result(0, "MACD strategy: current and previous MACD lines are required.")
    if prev_macd <= prev_signal and macd > signal:
        return _result(1, "MACD bullish crossover.")
    if prev_macd >= prev_signal and macd < signal:
        return _result(-1, "MACD bearish crossover.")
    return _result(0, "No MACD crossover.")


def bollinger_strategy(row: Any) -> Dict[str, Any]:
    """Trade price re-entry from outside the Bollinger Bands."""
    close = _number(row, "close", "Close", "Price")
    lower = _number(row, "BB Lower", "BB_Lower")
    upper = _number(row, "BB Upper", "BB_Upper")
    prev_close = _number(row, "Close_prev", "close_prev")
    prev_lower = _number(row, "BB_Lower_prev", "BB Lower_prev")
    prev_upper = _number(row, "BB_Upper_prev", "BB Upper_prev")
    if None in (close, lower, upper, prev_close):
        return _result(0, "Bollinger strategy: current close/bands and previous close are required.")
    if prev_lower is not None and prev_close <= prev_lower and close > lower:
        return _result(1, "Price re-entered above the lower Bollinger Band.")
    if prev_upper is not None and prev_close >= prev_upper and close < upper:
        return _result(-1, "Price re-entered below the upper Bollinger Band.")
    return _result(0, "No Bollinger Band re-entry signal.")


def indicator_combo_strategy(row: Any) -> Dict[str, Any]:
    """Require at least two of RSI, MACD and Bollinger to agree."""
    results = (rsi_strategy(row), macd_strategy(row), bollinger_strategy(row))
    bullish = sum(item["action"] == "BUY" for item in results)
    bearish = sum(item["action"] == "SELL" for item in results)
    details = "; ".join(item["reasons"] for item in results if item["action"] != "WAIT")
    if bullish >= 2:
        return _result(1, f"Indicator confluence: {bullish}/3 bullish. {details}", 72 + 5 * (bullish - 2))
    if bearish >= 2:
        return _result(-1, f"Indicator confluence: {bearish}/3 bearish. {details}", 72 + 5 * (bearish - 2))
    return _result(0, f"Insufficient indicator agreement ({bullish} bullish, {bearish} bearish).")


INDICATOR_STRATEGIES = {
    "indicator_rsi": rsi_strategy,
    "indicator_macd": macd_strategy,
    "indicator_bollinger": bollinger_strategy,
    "indicator_combo": indicator_combo_strategy,
}
