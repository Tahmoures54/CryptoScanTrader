# Multi-timeframe and market-structure context

Use `analysis.market_context.analyze_market_context` to build a descriptive market-context object from Binance-style OHLCV frames.

## Input contract

- Supply one or more completed-candle DataFrames keyed by `15m`, `1h`, `4h`, or `1d`.
- Required columns: `timestamp` (UTC candle-open time), `open`, `high`, `low`, `close`, `volume`.
- Supply an explicit timezone-aware `as_of` decision timestamp.
- The analyzer removes any candle whose close time is later than `as_of`; it rejects malformed, duplicated, unordered, non-finite, negative-volume, and impossible OHLCV data.
- EMA200, MACD histogram, and ATR need sufficient history. A timeframe with fewer than 220 completed candles is reported as unknown and does not vote.

## Multi-timeframe interpretation

The default descriptive weights are 1d=2.0, 4h=1.5, 1h=1.0, and 15m=0.5. A timeframe is bullish only when close > EMA50 > EMA200 and MACD histogram is positive; bearish uses the inverse. Other combinations are neutral. Unknown data is excluded rather than counted as a neutral vote.

The weighted alignment score ranges from -1 to +1. It is not a probability, confidence calibration, or trade recommendation. It is intended as higher-timeframe context, not as a replacement for the existing strategy engine.

## Price structure

Swing highs and lows are confirmed only after the configured number of candles to the right have closed. The module reports nearest confirmed support/resistance levels and detects a close crossing a previously confirmed pivot. Relative volume is compared with a 20-candle mean; a 1.2x threshold is shown as a descriptive volume confirmation.

A breakout is a candidate only. It must still pass strategy, spread/liquidity, risk/reward, and execution-cost checks. This module does not submit orders.

## Example

```python
from analysis.market_context import analyze_market_context

context = analyze_market_context(
    {"15m": candles_15m, "1h": candles_1h, "4h": candles_4h, "1d": candles_1d},
    as_of=decision_timestamp,
)
```

This first delivery exposes a tested, point-in-time analysis API. It does not silently alter existing live signal rankings or trading behavior; integration into scanner presentation should follow after validating real Binance payloads and consumer expectations.
