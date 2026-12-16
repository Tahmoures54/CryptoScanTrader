"""Research-grade, long-only historical backtesting for Binance Spot data.

Signals are evaluated on a completed candle and entries occur at the next
candle open. Fees and adverse slippage are charged on both sides. This module
has no database writes and never places exchange orders.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

import math
import time

import numpy as np
import pandas as pd

from analysis.indicators import calculate_indicators_df
from analysis.signals import apply_strategy_to_df


@dataclass
class ResearchConfig:
    symbol: str = "BTC/USDT"
    timeframe: str = "1h"
    days: int = 180
    initial_capital: float = 10_000.0
    position_size_pct: float = 10.0
    commission_pct: float = 0.1
    slippage_pct: float = 0.05
    stop_loss_pct: float = 3.0
    take_profit_pct: float = 6.0
    max_open_positions: int = 1
    warmup_bars: int = 220

    def validate(self) -> None:
        if not self.symbol or "/" not in self.symbol:
            raise ValueError("Symbol must use CCXT format, e.g. BTC/USDT.")
        if self.days < 1 or self.days > 3650:
            raise ValueError("days must be between 1 and 3650.")
        if self.initial_capital <= 0:
            raise ValueError("initial_capital must be positive.")
        if not 0 < self.position_size_pct <= 100:
            raise ValueError("position_size_pct must be in (0, 100].")
        if not 0 <= self.commission_pct <= 5 or not 0 <= self.slippage_pct <= 5:
            raise ValueError("Fees and slippage must be between 0 and 5 percent.")
        if not 0 < self.stop_loss_pct <= 50 or not 0 < self.take_profit_pct <= 100:
            raise ValueError("Stop loss / take profit values are outside safe bounds.")
        if self.max_open_positions != 1:
            raise ValueError("Research engine currently supports one position per symbol.")


@dataclass
class BacktestTrade:
    entry_time: str
    exit_time: str
    side: str
    entry_price: float
    exit_price: float
    quantity: float
    notional: float
    gross_pnl: float
    fees: float
    net_pnl: float
    net_return_pct: float
    exit_reason: str
    market_regime: str
    strategy: str


@dataclass
class StrategyBacktestResult:
    symbol: str
    timeframe: str
    strategy: str
    period_start: str
    period_end: str
    initial_capital: float
    final_equity: float
    net_pnl: float
    net_return_pct: float
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    max_drawdown_pct: float
    sharpe_ratio: float
    fees_paid: float
    slippage_pct: float
    commission_pct: float
    trades: List[Dict[str, Any]] = field(default_factory=list)
    by_regime: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class BinanceHistoricalDataProvider:
    """Fetch public OHLCV history via CCXT; API keys are not required."""

    def __init__(self, exchange: Any = None):
        self._exchange = exchange

    def fetch(self, symbol: str, timeframe: str, days: int) -> pd.DataFrame:
        if self._exchange is None:
            try:
                import ccxt
            except ImportError as exc:
                raise RuntimeError("CCXT is required for Binance historical data.") from exc
            self._exchange = ccxt.binance({"enableRateLimit": True})
        exchange = self._exchange
        if not exchange.has.get("fetchOHLCV", False):
            raise RuntimeError("Configured exchange does not support OHLCV history.")
        now_ms = int(time.time() * 1000)
        since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
        rows: List[list] = []
        cursor = since
        page_limit = 1000
        while cursor < now_ms:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=page_limit)
            if not batch:
                break
            rows.extend(batch)
            last_ts = int(batch[-1][0])
            next_cursor = last_ts + 1
            if next_cursor <= cursor or len(batch) < page_limit:
                break
            cursor = next_cursor
            time.sleep(max(float(getattr(exchange, "rateLimit", 0)) / 1000.0, 0.0))
        if not rows:
            raise RuntimeError(f"Binance returned no OHLCV data for {symbol} {timeframe}.")
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
        df = df.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
        # Exclude an unfinished candle to avoid using information that was not
        # available at the time of the simulated decision.
        duration = _timeframe_ms(timeframe)
        df = df[df["timestamp"].astype("int64") // 1_000_000 + duration <= now_ms]
        if len(df) < 30:
            raise RuntimeError("Not enough completed Binance candles were returned.")
        return df.reset_index(drop=True)


def _timeframe_ms(value: str) -> int:
    units = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    try:
        return int(value[:-1]) * units[value[-1]]
    except (ValueError, KeyError, IndexError):
        raise ValueError(f"Unsupported timeframe: {value}")


def _market_regimes(df: pd.DataFrame) -> pd.Series:
    close = pd.to_numeric(df["close"], errors="coerce")
    ema_fast = close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema_slow = close.ewm(span=200, adjust=False, min_periods=200).mean()
    slope = ema_fast.diff(5)
    bullish = (close > ema_slow) & (ema_fast > ema_slow) & (slope > 0)
    bearish = (close < ema_slow) & (ema_fast < ema_slow) & (slope < 0)
    return pd.Series(np.select([bullish, bearish], ["Bullish", "Bearish"], default="Sideways"), index=df.index)


def validate_custom_strategy(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a small safe rule DSL; no eval, Python, or arbitrary code."""
    allowed_indicators = {
        "RSI", "MACD", "MACD Signal", "MACD_Histogram", "EMA_20", "EMA_50",
        "EMA_200", "BB Upper", "BB Lower", "BB Middle", "ATR", "ADX",
        "Stochastic_K", "Stochastic_D", "close", "volume",
    }
    allowed_ops = {"gt", "gte", "lt", "lte", "gt_indicator", "lt_indicator", "cross_above", "cross_below"}
    if not isinstance(spec, dict):
        raise ValueError("Custom strategy must be a JSON object.")
    normalized: Dict[str, Any] = {}
    for side in ("entry", "exit"):
        group = spec.get(side)
        if not isinstance(group, dict):
            raise ValueError(f"Custom strategy requires an {side} rule group.")
        logic = str(group.get("logic", "AND")).upper()
        conditions = group.get("conditions")
        if logic not in {"AND", "OR"} or not isinstance(conditions, list) or not conditions:
            raise ValueError(f"{side} must contain conditions and AND/OR logic.")
        if len(conditions) > 12:
            raise ValueError("Each rule group is limited to 12 conditions.")
        clean = []
        for condition in conditions:
            if not isinstance(condition, dict):
                raise ValueError("Each condition must be an object.")
            indicator = condition.get("indicator")
            op = condition.get("operator")
            if indicator not in allowed_indicators or op not in allowed_ops:
                raise ValueError(f"Unsupported indicator/operator: {indicator}/{op}.")
            item = {"indicator": indicator, "operator": op}
            if op in {"cross_above", "cross_below", "gt_indicator", "lt_indicator"}:
                other = condition.get("crosses")
                if other not in allowed_indicators:
                    raise ValueError("Indicator comparisons require a supported 'crosses' indicator.")
                item["crosses"] = other
            else:
                value = condition.get("value")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise ValueError("Rule values must be finite numbers.")
                item["value"] = float(value)
            clean.append(item)
        normalized[side] = {"logic": logic, "conditions": clean}
    return normalized


def _rule_matches(row: pd.Series, previous: Optional[pd.Series], group: Dict[str, Any]) -> bool:
    outcomes = []
    for rule in group["conditions"]:
        current = row.get(rule["indicator"])
        if pd.isna(current):
            outcomes.append(False)
            continue
        op = rule["operator"]
        if op in {"cross_above", "cross_below", "gt_indicator", "lt_indicator"}:
            right = row.get(rule["crosses"])
            if pd.isna(right):
                outcomes.append(False)
            elif op == "gt_indicator":
                outcomes.append(float(current) > float(right))
            elif op == "lt_indicator":
                outcomes.append(float(current) < float(right))
            elif previous is None:
                outcomes.append(False)
            else:
                prev_left, prev_right = previous.get(rule["indicator"]), previous.get(rule["crosses"])
                if pd.isna(prev_left) or pd.isna(prev_right):
                    outcomes.append(False)
                elif op == "cross_above":
                    outcomes.append(float(prev_left) <= float(prev_right) and float(current) > float(right))
                else:
                    outcomes.append(float(prev_left) >= float(prev_right) and float(current) < float(right))
        else:
            value = float(rule["value"])
            outcomes.append({
                "gt": float(current) > value, "gte": float(current) >= value,
                "lt": float(current) < value, "lte": float(current) <= value,
            }[op])
    return all(outcomes) if group["logic"] == "AND" else any(outcomes)


def _signal_frame(df: pd.DataFrame, strategy: str, custom: Optional[Dict[str, Any]]) -> pd.DataFrame:
    enriched = calculate_indicators_df(df.copy(), min_rows=30)
    for period in (20, 50, 200):
        enriched[f"EMA_{period}"] = enriched["close"].ewm(span=period, adjust=False, min_periods=period).mean()
    if custom is not None:
        spec = validate_custom_strategy(custom)
        signals = []
        previous = None
        for _, row in enriched.iterrows():
            buy = _rule_matches(row, previous, spec["entry"])
            sell = _rule_matches(row, previous, spec["exit"])
            signals.append("Buy Signal" if buy else ("Sell Signal" if sell else "Neutral"))
            previous = row
        enriched["Signal"] = signals
    else:
        signals = apply_strategy_to_df(
            enriched, strategy=strategy, enrich=False, return_frame=True,
            parallel=False, error_policy="raise",
        )
        enriched["Signal"] = signals["signal"].reindex(enriched.index).fillna("Neutral")
    enriched["market_regime"] = _market_regimes(enriched)
    return enriched


def run_strategy_backtest(
    df: pd.DataFrame,
    config: ResearchConfig,
    strategy: str = "indicator_rsi",
    custom_strategy: Optional[Dict[str, Any]] = None,
) -> StrategyBacktestResult:
    """Run a deterministic spot-long simulation with next-open entries."""
    config.validate()
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise ValueError("Historical OHLCV data is empty.")
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = required.difference(df.columns)
    if missing:
        raise ValueError(f"OHLCV data is missing columns: {', '.join(sorted(missing))}.")
    if len(df) < max(config.warmup_bars + 5, 60):
        raise ValueError("Insufficient candles for warm-up and meaningful testing.")
    work = df.copy().reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        work[col] = pd.to_numeric(work[col], errors="coerce")
    if work[list(required - {"timestamp"})].isna().any().any() or (work["close"] <= 0).any():
        raise ValueError("OHLCV data contains invalid prices or volumes.")
    work = _signal_frame(work, strategy, custom_strategy)
    capital = float(config.initial_capital)
    equity_curve = [capital]
    trades: List[BacktestTrade] = []
    position: Optional[Dict[str, Any]] = None
    fees_paid = 0.0
    start_index = max(config.warmup_bars, 1)

    def close_position(index: int, raw_exit: float, reason: str) -> None:
        nonlocal capital, position, fees_paid
        assert position is not None
        exit_price = raw_exit * (1 - config.slippage_pct / 100)
        gross = (exit_price - position["entry_price"]) * position["qty"]
        exit_fee = exit_price * position["qty"] * config.commission_pct / 100
        total_fees = position["entry_fee"] + exit_fee
        net = gross - total_fees
        capital += position["notional"] + net
        fees_paid += total_fees
        trades.append(BacktestTrade(
            entry_time=str(work.iloc[position["entry_index"]]["timestamp"]),
            exit_time=str(work.iloc[index]["timestamp"]),
            side="LONG", entry_price=position["entry_price"], exit_price=exit_price,
            quantity=position["qty"], notional=position["notional"],
            gross_pnl=gross, fees=total_fees, net_pnl=net,
            net_return_pct=(net / position["notional"] * 100) if position["notional"] else 0,
            exit_reason=reason, market_regime=position["regime"], strategy=strategy,
        ))
        position = None

    for i in range(start_index, len(work)):
        row = work.iloc[i]
        # Existing position is managed using this candle's OHLC. If both SL and
        # TP are touched, stop-loss wins (conservative, no optimistic ordering).
        prior_signal = str(work.iloc[i - 1]["Signal"]) if i > 0 else "Neutral"
        if position is not None:
            # Strategy exits are acted on at the next candle open, never at the
            # close of the candle that generated the signal.
            if prior_signal == "Sell Signal":
                close_position(i, float(row["open"]), "strategy_exit")
            else:
                stop_hit = float(row["low"]) <= position["stop"]
                target_hit = float(row["high"]) >= position["target"]
                if stop_hit:
                    close_position(i, position["stop"], "stop_loss")
                elif target_hit:
                    close_position(i, position["target"], "take_profit")
        # A signal from the previous completed candle enters at this candle open.
        if position is None and i > start_index:
            if prior_signal in {"Buy Signal", "Strong Buy"}:
                raw_entry = float(row["open"])
                entry = raw_entry * (1 + config.slippage_pct / 100)
                notional = min(capital, config.initial_capital * config.position_size_pct / 100)
                if notional > 0:
                    qty = notional / entry
                    entry_fee = notional * config.commission_pct / 100
                    capital -= notional
                    position = {
                        "entry_index": i, "entry_price": entry, "qty": qty,
                        "notional": notional, "entry_fee": entry_fee,
                        "stop": entry * (1 - config.stop_loss_pct / 100),
                        "target": entry * (1 + config.take_profit_pct / 100),
                        "regime": str(work.iloc[i - 1]["market_regime"]),
                    }
                    # The entry candle can also hit a protective level. Apply
                    # the same conservative stop-first rule to that candle.
                    if float(row["low"]) <= position["stop"]:
                        close_position(i, position["stop"], "stop_loss")
                    elif float(row["high"]) >= position["target"]:
                        close_position(i, position["target"], "take_profit")
        mark = capital + (position["qty"] * float(row["close"]) - position["entry_fee"] if position else 0.0)
        equity_curve.append(mark)

    if position is not None:
        close_position(len(work) - 1, float(work.iloc[-1]["close"]), "end_of_data")
        equity_curve[-1] = capital

    net_pnl = capital - config.initial_capital
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl < 0]
    gross_wins = sum(t.net_pnl for t in wins)
    gross_losses = abs(sum(t.net_pnl for t in losses))
    returns = np.diff(np.asarray(equity_curve, dtype=float)) / np.maximum(np.asarray(equity_curve[:-1], dtype=float), 1e-12)
    sharpe = float(np.mean(returns) / np.std(returns) * math.sqrt(365 * 24 * 60 / _timeframe_minutes(config.timeframe))) if len(returns) > 1 and np.std(returns) > 0 else 0.0
    peaks = np.maximum.accumulate(equity_curve)
    drawdowns = (np.asarray(equity_curve) - peaks) / np.maximum(peaks, 1e-12) * 100
    by_regime: Dict[str, Dict[str, Any]] = {}
    for regime in ("Bullish", "Bearish", "Sideways"):
        subset = [t for t in trades if t.market_regime == regime]
        subset_wins = [t for t in subset if t.net_pnl > 0]
        subset_losses = [t for t in subset if t.net_pnl < 0]
        by_regime[regime] = {
            "trades": len(subset), "net_pnl": round(sum(t.net_pnl for t in subset), 4),
            "win_rate_pct": round(len(subset_wins) / len(subset) * 100, 2) if subset else 0.0,
            "profit_factor": round(sum(t.net_pnl for t in subset_wins) / abs(sum(t.net_pnl for t in subset_losses)), 3) if subset_losses else (None if subset_wins else 0.0),
        }
    timestamps = work["timestamp"]
    return StrategyBacktestResult(
        symbol=config.symbol, timeframe=config.timeframe, strategy="custom" if custom_strategy else strategy,
        period_start=str(timestamps.iloc[0]), period_end=str(timestamps.iloc[-1]),
        initial_capital=config.initial_capital, final_equity=round(capital, 4),
        net_pnl=round(net_pnl, 4), net_return_pct=round(net_pnl / config.initial_capital * 100, 4),
        total_trades=len(trades), wins=len(wins), losses=len(losses),
        win_rate_pct=round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        profit_factor=round(gross_wins / gross_losses, 3) if gross_losses else (None if gross_wins else 0.0),
        max_drawdown_pct=round(float(abs(np.nanmin(drawdowns))) if len(drawdowns) else 0.0, 3),
        sharpe_ratio=round(sharpe, 3), fees_paid=round(fees_paid, 4),
        slippage_pct=config.slippage_pct, commission_pct=config.commission_pct,
        trades=[asdict(t) for t in trades], by_regime=by_regime,
    )


def _timeframe_minutes(value: str) -> int:
    return _timeframe_ms(value) // 60_000


def compare_strategies(
    df: pd.DataFrame,
    config: ResearchConfig,
    strategies: Iterable[str],
    custom_strategy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    names = list(dict.fromkeys(strategies))
    if not names:
        raise ValueError("Select at least one strategy to compare.")
    results = [
        run_strategy_backtest(df, config, name, custom_strategy if name == "custom" else None).to_dict()
        for name in names
    ]
    return {
        "symbol": config.symbol, "timeframe": config.timeframe,
        "cost_model": {"commission_pct_per_side": config.commission_pct, "slippage_pct_per_side": config.slippage_pct},
        "results": results,
        "ranking": sorted(
            [{"strategy": r["strategy"], "net_return_pct": r["net_return_pct"],
              "max_drawdown_pct": r["max_drawdown_pct"], "profit_factor": r["profit_factor"],
              "trades": r["total_trades"]} for r in results],
            key=lambda item: (item["net_return_pct"], -item["max_drawdown_pct"]), reverse=True,
        ),
        "warning": "Historical simulation only. Results are not a promise of future returns; validate out-of-sample and on Spot Testnet.",
    }
