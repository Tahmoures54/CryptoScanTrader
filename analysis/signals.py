"""
Signal Generation Engine v7.3
────────────────────────────────────────────────────────────────────────────
CHANGES vs v7.2
───────────────
1. CRITICAL: generate_signals — مقادیر عددی گمشده با None (نه 0.0) پر می‌شوند
   تا learner.py بتواند داده‌های واقعی را از placeholder تشخیص دهد.
2. CRITICAL: composite_strategy — best_result در جهت avg_score انتخاب می‌شود،
   نه صرفاً بر اساس abs(score).
3. FIXED: _ENRICH_COLUMNS حالا "risk_level" را هم می‌نویسد تا با
   trader.py v3.3 (که last_row.get("risk_level") می‌خواند) هماهنگ باشد.
4. FIXED: apply_strategy_to_df حالا کل result dict را به DataFrame
   برمی‌گرداند تا learner به RSI، ADX و همه اندیکاتورها دسترسی داشته باشد.
5. FIXED: _score_to_result حالا "Signal" (با S بزرگ) را هم در خروجی
   می‌گذارد تا trader.py بدون تبدیل نام بتواند بخواند.
"""
from __future__ import annotations

import copy
import logging
import warnings
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import (
    Any, Callable, Dict, Iterator, List,
    Optional, Tuple, Union
)

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ══════════════════════════════════════════════════════════════════════════
CONFIG: Dict[str, Any] = {
    "spot_mode": True,

    "w_trend":      3.0,
    "w_momentum":   2.5,
    "w_macd":       2.0,
    "w_rsi":        1.5,
    "w_bb":         1.5,
    "w_volume":     1.2,
    "w_exhaustion": 1.3,
    "w_structure":  0.8,
    "w_divergence": 1.0,

    "trend_filter_enabled": True,
    "adx_min_trend":   18.0,
    "adx_full_trend":  32.0,
    "di_bias_gain":    2.0,

    "mom_1h_weight":   0.45,
    "mom_24h_weight":  0.55,
    "mom_1h_atr_div":  0.60,
    "mom_24h_atr_div": 2.00,

    "exh_z_trigger":   2.20,
    "exh_z_full":      4.50,
    "exh_rsi_extreme": 82.0,
    "exh_capitulation_gain": 0.55,

    "rsi_oversold":    32,
    "rsi_overbought":  68,
    "rsi_trend_damp":  0.35,
    "rsi_counter_damp": 0.45,

    "bb_gain":            2.40,
    "bb_squeeze_width":   3.00,
    "bb_breakout_bonus":  0.30,

    "macd_cross_bonus":  0.50,
    "macd_norm_gain":    1.50,

    "vol_rel_full":      1.50,
    "vol_dir_gain":      0.80,
    "vol_confirm_boost": 0.12,
    "vol_low_penalty":   0.08,

    "div_lookback":      14,
    "div_min_swing":     2.0,

    "breakout_vol_min":  1.80,
    "breakout_atr_mult": 0.50,

    "q_mcap_micro":       8_000_000,
    "q_mcap_small":      40_000_000,
    "q_mcap_mid":       150_000_000,
    "q_mcap_large":   1_000_000_000,
    "q_micro_mult":  0.35,
    "q_small_mult":  0.60,
    "q_mid_mult":    0.80,
    "q_large_mult":  0.95,
    "high_spread_threshold":   4.0,
    "mid_spread_threshold":    2.0,
    "low_turnover_threshold":  0.4,
    "q_spread_high_mult":   0.60,
    "q_spread_mid_mult":    0.82,
    "q_turnover_mult":      0.70,
    "q_bad_tag_mult":       0.40,
    "min_quality_for_long": 0.50,

    "strong_buy_threshold":   42.0,
    "buy_threshold":          20.0,
    "sell_threshold":        -20.0,
    "strong_sell_threshold": -42.0,

    "min_confidence":        50,
    "min_reasons_for_strong": 3,
    "min_data_completeness": 0.01,

    "conf_w_magnitude":    0.45,
    "conf_w_agreement":    0.30,
    "conf_w_completeness": 0.15,
    "conf_w_quality":      0.10,
    "conf_full_score":     50.0,

    "atr_default_pct": 4.0,
    "atr_min_pct":     0.30,
    "atr_max_pct":    40.00,

    "risk_high_cut":     72.0,
    "risk_extreme_cut":  88.0,
    "risk_low_cut":      38.0,

    "position_base_risk_pct":  1.0,
    "position_atr_stop_mult":  2.0,
    "position_max_pct":       10.0,
    "position_min_pct":        0.5,
    "volatility_target_pct":   3.0,

    "regime_bear_score_cut":  -15.0,
    "regime_bull_score_cut":   15.0,
    "regime_min_sample":       20,

    "max_workers": 4,
    "batch_size":  100,

    # DEPRECATED — kept for backward compat
    "pa_1h_pump":            2.5,
    "pa_1h_dump":           -2.5,
    "pa_24h_trend_up":       4.0,
    "pa_24h_trend_down":    -4.0,
    "pa_score_multiplier":   1.2,
    "vol_change_spike":     60.0,
    "vol_score_bonus":       3.5,
    "rsi_bonus":             5.5,
    "rsi_penalty":          -5.5,
    "macd_bullish_cross":    6.0,
    "macd_bearish_cross":   -6.0,
    "macd_state_bonus":      2.0,
    "bb_lower_touch":        5.0,
    "bb_upper_touch":       -5.0,
    "mcap_penalty_very_low": -8.0,
    "very_low_mcap_threshold": 8_000_000,
    "mcap_penalty_low":     -3.0,
    "low_mcap_threshold":   40_000_000,
    "trend_bearish_penalty": -12.0,
    "confidence_slope":      0.13,
}

_COMPONENTS: Tuple[str, ...] = (
    "trend", "momentum", "macd", "rsi", "bb",
    "volume", "exhaustion", "structure", "divergence",
)

_LEGACY_WEIGHT_ALIASES: Dict[str, str] = {
    "pa": "momentum", "vol": "volume",
    "macd": "macd",   "rsi": "rsi",
    "bb": "bb",
}

_CONFIG_RULES: Dict[str, Tuple] = {
    "strong_buy_threshold":   (float,   0.0,  100.0),
    "buy_threshold":          (float,   0.0,  100.0),
    "sell_threshold":         (float, -100.0,   0.0),
    "strong_sell_threshold":  (float, -100.0,   0.0),
    "min_confidence":         (int,      0,    100),
    "rsi_oversold":           (int,     10,     45),
    "rsi_overbought":         (int,     55,     90),
    "min_quality_for_long":   (float,  0.0,    1.0),
    "adx_min_trend":          (float,  0.0,   60.0),
    "adx_full_trend":         (float,  5.0,  100.0),
    "atr_default_pct":        (float,  0.1,   50.0),
    "position_base_risk_pct": (float,  0.1,    5.0),
    "position_max_pct":       (float,  1.0,   25.0),
}

def validate_config(cfg: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    for key, (typ, lo, hi) in _CONFIG_RULES.items():
        if key not in cfg:
            errors.append(f"Missing config key: '{key}'")
            continue
        try:
            val = typ(cfg[key])
        except (ValueError, TypeError):
            errors.append(f"Config '{key}' must be {typ.__name__}")
            continue
        if not (lo <= val <= hi):
            errors.append(f"Config '{key}' = {val} out of range [{lo}, {hi}]")

    pairs = [
        ("buy_threshold", "strong_buy_threshold", "less than"),
        ("sell_threshold", "strong_sell_threshold", "greater than"),
        ("rsi_oversold", "rsi_overbought", "less than"),
        ("adx_min_trend", "adx_full_trend", "less than"),
    ]
    for a, b, rel in pairs:
        va, vb = cfg.get(a, 0), cfg.get(b, 0)
        if rel == "less than" and va >= vb:
            errors.append(f"{a} must be less than {b}")
        elif rel == "greater than" and va <= vb:
            errors.append(f"{a} must be greater than {b}")

    conf_sum = sum(
        float(cfg.get(k, 0.0))
        for k in ("conf_w_magnitude", "conf_w_agreement",
                  "conf_w_completeness", "conf_w_quality")
    )
    if abs(conf_sum - 1.0) > 1e-6:
        errors.append(
            f"confidence blend weights must sum to 1.0 (got {conf_sum:.3f})"
        )
    return errors

def update_config(new_cfg: Dict[str, Any]) -> List[str]:
    global CONFIG
    CONFIG.update(new_cfg)
    errors = validate_config(CONFIG)
    for _e in errors:
        logger.warning("CONFIG UPDATE WARNING: %s", _e)
    return errors

for _e in validate_config(CONFIG):
    logger.warning("CONFIG WARNING: %s", _e)

_RESULT_SCHEMA: Dict[str, Any] = {
    # v7.3: هر دو نام (lowercase و CamelCase) برای سازگاری با trader/learner
    "signal":         "Neutral",
    "Signal":         "Neutral",      # ← v7.3 اضافه شد
    "score":          0.0,
    "confidence":     25,
    "risk":           "Medium",
    "risk_level":     "Medium",       # ← v7.3 اضافه شد
    "reasons":        "",
    "action":         "WAIT",
    "quality":        1.0,
    "long_score":     0.0,
    "tradable_long":  False,
    "completeness":   0.0,
    "components":     {},
    "regime":         "Unknown",
    "position_size_pct": 0.0,
}

# ══════════════════════════════════════════════════════════════════════════
# PRIMITIVES
# ══════════════════════════════════════════════════════════════════════════

def is_valid_number(x: Any) -> bool:
    if x is None or isinstance(x, bool):
        return False
    try:
        return bool(np.isfinite(float(x)))
    except (ValueError, TypeError, OverflowError):
        return False

def _f(row: Union[dict, pd.Series], *keys: str) -> Optional[float]:
    for k in keys:
        try:
            v = row.get(k) if hasattr(row, "get") else None
        except (KeyError, TypeError):
            v = None
        if is_valid_number(v):
            return float(v)
    return None

def _clip(x: float, lo: float, hi: float) -> float:
    return float(min(max(float(x), lo), hi))

def _tanh(x: float) -> float:
    return float(np.tanh(_clip(x, -20.0, 20.0)))

def _atr_pct_of(row: Union[dict, pd.Series]) -> float:
    c = CONFIG
    atr = _f(row, "ATR %", "ATR_pct", "atr_pct")
    if atr is None:
        atr_abs = _f(row, "ATR", "atr")
        price = _f(row, "Price", "close", "Close")
        if atr_abs is not None and price and price > 0:
            atr = atr_abs / price * 100.0
    if atr is None:
        hv = _f(row, "Historical_Volatility_30d")
        if hv is not None:
            atr = abs(hv) * 100.0 / 19.1
    if atr is None:
        chg = _f(row, "24h Change (%)")
        atr = abs(chg) / 2.5 if chg is not None else c["atr_default_pct"]
    return _clip(atr, c["atr_min_pct"], c["atr_max_pct"])

# ══════════════════════════════════════════════════════════════════════════
# MARKET CONTEXT
# ══════════════════════════════════════════════════════════════════════════

class _Ctx:
    __slots__ = (
        "atr_pct", "adx", "pdi", "mdi", "trend_strength",
        "uptrend", "downtrend", "price",
        "ema_fast", "ema_slow",
    )

    def __init__(self, row: Union[dict, pd.Series]):
        c = CONFIG
        self.atr_pct  = _atr_pct_of(row)
        self.price    = _f(row, "Price", "close", "Close")
        self.adx      = _f(row, "ADX", "adx")
        self.pdi      = _f(row, "+DI", "plus_di", "PLUS_DI")
        self.mdi      = _f(row, "-DI", "minus_di", "MINUS_DI")
        self.ema_fast = _f(row, "EMA50", "ema50")
        self.ema_slow = _f(row, "EMA200", "ema200")

        if self.adx is None:
            self.trend_strength = 0.0
        else:
            span = max(1e-9, c["adx_full_trend"] - c["adx_min_trend"])
            self.trend_strength = _clip(
                (self.adx - c["adx_min_trend"]) / span, 0.0, 1.0
            )

        confirmed = self.trend_strength >= 0.35
        di_up = (self.pdi is not None and self.mdi is not None and self.pdi > self.mdi)
        di_dn = (self.pdi is not None and self.mdi is not None and self.mdi > self.pdi)
        ema_up = (self.ema_fast is not None and self.ema_slow is not None and self.ema_fast > self.ema_slow)
        ema_dn = (self.ema_fast is not None and self.ema_slow is not None and self.ema_fast < self.ema_slow)

        self.uptrend   = bool((confirmed and di_up) or (ema_up and di_up))
        self.downtrend = bool((confirmed and di_dn) or (ema_dn and di_dn))

# ══════════════════════════════════════════════════════════════════════════
# DIRECTIONAL COMPONENTS (بدون تغییر از v7.2)
# ══════════════════════════════════════════════════════════════════════════

def _c_trend(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c = CONFIG
    if not c.get("trend_filter_enabled", True):
        return 0.0, False, []
    v = 0.0
    present = False
    reasons: List[str] = []

    if ctx.adx is not None and ctx.pdi is not None and ctx.mdi is not None:
        present = True
        denom   = ctx.pdi + ctx.mdi
        di_bias = ((ctx.pdi - ctx.mdi) / denom) if denom > 1e-9 else 0.0
        di_term = _clip(di_bias * c["di_bias_gain"], -1.0, 1.0) * ctx.trend_strength
        v += 0.60 * di_term
        if ctx.trend_strength >= 0.35:
            if di_bias > 0:
                reasons.append(f"Bullish trend (ADX {ctx.adx:.0f}, +DI>{ctx.pdi:.1f} -DI>{ctx.mdi:.1f})")
            elif di_bias < 0:
                reasons.append(f"Bearish trend (ADX {ctx.adx:.0f}, -DI>+DI)")

    if ctx.ema_fast is not None and ctx.ema_slow is not None and ctx.ema_slow > 0:
        present = True
        sep = _clip(
            (ctx.ema_fast - ctx.ema_slow) / ctx.ema_slow * 100.0 / max(ctx.atr_pct, 0.5),
            -1.0, 1.0,
        )
        v += 0.25 * sep
        reasons.append(
            "Golden-cross (EMA50>EMA200)" if ctx.ema_fast > ctx.ema_slow
            else "Death-cross (EMA50<EMA200)"
        )

    if ctx.ema_fast is not None and ctx.price is not None and ctx.ema_fast > 0:
        present = True
        dev = _clip(
            (ctx.price - ctx.ema_fast) / ctx.ema_fast * 100.0 / max(ctx.atr_pct, 0.5),
            -1.0, 1.0,
        )
        v += 0.15 * dev

    return _clip(v, -1.0, 1.0), present, reasons


def _c_momentum(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c = CONFIG
    v = 0.0
    w_used = 0.0
    reasons: List[str] = []

    chg_1h  = _f(row, "1h Change (%)", "1h Change", "change_1h")
    chg_24h = _f(row, "24h Change (%)", "24h Change", "change_24h")

    if chg_1h is not None:
        div = max(c["mom_1h_atr_div"] * ctx.atr_pct, 0.40)
        t = _tanh(chg_1h / div)
        v += c["mom_1h_weight"] * t
        w_used += c["mom_1h_weight"]
        if abs(t) > 0.45:
            reasons.append(
                f"{'Short-term thrust' if t > 0 else 'Short-term flush'} "
                f"({chg_1h:+.1f}% / 1h, {chg_1h/div:+.1f} ATR)"
            )

    if chg_24h is not None:
        div = max(c["mom_24h_atr_div"] * ctx.atr_pct, 1.50)
        t = _tanh(chg_24h / div * 0.80)
        v += c["mom_24h_weight"] * t
        w_used += c["mom_24h_weight"]
        if abs(t) > 0.45:
            reasons.append(f"Daily {'uptrend' if t > 0 else 'downtrend'} ({chg_24h:+.1f}%)")

    if w_used <= 0:
        return 0.0, False, []
    return _clip(v / w_used, -1.0, 1.0), True, reasons


def _c_exhaustion(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c = CONFIG
    chg_24h = _f(row, "24h Change (%)")
    rsi     = _f(row, "RSI", "rsi")
    if chg_24h is None and rsi is None:
        return 0.0, False, []

    v = 0.0
    reasons: List[str] = []

    if chg_24h is not None:
        z    = chg_24h / max(ctx.atr_pct, 0.5)
        span = max(1e-9, c["exh_z_full"] - c["exh_z_trigger"])
        if z > c["exh_z_trigger"]:
            mag = _clip((z - c["exh_z_trigger"]) / span, 0.0, 1.0)
            v -= mag
            reasons.append(f"Overextended (+{z:.1f} ATR on the day)")
        elif z < -c["exh_z_trigger"]:
            mag = _clip((abs(z) - c["exh_z_trigger"]) / span, 0.0, 1.0)
            v += mag * c["exh_capitulation_gain"]
            reasons.append(f"Capitulation stretch ({z:.1f} ATR)")

    if rsi is not None and rsi >= c["exh_rsi_extreme"]:
        v -= 0.45
        reasons.append(f"RSI blow-off ({rsi:.0f})")

    return _clip(v, -1.0, 1.0), True, reasons


def _c_rsi(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c = CONFIG
    r = _f(row, "RSI", "rsi")
    if r is None:
        return 0.0, False, []

    lo = float(c["rsi_oversold"])
    hi = float(c["rsi_overbought"])
    reasons: List[str] = []

    if r < lo:
        v = _clip((lo - r) / max(lo - 10.0, 1.0), 0.0, 1.0)
        reasons.append(f"RSI oversold ({r:.1f})")
    elif r > hi:
        v = -_clip((r - hi) / max(90.0 - hi, 1.0), 0.0, 1.0)
        reasons.append(f"RSI overbought ({r:.1f})")
    else:
        v = _clip((r - 50.0) / 40.0, -0.25, 0.25)

    if v < 0 and ctx.uptrend:
        v *= c["rsi_trend_damp"]
        if reasons: reasons[-1] += " (damped: uptrend intact)"
    elif v > 0 and ctx.downtrend:
        v *= c["rsi_counter_damp"]
        if reasons: reasons[-1] += " (damped: downtrend)"

    return _clip(v, -1.0, 1.0), True, reasons


def _c_bb(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c = CONFIG
    price = ctx.price
    bu    = _f(row, "BB Upper", "bb_upper")
    bl    = _f(row, "BB Lower", "bb_lower")

    if price is None or bu is None or bl is None or bu <= bl:
        return 0.0, False, []

    pb = (price - bl) / (bu - bl)
    v  = _clip((0.5 - pb) * c["bb_gain"], -1.0, 1.0)
    reasons: List[str] = []

    if pb <= 0.05:   reasons.append(f"Price at/below lower BB (%B {pb:.2f})")
    elif pb >= 0.95: reasons.append(f"Price at/above upper BB (%B {pb:.2f})")
    elif pb <= 0.20: reasons.append(f"Price near lower BB (%B {pb:.2f})")
    elif pb >= 0.80: reasons.append(f"Price near upper BB (%B {pb:.2f})")

    width = _f(row, "BB Width %", "BB Width", "bb_width_pct")
    if width is not None and width < c["bb_squeeze_width"]:
        if pb >= 0.90:
            v += c["bb_breakout_bonus"]
            reasons.append(f"Squeeze breakout up (width {width:.1f}%)")
        elif pb <= 0.10:
            v -= c["bb_breakout_bonus"]
            reasons.append(f"Squeeze breakdown (width {width:.1f}%)")

    if v < 0 and ctx.uptrend:
        v *= c["rsi_trend_damp"]
    elif v > 0 and ctx.downtrend:
        v *= c["rsi_counter_damp"]

    return _clip(v, -1.0, 1.0), True, reasons


def _c_macd(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c  = CONFIG
    m  = _f(row, "MACD", "macd")
    ms = _f(row, "MACD Signal", "MACD_Signal", "macd_signal")

    if m is None or ms is None:
        hist = _f(row, "MACD_Histogram", "MACD Histogram", "macd_hist")
        if hist is None:
            return 0.0, False, []
        m, ms = hist, 0.0

    price = ctx.price
    scale = abs(price) * ctx.atr_pct / 100.0 if (price and price > 0) else None
    if not scale or scale <= 0:
        scale = max(abs(m), abs(ms), 1e-9)

    v       = _tanh((m - ms) / scale * c["macd_norm_gain"])
    reasons: List[str] = []

    mp  = _f(row, "MACD_prev", "macd_prev")
    msp = _f(row, "MACD_Signal_prev", "MACD_signal_prev", "macd_signal_prev")
    if mp is not None and msp is not None:
        if mp <= msp and m > ms:
            v = _clip(v + c["macd_cross_bonus"], -1.0, 1.0)
            reasons.append("MACD bullish crossover")
        elif mp >= msp and m < ms:
            v = _clip(v - c["macd_cross_bonus"], -1.0, 1.0)
            reasons.append("MACD bearish crossover")

    if not reasons and abs(v) > 0.35:
        reasons.append("MACD above signal" if v > 0 else "MACD below signal")
    return _clip(v, -1.0, 1.0), True, reasons


def _c_volume(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c   = CONFIG
    rel = _f(row, "Relative_Volume", "relative_volume")
    if rel is None:
        vc = _f(row, "Volume Change 24h (%)", "Volume Change 24h")
        if vc is None:
            return 0.0, False, []
        rel = 1.0 + vc / 100.0

    if rel <= 1.0:
        penalty = -_clip((1.0 - rel) * c["vol_low_penalty"], 0.0, 0.15)
        reason  = []
        if rel < 0.5:
            reason.append(f"Volume drying up ({rel:.1f}x avg)")
        return penalty, True, reason

    conviction = _clip((rel - 1.0) / max(c["vol_rel_full"], 1e-9), 0.0, 1.0)
    direction  = 0.0
    for key in ("1h Change (%)", "24h Change (%)"):
        d = _f(row, key)
        if d is not None and abs(d) > 1e-9:
            direction = 1.0 if d > 0 else -1.0
            break

    if direction == 0.0:
        return 0.0, True, []

    v = conviction * direction * c["vol_dir_gain"]
    reasons: List[str] = []
    if conviction > 0.45:
        reasons.append(
            f"Volume {'confirms bullish' if direction > 0 else 'confirms bearish'} ({rel:.1f}x avg)"
        )
    return _clip(v, -1.0, 1.0), True, reasons


def _volume_conviction(row, ctx: _Ctx) -> float:
    c   = CONFIG
    rel = _f(row, "Relative_Volume", "relative_volume")
    if rel is None:
        vc = _f(row, "Volume Change 24h (%)")
        if vc is None:
            return 0.0
        rel = 1.0 + vc / 100.0
    if rel >= 1.0:
        return _clip((rel - 1.0) / max(c["vol_rel_full"], 1e-9), 0.0, 1.0)
    return _clip((rel - 1.0) * 0.3, -0.3, 0.0)


def _c_structure(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    price = ctx.price
    sup   = _f(row, "Support", "support", "Support_1")
    res   = _f(row, "Resistance", "resistance", "Resistance_1")

    if price is None or price <= 0 or (sup is None and res is None):
        return 0.0, False, []

    v       = 0.0
    reasons: List[str] = []
    atr     = max(ctx.atr_pct, 0.5)

    if sup is not None and sup > 0:
        d = (price - sup) / price * 100.0 / atr
        if 0 <= d <= 1.0:
            v += 0.6 * (1.0 - d)
            reasons.append(f"Sitting on support ({sup:.6g})")
        elif d < 0:
            v -= 0.3
            reasons.append(f"Below support ({sup:.6g})")

    if res is not None and res > 0:
        d = (res - price) / price * 100.0 / atr
        if 0 <= d <= 1.0:
            v -= 0.6 * (1.0 - d)
            reasons.append(f"Capped by resistance ({res:.6g})")

    return _clip(v, -1.0, 1.0), True, reasons


def _c_divergence(row, ctx: _Ctx) -> Tuple[float, bool, List[str]]:
    c          = CONFIG
    price_low  = _f(row, "Price_Low_Prev",  "price_low_prev")
    price_high = _f(row, "Price_High_Prev", "price_high_prev")
    rsi_prev   = _f(row, "RSI_Prev",  "rsi_prev")
    rsi_curr   = _f(row, "RSI", "rsi")
    price_curr = ctx.price

    if rsi_curr is None or rsi_prev is None or price_curr is None:
        return 0.0, False, []

    v         = 0.0
    reasons: List[str] = []
    min_swing = c.get("div_min_swing", 2.0)

    if price_low is not None and price_low > 0:
        price_chg = (price_curr - price_low) / price_low * 100
        rsi_chg   = rsi_curr - rsi_prev
        if price_chg < -min_swing and rsi_chg > 3.0:
            strength = _clip(rsi_chg / 15.0, 0.0, 1.0)
            v += 0.7 * strength
            reasons.append(
                f"Bullish divergence (Price ↓{abs(price_chg):.1f}%, RSI ↑{rsi_chg:.1f})"
            )
        elif price_chg > min_swing and rsi_chg < -3.0 and ctx.uptrend:
            v += 0.4
            reasons.append("Hidden bullish divergence (uptrend continuation)")

    if price_high is not None and price_high > 0:
        price_chg = (price_curr - price_high) / price_high * 100
        rsi_chg   = rsi_curr - rsi_prev
        if price_chg > min_swing and rsi_chg < -3.0:
            strength = _clip(abs(rsi_chg) / 15.0, 0.0, 1.0)
            v -= 0.7 * strength
            reasons.append(
                f"Bearish divergence (Price ↑{price_chg:.1f}%, RSI ↓{abs(rsi_chg):.1f})"
            )

    if abs(v) < 0.05:
        return 0.0, False, []
    return _clip(v, -1.0, 1.0), True, reasons


_COMPONENT_FUNCS: Dict[str, Callable] = {
    "trend":      _c_trend,
    "momentum":   _c_momentum,
    "macd":       _c_macd,
    "rsi":        _c_rsi,
    "bb":         _c_bb,
    "volume":     _c_volume,
    "exhaustion": _c_exhaustion,
    "structure":  _c_structure,
    "divergence": _c_divergence,
}

# ══════════════════════════════════════════════════════════════════════════
# QUALITY AXIS
# ══════════════════════════════════════════════════════════════════════════

def _tags_of(row: Union[dict, pd.Series]) -> List[str]:
    try:
        tags = row.get("Tags", []) if hasattr(row, "get") else []
    except (KeyError, TypeError):
        tags = []
    if isinstance(tags, str):
        return [t.strip().lower() for t in tags.split(",") if t.strip()]
    if isinstance(tags, (list, tuple, set)):
        return [str(t).strip().lower() for t in tags if str(t).strip()]
    return []

_BAD_TAGS   = {"scam", "honeypot", "rug", "rugpull", "shitcoin"}
_RISKY_TAGS = {"meme", "memecoin", "degen"}

def _compute_quality(row: Union[dict, pd.Series]) -> Tuple[float, List[str]]:
    c = CONFIG
    q = 1.0
    notes: List[str] = []

    mcap = _f(row, "Market Cap", "market_cap", "MarketCap")
    if mcap is not None:
        if mcap < c["q_mcap_micro"]:
            q *= c["q_micro_mult"]
            notes.append(f"Micro-cap (${mcap/1e6:.1f}M)")
        elif mcap < c["q_mcap_small"]:
            q *= c["q_small_mult"]
            notes.append(f"Small-cap (${mcap/1e6:.0f}M)")
        elif mcap < c["q_mcap_mid"]:
            q *= c["q_mid_mult"]
        elif mcap < c["q_mcap_large"]:
            q *= c["q_large_mult"]

    spread = _f(row, "Spread %", "Spread", "spread_pct")
    if spread is not None:
        if spread > c["high_spread_threshold"]:
            q *= c["q_spread_high_mult"]
            notes.append(f"Wide spread ({spread:.2f}%)")
        elif spread > c["mid_spread_threshold"]:
            q *= c["q_spread_mid_mult"]

    turnover = _f(row, "Turnover Ratio (%)", "Turnover", "turnover")
    if turnover is None:
        vol  = _f(row, "24h Volume", "Volume", "volume")
        if vol is not None and mcap and mcap > 0:
            turnover = vol / mcap
    if turnover is not None and turnover < c["low_turnover_threshold"]:
        q *= c["q_turnover_mult"]
        notes.append(f"Thin turnover ({turnover:.2f})")

    tags = _tags_of(row)
    if any(t in _BAD_TAGS for t in tags):
        q *= c["q_bad_tag_mult"]
        notes.append("Flagged tag (scam/rug)")
    elif any(t in _RISKY_TAGS for t in tags):
        q *= 0.70
        notes.append("Risky tag (meme/degen)")

    return _clip(q, 0.05, 1.0), notes


def _calculate_risk(
    score: float,
    row: Union[dict, pd.Series],
    quality: Optional[float] = None,
) -> str:
    c    = CONFIG
    base = 45.0

    mcap = _f(row, "Market Cap", "market_cap")
    if mcap is not None:
        if mcap < 5_000_000:     base += 30.0
        elif mcap < 20_000_000:  base += 18.0
        elif mcap < 80_000_000:  base += 8.0
        elif mcap > 2_000_000_000: base -= 8.0

    chg_24h = _f(row, "24h Change (%)")
    if chg_24h is not None:
        a = abs(chg_24h)
        if a > 25:   base += 18.0
        elif a > 15: base += 10.0

    atr_pct = _atr_pct_of(row)
    if atr_pct > 12: base += 12.0
    elif atr_pct > 7: base += 6.0

    spread = _f(row, "Spread %", "Spread")
    if spread is not None and spread > c["high_spread_threshold"]:
        base += 12.0

    turnover = _f(row, "Turnover Ratio (%)", "Turnover")
    if turnover is not None and turnover < c["low_turnover_threshold"]:
        base += 10.0

    tags = _tags_of(row)
    if any(t in (_BAD_TAGS | _RISKY_TAGS) for t in tags):
        base += 20.0

    if abs(score) < 12:
        base += 8.0

    if quality is not None:
        base += (1.0 - quality) * 18.0

    if base >= c.get("risk_extreme_cut", 88.0): return "Extreme"
    if base >= c["risk_high_cut"]:              return "High"
    if base <= c["risk_low_cut"]:               return "Low"
    return "Medium"

# ══════════════════════════════════════════════════════════════════════════
# SCORING CORE
# ══════════════════════════════════════════════════════════════════════════

def _resolve_weights(strategy_weights: Optional[Dict[str, float]]) -> Dict[str, float]:
    base = {name: float(CONFIG.get(f"w_{name}", 1.0)) for name in _COMPONENTS}
    if not strategy_weights:
        return base
    out = dict(base)
    for key, mult in strategy_weights.items():
        target = _LEGACY_WEIGHT_ALIASES.get(key, key)
        if target not in out:
            logger.debug("Unknown strategy weight key '%s' ignored.", key)
            continue
        try:
            m = float(mult)
        except (TypeError, ValueError):
            continue
        out[target] = base[target] * m
    return out


def _evaluate_row(
    row: Union[dict, pd.Series],
    strategy_weights: Optional[Dict[str, float]] = None,
    ctx: Optional[_Ctx] = None,
) -> Dict[str, Any]:
    c = CONFIG
    if ctx is None:
        ctx = _Ctx(row)
    weights = _resolve_weights(strategy_weights)

    weighted_sum   = 0.0
    present_weight = 0.0
    total_weight   = 0.0
    bull_weight    = 0.0
    bear_weight    = 0.0
    bullish_hits   = 0
    bearish_hits   = 0
    reasons: List[str]             = []
    components: Dict[str, float]   = {}

    for name in _COMPONENTS:
        w  = weights.get(name, 0.0)
        aw = abs(w)
        total_weight += aw
        if aw <= 0.0:
            continue
        try:
            value, present, comp_reasons = _COMPONENT_FUNCS[name](row, ctx)
        except Exception as exc:
            logger.debug("component '%s' failed: %s", name, exc)
            continue
        if not present:
            continue

        present_weight += aw
        contrib         = w * value
        weighted_sum   += contrib
        components[name] = round(float(value), 4)
        reasons.extend(comp_reasons)

        if contrib > 0:   bull_weight += contrib
        elif contrib < 0: bear_weight += -contrib

        if abs(value) >= 0.25:
            if contrib > 0:   bullish_hits += 1
            elif contrib < 0: bearish_hits += 1

    completeness = (present_weight / total_weight) if total_weight > 0 else 0.0
    denom        = max(present_weight, 0.55 * total_weight)
    score        = (100.0 * weighted_sum / denom) if denom > 0 else 0.0

    conv  = _volume_conviction(row, ctx)
    score *= 1.0 + c["vol_confirm_boost"] * conv
    score = _clip(score, -100.0, 100.0)

    quality, q_notes = _compute_quality(row)
    reasons.extend(q_notes)

    agreement = 0.0
    tw = bull_weight + bear_weight
    if tw > 1e-9:
        agreement = abs(bull_weight - bear_weight) / tw

    return {
        "score":        round(float(score), 4),
        "reasons":      reasons,
        "bullish_hits": bullish_hits,
        "bearish_hits": bearish_hits,
        "quality":      round(float(quality), 4),
        "completeness": round(float(completeness), 4),
        "agreement":    round(float(agreement), 4),
        "components":   components,
        "atr_pct":      round(ctx.atr_pct, 4),
        "ctx":          ctx,
    }


def _score_row(
    row, strategy_weights: Optional[Dict[str, float]] = None
) -> Dict[str, Any]:
    return _evaluate_row(row, strategy_weights)


def _confidence_of(
    score: float, agreement: float, completeness: float, quality: float
) -> int:
    c   = CONFIG
    mag = _clip(abs(score) / max(c["conf_full_score"], 1e-9), 0.0, 1.0)
    raw = (
        c["conf_w_magnitude"]    * mag
        + c["conf_w_agreement"]    * _clip(agreement,    0.0, 1.0)
        + c["conf_w_completeness"] * _clip(completeness, 0.0, 1.0)
        + c["conf_w_quality"]      * _clip(quality,      0.0, 1.0)
    )
    return int(round(_clip(raw * 100.0, 0.0, 100.0)))


def _get_action(
    signal: str, score: float, risk: str, tradable_long: bool = True
) -> str:
    c    = CONFIG
    spot = bool(c.get("spot_mode", True))

    if signal == "Strong Buy":
        if not tradable_long: return "WATCH (Low Quality)"
        return "BUY NOW" if risk != "High" else "BUY (Reduced Size)"
    if signal == "Buy Signal":
        if not tradable_long: return "WATCH (Low Quality)"
        return "WATCH (High Risk)" if risk == "High" else "BUY"
    if signal in ("Strong Sell", "Sell Signal"):
        return "EXIT / AVOID" if spot else (
            "SELL NOW" if signal == "Strong Sell" else "SELL"
        )
    if signal == "Neutral":
        if score >= float(c["buy_threshold"]) - 5.0:  return "WATCH (Near Buy)"
        if score <= float(c["sell_threshold"]) + 5.0: return "WATCH (Near Sell)"
    return "WAIT"


def _normalize_result(res: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(_RESULT_SCHEMA)
    out.update(res)

    # v7.3: اطمینان از همگامی Signal و signal
    sig = str(out.get("signal") or out.get("Signal") or "Neutral")
    out["signal"] = sig
    out["Signal"] = sig                              # ← هر دو را ست کن

    out["score"]      = float(out["score"])
    out["confidence"] = max(0, min(100, int(round(float(out["confidence"])))))

    risk = str(out.get("risk") or out.get("risk_level") or "Medium")
    out["risk"]       = risk
    out["risk_level"] = risk                         # ← v7.3: هر دو را ست کن

    out["action"]        = str(out.get("action", "WAIT"))
    out["quality"]       = _clip(float(out.get("quality", 1.0)), 0.0, 1.0)
    out["long_score"]    = float(out.get("long_score", 0.0))
    out["tradable_long"] = bool(out.get("tradable_long", False))
    out["completeness"]  = _clip(float(out.get("completeness", 0.0)), 0.0, 1.0)
    out["position_size_pct"] = float(out.get("position_size_pct", 0.0))

    if not isinstance(out.get("components"), dict):
        out["components"] = {}

    reasons = out.get("reasons", "")
    if isinstance(reasons, (list, tuple)):
        seen: OrderedDict = OrderedDict()
        for r in reasons:
            s = str(r).strip()
            if s: seen[s] = None
        out["reasons"] = "; ".join(seen.keys())
    else:
        out["reasons"] = str(reasons).strip()

    out.pop("ctx", None)
    return out


def _score_to_result(
    score: float,
    row: Union[dict, pd.Series],
    reasons: Optional[List[str]] = None,
    bullish_hits: int = 0,
    bearish_hits:  int = 0,
    quality:       float = 1.0,
    completeness:  float = 1.0,
    agreement:     float = 0.0,
    components:    Optional[Dict[str, float]] = None,
    ctx:           Optional[_Ctx] = None,
) -> Dict[str, Any]:
    c       = CONFIG
    s       = float(score)
    reasons = list(reasons or [])
    spot    = bool(c.get("spot_mode", True))

    if s >= c["strong_buy_threshold"]:   signal = "Strong Buy"
    elif s >= c["buy_threshold"]:        signal = "Buy Signal"
    elif s <= c["strong_sell_threshold"]: signal = "Strong Sell"
    elif s <= c["sell_threshold"]:        signal = "Sell Signal"
    else:                                 signal = "Neutral"

    min_hits = int(c.get("min_reasons_for_strong", 3))
    if signal == "Strong Buy" and bullish_hits < min_hits:
        signal = "Buy Signal"
        reasons.append(f"Downgraded: only {bullish_hits} bullish confirmations")
    elif signal == "Strong Sell" and bearish_hits < min_hits:
        signal = "Sell Signal"
        reasons.append(f"Downgraded: only {bearish_hits} bearish confirmations")

    confidence = _confidence_of(s, agreement, completeness, quality)
    risk       = _calculate_risk(s, row, quality)

    if completeness < float(c["min_data_completeness"]):
        signal = "Neutral"
        reasons.append(f"Insufficient data ({completeness:.0%} of inputs present)")

    if signal != "Neutral" and confidence < int(c["min_confidence"]):
        signal = "Neutral"
        reasons.append(f"Low confidence ({confidence} < {c['min_confidence']})")

    tradable_long = quality >= float(c["min_quality_for_long"])
    if signal in ("Strong Buy", "Buy Signal") and not tradable_long:
        reasons.append(
            f"Not tradable long: quality {quality:.2f} < {c['min_quality_for_long']:.2f}"
        )

    if signal in ("Buy Signal", "Sell Signal") and risk == "High" and abs(s) < 30:
        signal = "Neutral"
        reasons.append("Blocked: high risk + weak score")
        tradable_long = False

    if spot and signal in ("Strong Sell", "Sell Signal"):
        tradable_long = False

    long_score       = s * quality
    position_size_pct = 0.0
    if signal in ("Strong Buy", "Buy Signal") and tradable_long:
        position_size_pct = _suggest_position_size(s, quality, row, ctx)

    return _normalize_result({
        "signal":   signal,
        "Signal":   signal,     # ← v7.3
        "score":    s,
        "confidence": confidence,
        "risk":     risk,
        "risk_level": risk,     # ← v7.3
        "reasons":  reasons,
        "action":   _get_action(signal, s, risk, tradable_long),
        "quality":  quality,
        "long_score": round(long_score, 4),
        "tradable_long": bool(tradable_long and signal in ("Strong Buy", "Buy Signal")),
        "completeness": completeness,
        "components":   components or {},
        "position_size_pct": round(position_size_pct, 2),
    })


def _run(
    row,
    weights: Optional[Dict[str, float]] = None,
    ctx: Optional[_Ctx] = None,
) -> Dict[str, Any]:
    ev = _evaluate_row(row, weights, ctx=ctx)
    return _score_to_result(
        ev["score"], row, ev["reasons"],
        ev["bullish_hits"], ev["bearish_hits"],
        quality=ev["quality"], completeness=ev["completeness"],
        agreement=ev["agreement"], components=ev["components"],
        ctx=ev.get("ctx"),
    )

# ══════════════════════════════════════════════════════════════════════════
# POSITION SIZER
# ══════════════════════════════════════════════════════════════════════════

def _suggest_position_size(
    score: float,
    quality: float,
    row: Union[dict, pd.Series],
    ctx: Optional[_Ctx] = None,
) -> float:
    c = CONFIG
    if ctx is None:
        ctx = _Ctx(row)
    atr_pct  = ctx.atr_pct
    stop_pct = atr_pct * c["position_atr_stop_mult"]
    if stop_pct <= 0:
        return 0.0
    vol_target_factor = min(1.0, c.get("volatility_target_pct", 3.0) / max(stop_pct, 0.1))
    base_size         = c["position_base_risk_pct"] / stop_pct * 100.0
    base_size        *= vol_target_factor
    quality_factor    = _clip(quality, 0.35, 1.0)
    score_factor      = _clip(abs(score) / 100.0, 0.3, 1.0)
    size              = base_size * quality_factor * score_factor
    return _clip(size, c["position_min_pct"], c["position_max_pct"])


class PositionSizer:
    def __init__(self, portfolio_value: float = 10_000.0):
        self.portfolio_value = portfolio_value

    def calculate(
        self,
        row: Union[dict, pd.Series],
        signal_result: Dict[str, Any],
        entry_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        c   = CONFIG
        ctx = _Ctx(row)
        if entry_price is None:
            entry_price = ctx.price or 0.0
        if entry_price <= 0:
            return {"error": "Invalid entry price"}

        atr_pct            = ctx.atr_pct
        stop_distance_pct  = atr_pct * c["position_atr_stop_mult"]
        stop_price         = entry_price * (1 - stop_distance_pct / 100)
        quality            = signal_result.get("quality", 1.0)
        score              = abs(signal_result.get("score", 0.0))
        size_pct           = _suggest_position_size(score, quality, row, ctx)
        position_value     = self.portfolio_value * size_pct / 100
        risk_value         = position_value * stop_distance_pct / 100
        r_mult             = 3.0 if signal_result.get("signal") == "Strong Buy" else 2.0
        target_price       = entry_price * (1 + stop_distance_pct / 100 * r_mult)

        return {
            "position_pct":      round(size_pct, 2),
            "position_value":    round(position_value, 2),
            "stop_price":        round(stop_price, 8),
            "target_price":      round(target_price, 8),
            "risk_value":        round(risk_value, 2),
            "r_multiple_target": r_mult,
            "atr_pct":           round(atr_pct, 2),
            "stop_distance_pct": round(stop_distance_pct, 2),
        }

# ══════════════════════════════════════════════════════════════════════════
# MARKET REGIME FILTER
# ══════════════════════════════════════════════════════════════════════════

@dataclass
class MarketRegime:
    label:       str   = "Unknown"
    avg_score:   float = 0.0
    bull_pct:    float = 0.0
    bear_pct:    float = 0.0
    sample_size: int   = 0
    confidence:  float = 0.0

    def is_tradable(self) -> bool:
        return self.label in ("Bull", "Neutral")

    def score_multiplier(self) -> float:
        if self.label == "Bull": return 1.0 + 0.15 * self.confidence
        if self.label == "Bear": return max(0.4, 1.0 - 0.4 * self.confidence)
        return 1.0


class MarketRegimeFilter:
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._c = config or CONFIG

    def detect(
        self, results: Union[pd.DataFrame, List[Dict[str, Any]]]
    ) -> MarketRegime:
        c          = self._c
        min_sample = int(c.get("regime_min_sample", 20))

        if isinstance(results, pd.DataFrame):
            if "score" not in results.columns:
                return MarketRegime(label="Unknown")
            scores  = results["score"].dropna().tolist()
            signals = results.get("signal", pd.Series()).tolist() if "signal" in results.columns else []
        else:
            scores  = [r.get("score", 0.0) for r in results if is_valid_number(r.get("score"))]
            signals = [r.get("signal", "") for r in results]

        if len(scores) < min_sample:
            return MarketRegime(label="Unknown", sample_size=len(scores))

        avg_score    = float(np.mean(scores))
        bull_signals = sum(1 for s in signals if s in ("Strong Buy", "Buy Signal"))
        bear_signals = sum(1 for s in signals if s in ("Strong Sell", "Sell Signal"))
        total        = len(signals) if signals else len(scores)
        bull_pct     = bull_signals / total if total > 0 else 0.0
        bear_pct     = bear_signals / total if total > 0 else 0.0

        signal_agreement = abs(bull_pct - bear_pct)
        score_confidence = _clip(abs(avg_score) / 30.0, 0.0, 1.0)
        confidence       = (signal_agreement + score_confidence) / 2.0

        bear_cut = float(c.get("regime_bear_score_cut", -15.0))
        bull_cut = float(c.get("regime_bull_score_cut",  15.0))

        if avg_score >= bull_cut and bull_pct > bear_pct:
            label = "Bull"
        elif avg_score <= bear_cut and bear_pct > bull_pct:
            label = "Bear"
        else:
            label = "Neutral"

        return MarketRegime(
            label=label, avg_score=round(avg_score, 2),
            bull_pct=round(bull_pct, 3), bear_pct=round(bear_pct, 3),
            sample_size=len(scores), confidence=round(confidence, 3),
        )

    def filter_longs(
        self,
        candidates: pd.DataFrame,
        regime:     Optional[MarketRegime] = None,
    ) -> pd.DataFrame:
        if candidates.empty or regime is None:
            return candidates
        if regime.label == "Bear" and regime.confidence > 0.6:
            filtered = candidates[
                (candidates.get("signal", "") == "Strong Buy") &
                (candidates.get("quality", 0) >= 0.7) &
                (candidates.get("score", 0) >= 55)
            ] if all(
                c in candidates.columns for c in ["signal", "quality", "score"]
            ) else candidates
            logger.info(
                "Bear market filter: %d → %d candidates",
                len(candidates), len(filtered),
            )
            return filtered
        return candidates

# ══════════════════════════════════════════════════════════════════════════
# SIGNAL EXPLAINER
# ══════════════════════════════════════════════════════════════════════════

class SignalExplainer:
    _SIGNAL_TEMPLATES = {
        "Strong Buy": (
            "🟢 **سیگنال خرید قوی** — score={score:.0f}, confidence={confidence}%\n"
            "{reasons_summary}\n"
            "پیشنهاد پوزیشن: {position_size_pct:.1f}% از پورتفولیو | ریسک: {risk}"
        ),
        "Buy Signal": (
            "🔵 **سیگنال خرید** — score={score:.0f}, confidence={confidence}%\n"
            "{reasons_summary}\n"
            "پیشنهاد پوزیشن: {position_size_pct:.1f}% از پورتفولیو | ریسک: {risk}"
        ),
        "Sell Signal": (
            "🔴 **سیگنال فروش** — score={score:.0f}\n"
            "{reasons_summary}\n"
            "توصیه: خروج یا اجتناب از ورود جدید"
        ),
        "Strong Sell": (
            "🚨 **سیگنال فروش قوی** — score={score:.0f}\n"
            "{reasons_summary}\n"
            "توصیه: خروج فوری"
        ),
        "Neutral": (
            "⚪ **خنثی** — score={score:.0f}\n"
            "شواهد کافی برای ورود وجود ندارد. {action}"
        ),
    }

    def explain(
        self,
        result: Dict[str, Any],
        symbol:  str  = "",
        verbose: bool = False,
    ) -> str:
        signal   = result.get("signal", "Neutral")
        template = self._SIGNAL_TEMPLATES.get(signal, self._SIGNAL_TEMPLATES["Neutral"])

        reasons = result.get("reasons", "")
        if isinstance(reasons, list):
            reasons = "; ".join(str(r) for r in reasons)

        reason_parts   = [r.strip() for r in reasons.split(";") if r.strip()]
        reasons_summary = " | ".join(reason_parts[:3])
        if len(reason_parts) > 3:
            reasons_summary += f" (+{len(reason_parts)-3} more)"

        text = template.format(
            score              = result.get("score", 0.0),
            confidence         = result.get("confidence", 0),
            risk               = result.get("risk", "Medium"),
            action             = result.get("action", "WAIT"),
            reasons_summary    = reasons_summary or "بدون دلیل مشخص",
            position_size_pct  = result.get("position_size_pct", 0.0),
        )
        if symbol:
            text = f"**{symbol}**\n" + text

        if verbose:
            comps = result.get("components", {})
            if comps:
                comp_lines = [
                    f"  • {k}: {v:+.3f}"
                    for k, v in sorted(comps.items(), key=lambda x: abs(x[1]), reverse=True)
                ]
                text += "\n\nجزئیات کامپوننت‌ها:\n" + "\n".join(comp_lines)
            text += (
                f"\n\nکیفیت: {result.get('quality', 0):.2f} | "
                f"کامل‌بودن: {result.get('completeness', 0):.1%} | "
                f"Long Score: {result.get('long_score', 0):.1f}"
            )
        return text

    def compare(self, results: List[Tuple[str, Dict[str, Any]]]) -> str:
        if not results:
            return "No results to compare"
        header    = f"{'Symbol':<12} {'Signal':<14} {'Score':>6} {'Conf':>5} {'Risk':<8} {'Quality':>7}"
        separator = "-" * len(header)
        rows      = [header, separator]
        for symbol, r in sorted(results, key=lambda x: x[1].get("score", 0), reverse=True):
            rows.append(
                f"{symbol:<12} {r.get('signal','?'):<14} "
                f"{r.get('score',0):>6.1f} {r.get('confidence',0):>5}% "
                f"{r.get('risk','?'):<8} {r.get('quality',0):>7.2f}"
            )
        return "\n".join(rows)

# ══════════════════════════════════════════════════════════════════════════
# BACKTEST METRICS
# ══════════════════════════════════════════════════════════════════════════

@dataclass
class SignalMetrics:
    total_signals:    int   = 0
    buy_signals:      int   = 0
    sell_signals:     int   = 0
    neutral_signals:  int   = 0
    tradable_longs:   int   = 0
    avg_score:        float = 0.0
    avg_confidence:   float = 0.0
    avg_quality:      float = 0.0
    score_std:        float = 0.0
    strong_buy_count: int   = 0
    buy_count:        int   = 0
    strong_sell_count: int  = 0
    sell_count:       int   = 0
    high_quality_pct: float = 0.0

    def __str__(self) -> str:
        return (
            f"Signals: {self.total_signals} total | Tradable Longs: {self.tradable_longs}\n"
            f"StrongBuy={self.strong_buy_count} Buy={self.buy_count} "
            f"Neutral={self.neutral_signals} Sell={self.sell_count} StrongSell={self.strong_sell_count}\n"
            f"Avg Score={self.avg_score:.1f}±{self.score_std:.1f} | "
            f"Conf={self.avg_confidence:.0f}% | Quality={self.avg_quality:.2f}\n"
            f"High-quality: {self.high_quality_pct:.1%}"
        )


class BacktestMetrics:
    @staticmethod
    def compute(
        results: Union[pd.DataFrame, List[Dict[str, Any]]]
    ) -> SignalMetrics:
        if isinstance(results, list):
            if not results: return SignalMetrics()
            df = pd.DataFrame(results)
        else:
            df = results.copy()
        if df.empty: return SignalMetrics()

        m = SignalMetrics()
        m.total_signals = len(df)

        if "signal" in df.columns:
            vc = df["signal"].value_counts()
            m.strong_buy_count  = int(vc.get("Strong Buy",  0))
            m.buy_count         = int(vc.get("Buy Signal",  0))
            m.strong_sell_count = int(vc.get("Strong Sell", 0))
            m.sell_count        = int(vc.get("Sell Signal", 0))
            m.neutral_signals   = int(vc.get("Neutral",     0))
            m.buy_signals  = m.strong_buy_count + m.buy_count
            m.sell_signals = m.strong_sell_count + m.sell_count

        if "tradable_long" in df.columns:
            m.tradable_longs = int(df["tradable_long"].sum())

        if "score" in df.columns:
            scores       = df["score"].dropna()
            m.avg_score  = float(scores.mean()) if len(scores) > 0 else 0.0
            m.score_std  = float(scores.std())  if len(scores) > 0 else 0.0

        if "confidence" in df.columns:
            m.avg_confidence = float(df["confidence"].mean())

        if "quality" in df.columns:
            q             = df["quality"].dropna()
            m.avg_quality = float(q.mean())       if len(q) > 0 else 0.0
            m.high_quality_pct = float((q >= 0.7).mean()) if len(q) > 0 else 0.0

        return m

    @staticmethod
    def score_distribution(
        results: Union[pd.DataFrame, List[Dict[str, Any]]],
        bins: int = 10,
    ) -> Dict[str, int]:
        if isinstance(results, list):
            scores = [r.get("score", 0.0) for r in results]
        else:
            scores = results["score"].tolist() if "score" in results.columns else []
        if not scores: return {}
        arr    = np.array(scores)
        counts, edges = np.histogram(arr, bins=bins, range=(-100, 100))
        return {
            f"[{edges[i]:.0f},{edges[i+1]:.0f})": int(counts[i])
            for i in range(len(counts))
        }

# ══════════════════════════════════════════════════════════════════════════
# STRATEGIES
# ══════════════════════════════════════════════════════════════════════════

def basic_signal_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    return _run(row, ctx=ctx)

def advanced_signal_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    return _run(row, {
        "trend": 1.25, "momentum": 1.15, "macd": 1.15,
        "rsi":   1.0,  "bb":       1.0,  "volume": 1.1,
        "exhaustion": 1.2, "structure": 1.0, "divergence": 1.1,
    }, ctx=ctx)

def momentum_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    return _run(row, {
        "trend": 1.5, "momentum": 1.9, "macd": 1.2,
        "rsi":   0.4, "bb":       0.4, "volume": 1.5,
        "exhaustion": 0.9, "structure": 0.6, "divergence": 0.5,
    }, ctx=ctx)

def mean_reversion_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    return _run(row, {
        "trend":    0.45, "momentum": 0.30, "macd":    0.5,
        "rsi":      2.0,  "bb":       2.0,  "volume":  0.5,
        "exhaustion": 1.6, "structure": 1.3, "divergence": 1.8,
    }, ctx=ctx)

def volume_profile_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    return _run(row, {
        "trend": 1.0, "momentum": 1.0, "macd": 0.9,
        "rsi":   0.8, "bb":       0.9, "volume": 2.4,
        "exhaustion": 1.0, "structure": 0.8, "divergence": 0.7,
    }, ctx=ctx)

def trend_pullback_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    if ctx is None:
        ctx = _Ctx(row)
    ev = _evaluate_row(row, {
        "trend": 2.2, "momentum": 0.5,  "macd":      1.0,
        "rsi":   1.6, "bb":       1.6,  "volume":    0.9,
        "exhaustion": 1.8, "structure": 1.4, "divergence": 1.5,
    }, ctx=ctx)

    score   = ev["score"]
    reasons = list(ev["reasons"])
    comp    = ev["components"]

    trend_v = comp.get("trend", 0.0)
    pull    = comp.get("rsi",   0.0) + comp.get("bb", 0.0)

    if ctx.uptrend and trend_v > 0.2 and pull > 0.15:
        score = _clip(score * 1.20, -100.0, 100.0)
        reasons.append("Pullback inside established uptrend")
    elif trend_v < -0.1:
        score = _clip(score * 0.60, -100.0, 100.0)
        reasons.append("Trend not supportive — setup discounted")

    return _score_to_result(
        score, row, reasons, ev["bullish_hits"], ev["bearish_hits"],
        quality=ev["quality"], completeness=ev["completeness"],
        agreement=ev["agreement"], components=ev["components"], ctx=ctx,
    )

def breakout_strategy(
    row: Union[dict, pd.Series], ctx: Optional[_Ctx] = None
) -> Dict[str, Any]:
    if ctx is None:
        ctx = _Ctx(row)
    c  = CONFIG
    ev = _evaluate_row(row, {
        "trend":    1.2, "momentum": 1.6, "macd":      1.3,
        "rsi":      0.6, "bb":       2.0, "volume":    2.2,
        "exhaustion": 0.7, "structure": 0.9, "divergence": 0.5,
    }, ctx=ctx)

    score   = ev["score"]
    reasons = list(ev["reasons"])
    comp    = ev["components"]
    bb_v    = comp.get("bb",     0.0)
    vol_v   = comp.get("volume", 0.0)
    width   = _f(row, "BB Width %", "BB Width", "bb_width_pct")
    rel_vol = _f(row, "Relative_Volume", "relative_volume")

    is_squeeze       = width   is not None and width   < c["bb_squeeze_width"]
    is_vol_confirmed = rel_vol is not None and rel_vol >= c["breakout_vol_min"]

    if is_squeeze and bb_v < -0.5 and is_vol_confirmed and vol_v > 0:
        score = _clip(score * 1.35, -100.0, 100.0)
        reasons.append(
            f"Confirmed breakout from squeeze (Vol {rel_vol:.1f}x, BB Width {width:.1f}%)"
        )
    elif bb_v < -0.5 and not is_vol_confirmed:
        score = _clip(score * 0.70, -100.0, 100.0)
        reasons.append("Unconfirmed breakout (low volume)")

    return _score_to_result(
        score, row, reasons, ev["bullish_hits"], ev["bearish_hits"],
        quality=ev["quality"], completeness=ev["completeness"],
        agreement=ev["agreement"], components=ev["components"], ctx=ctx,
    )

def composite_strategy(row: Union[dict, pd.Series]) -> Dict[str, Any]:
    shared_ctx = _Ctx(row)

    subs = (
        ("advanced",       advanced_signal_strategy),
        ("momentum",       momentum_strategy),
        ("mean_reversion", mean_reversion_strategy),
        ("volume_profile", volume_profile_strategy),
        ("trend_pullback", trend_pullback_strategy),
        ("breakout",       breakout_strategy),
    )

    results: Dict[str, Dict[str, Any]] = {}
    for name, fn in subs:
        try:
            results[name] = fn(row, shared_ctx)
        except Exception as exc:
            logger.warning("composite: %s failed: %s", name, exc)

    if not results:
        return _normalize_result({
            "signal": "Neutral", "score": 0.0,
            "reasons": ["composite: all strategies failed"],
        })

    scores    = [r["score"] for r in results.values()]
    avg_score = float(np.mean(scores))
    dispersion = float(np.std(scores))

    if dispersion > 25.0:
        avg_score *= 0.75

    votes = Counter(r["signal"] for r in results.values())
    top_signal, top_count = votes.most_common(1)[0]

    seen: OrderedDict = OrderedDict()
    for r in results.values():
        for part in str(r.get("reasons", "")).split(";"):
            part = part.strip()
            if part:
                seen[part] = None

    reasons: List[str] = list(seen.keys())
    reasons.append(
        f"Ensemble: {top_signal} x{top_count}/{len(results)} "
        f"(dispersion {dispersion:.0f})"
    )

    # v7.3 FIX: best_result در جهت avg_score انتخاب می‌شود
    if avg_score >= 0:
        best_result = max(
            results.values(),
            key=lambda r: r.get("score", 0.0),
        )
    else:
        best_result = min(
            results.values(),
            key=lambda r: r.get("score", 0.0),
        )

    result = _score_to_result(
        avg_score, row, reasons,
        best_result.get("bullish_hits", 0) if avg_score > 0 else best_result.get("bearish_hits", 0),
        best_result.get("bearish_hits", 0) if avg_score < 0 else best_result.get("bullish_hits", 0),
        quality      = best_result.get("quality",      1.0),
        completeness = best_result.get("completeness", 1.0),
        agreement    = float(np.mean([r.get("agreement", 0.0) for r in results.values()])),
        components   = best_result.get("components",   {}),
        ctx          = shared_ctx,
    )

    if (
        top_count >= 4
        and top_signal in ("Strong Buy", "Buy Signal")
        and result["signal"] == "Buy Signal"
        and result["tradable_long"]
    ):
        if top_signal == "Strong Buy":
            result["signal"] = "Strong Buy"
            result["Signal"] = "Strong Buy"
            result["action"] = _get_action("Strong Buy", result["score"], result["risk"], True)

    return result

# ══════════════════════════════════════════════════════════════════════════
# REGISTRY
# ══════════════════════════════════════════════════════════════════════════

class StrategyRegistry:
    _ALIASES: Dict[str, str] = {
        "basic":          "basic_signal_strategy",
        "advanced":       "advanced_signal_strategy",
        "momentum":       "momentum_strategy",
        "mean_reversion": "mean_reversion_strategy",
        "volume_profile": "volume_profile_strategy",
        "trend_pullback": "trend_pullback_strategy",
        "breakout":       "breakout_strategy",
        "composite":      "composite_strategy",
    }

    def __init__(self):
        self._registry: Dict[str, Callable] = {}

    def register(
        self, name: str, func: Callable, alias: Optional[str] = None
    ) -> None:
        if not callable(func):
            raise ValueError(f"Strategy '{name}' must be callable.")
        self._registry[name] = func
        if alias:
            self._ALIASES[alias.lower()] = name

    def get(self, name: str) -> Optional[Callable]:
        canonical = self._ALIASES.get(str(name).lower(), name)
        return self._registry.get(canonical)

    def list_all(self) -> List[str]:
        return list(self._registry.keys())

    def __contains__(self, name: str) -> bool:
        canonical = self._ALIASES.get(str(name).lower(), name)
        return canonical in self._registry


strategy_registry = StrategyRegistry()
strategy_registry.register("basic_signal_strategy",    basic_signal_strategy,    "basic")
strategy_registry.register("advanced_signal_strategy", advanced_signal_strategy, "advanced")
strategy_registry.register("momentum_strategy",        momentum_strategy,        "momentum")
strategy_registry.register("mean_reversion_strategy",  mean_reversion_strategy,  "mean_reversion")
strategy_registry.register("volume_profile_strategy",  volume_profile_strategy,  "volume_profile")
strategy_registry.register("trend_pullback_strategy",  trend_pullback_strategy,  "trend_pullback")
strategy_registry.register("breakout_strategy",        breakout_strategy,        "breakout")
strategy_registry.register("composite_strategy",       composite_strategy,       "composite")

# Optional, rule-based indicator strategies share the same signal contract.
from analysis.indicator_strategies import INDICATOR_STRATEGIES

for _indicator_name, _indicator_fn in INDICATOR_STRATEGIES.items():
    strategy_registry.register(_indicator_name, _indicator_fn)

STRATEGY_REGISTRY: Dict[str, Callable] = {
    name: strategy_registry.get(name) for name in strategy_registry.list_all()
}

def get_strategy(name: str) -> Optional[Callable]:
    return strategy_registry.get(name)

# ══════════════════════════════════════════════════════════════════════════
# DATAFRAME ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════

ErrorPolicy = str

# v7.3: حالا هر دو نام (CamelCase و lowercase) نوشته می‌شوند
_ENRICH_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("Signal",     "signal"),
    ("signal",     "signal"),      # ← v7.3
    ("Score",      "score"),
    ("Confidence", "confidence"),
    ("Risk",       "risk"),
    ("risk_level", "risk"),        # ← v7.3: برای trader.py
    ("Action",     "action"),
    ("Reasons",    "reasons"),
    ("Quality",    "quality"),
    ("Long_Score", "long_score"),
    ("Tradable_Long", "tradable_long"),
    ("Position_Size", "position_size_pct"),
)


def _process_batch(
    records:      List[dict],
    strat_func:   Callable,
    error_policy: ErrorPolicy,
    strategy:     str,
    start_idx:    int,
) -> List[Tuple[int, Dict[str, Any]]]:
    results = []
    for local_idx, row in enumerate(records):
        global_idx = start_idx + local_idx
        try:
            result = _normalize_result(strat_func(row))
            results.append((global_idx, result))
        except Exception as exc:
            if error_policy == "raise":
                raise
            if error_policy == "skip":
                continue
            logger.error(
                "Row %d | strategy='%s' | error: %s", global_idx, strategy, exc
            )
            results.append((global_idx, _normalize_result({
                "signal": "Neutral", "score": 0.0, "confidence": 0,
                "reasons": f"Processing Error: {exc}",
            })))
    return results


def apply_strategy_to_df(
    df:           pd.DataFrame,
    strategy:     str         = "advanced",
    error_policy: ErrorPolicy = "neutral",
    enrich:       bool        = True,
    return_frame: bool        = False,
    batch_size:   Optional[int] = None,
    parallel:     bool        = False,
) -> Union[pd.Series, pd.DataFrame]:
    if not isinstance(df, pd.DataFrame) or df.empty:
        logger.warning("apply_strategy_to_df: empty or invalid DataFrame.")
        return pd.DataFrame() if return_frame else pd.Series(dtype=str)

    if error_policy not in ("neutral", "skip", "raise"):
        error_policy = "neutral"

    strat_func = strategy_registry.get(strategy)
    if strat_func is None:
        logger.warning(
            "Strategy '%s' not found. Falling back to 'advanced'.", strategy
        )
        strat_func = advanced_signal_strategy

    c               = CONFIG
    effective_batch = batch_size or int(c.get("batch_size", 100))
    records         = df.to_dict("records")

    if parallel and len(records) > effective_batch:
        results_map: Dict[int, Dict[str, Any]] = {}
        batches = [
            records[i: i + effective_batch]
            for i in range(0, len(records), effective_batch)
        ]
        with ThreadPoolExecutor(max_workers=int(c.get("max_workers", 4))) as executor:
            futures = {
                executor.submit(
                    _process_batch, batch, strat_func, error_policy, strategy,
                    i * effective_batch
                ): i
                for i, batch in enumerate(batches)
            }
            for future in as_completed(futures):
                try:
                    for idx, res in future.result():
                        results_map[idx] = res
                except Exception as exc:
                    if error_policy == "raise":
                        raise
                    logger.error("Batch failed: %s", exc)
        ordered_results = [results_map[i] for i in sorted(results_map.keys())]
        skip_positions: List[int] = []
        results = ordered_results
    else:
        results:         List[Dict[str, Any]] = []
        skip_positions:  List[int]            = []
        for idx, row in enumerate(records):
            try:
                results.append(_normalize_result(strat_func(row)))
            except Exception as exc:
                if error_policy == "raise":
                    raise
                if error_policy == "skip":
                    skip_positions.append(idx)
                    continue
                logger.error(
                    "Row %d | strategy='%s' | error: %s", idx, strategy, exc
                )
                results.append(_normalize_result({
                    "signal": "Neutral", "score": 0.0, "confidence": 0,
                    "reasons": f"Processing Error: {exc}",
                }))

    if not results:
        return pd.DataFrame() if return_frame else pd.Series(dtype=str)

    valid_index = (
        df.iloc[[p for p in range(len(df)) if p not in set(skip_positions)]].index
        if skip_positions else df.index
    )
    res_df = pd.DataFrame(results, index=valid_index)

    if enrich:
        seen_cols: set = set()
        for col, key in _ENRICH_COLUMNS:
            if col in seen_cols:
                continue
            seen_cols.add(col)
            if key in res_df.columns:
                df.loc[valid_index, col] = res_df[key].values

    dist     = Counter(res_df["signal"])
    tradable = int(res_df["tradable_long"].sum()) if "tradable_long" in res_df else 0
    logger.info(
        "Signal distribution [%s]: %s || tradable_long=%d",
        strategy,
        " | ".join(f"{k}={v}" for k, v in dist.most_common()),
        tradable,
    )

    return res_df if return_frame else res_df["signal"].copy()


def rank_long_candidates(
    df:            pd.DataFrame,
    strategy:      str  = "advanced",
    top_n:         int  = 20,
    regime_filter: bool = False,
) -> pd.DataFrame:
    if not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame()

    df_copy = df.copy()
    res     = apply_strategy_to_df(
        df_copy, strategy=strategy, enrich=True, return_frame=True
    )
    if not isinstance(res, pd.DataFrame) or res.empty:
        return pd.DataFrame()

    longs = res[res["tradable_long"]].copy()
    if longs.empty:
        logger.info("rank_long_candidates: no tradable long candidates.")
        return longs

    if regime_filter:
        detector = MarketRegimeFilter()
        regime   = detector.detect(res)
        logger.info(
            "Market regime: %s (confidence=%.2f)", regime.label, regime.confidence
        )
        longs = detector.filter_longs(longs, regime)
        if longs.empty:
            logger.info("rank_long_candidates: all filtered by bear market regime.")
            return longs

    longs = longs.sort_values("long_score", ascending=False)
    return longs.head(max(1, int(top_n)))

# ══════════════════════════════════════════════════════════════════════════
# MULTI-TIMEFRAME CONTEXT
# ══════════════════════════════════════════════════════════════════════════

def combine_timeframe_signals(
    signals: Dict[str, Dict[str, Any]],
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    if not signals:
        return _normalize_result({"signal": "Neutral", "score": 0.0})

    default_weights = {"1d": 2.0, "4h": 1.5, "1h": 1.0, "15m": 0.5}
    w = weights or default_weights

    total_weight   = 0.0
    weighted_score = 0.0
    all_reasons:   List[str] = []
    signal_votes:  Counter   = Counter()
    reference_row: Dict[str, Any] = {}

    for tf, result in signals.items():
        tf_weight = float(w.get(tf, 1.0))
        score     = float(result.get("score", 0.0))
        signal    = result.get("signal", "Neutral")

        weighted_score += score * tf_weight
        total_weight   += tf_weight
        signal_votes[signal] += 1

        tf_reasons = result.get("reasons", "")
        if isinstance(tf_reasons, str) and tf_reasons:
            all_reasons.append(f"[{tf}] {tf_reasons[:80]}")

        if not reference_row and "row_data" in result:
            reference_row = result["row_data"]

    if total_weight <= 0:
        return _normalize_result({"signal": "Neutral", "score": 0.0})

    combined_score         = weighted_score / total_weight
    most_common_signal, count = signal_votes.most_common(1)[0]
    total_tfs              = len(signals)
    agreement_pct          = count / total_tfs

    if agreement_pct < 0.5:
        combined_score *= 0.6
        all_reasons.append(
            f"MTF conflict: only {count}/{total_tfs} TFs agree on {most_common_signal}"
        )
    elif agreement_pct >= 0.8:
        all_reasons.append(
            f"MTF confluence: {count}/{total_tfs} TFs confirm {most_common_signal}"
        )

    best_quality     = max((r.get("quality", 0.0) for r in signals.values()), default=0.5)
    avg_completeness = np.mean([r.get("completeness", 0.0) for r in signals.values()])

    return _score_to_result(
        combined_score, reference_row, all_reasons,
        bullish_hits = int(sum(
            1 for r in signals.values()
            if r.get("signal") in ("Strong Buy", "Buy Signal")
        )),
        bearish_hits = int(sum(
            1 for r in signals.values()
            if r.get("signal") in ("Strong Sell", "Sell Signal")
        )),
        quality      = best_quality,
        completeness = float(avg_completeness),
        agreement    = agreement_pct,
    )

# ══════════════════════════════════════════════════════════════════════════
# PUBLIC GENERATE_SIGNALS
# ══════════════════════════════════════════════════════════════════════════

def generate_signals(
    data:            pd.DataFrame,
    strategy:        str  = "composite",
    top_n:           int  = 30,
    include_neutral: bool = False,
) -> List[Dict[str, Any]]:
    if data.empty:
        return []

    for col in ("Symbol", "Price"):
        if col not in data.columns:
            raise ValueError(f"DataFrame must contain '{col}' column")

    results_df = apply_strategy_to_df(
        data, strategy=strategy, enrich=True, return_frame=True, parallel=False,
    )
    if results_df.empty:
        return []

    if "long_score" in results_df.columns:
        results_df = results_df.sort_values("long_score", ascending=False)
    if top_n and top_n > 0:
        results_df = results_df.head(top_n)
    if not include_neutral:
        results_df = results_df[results_df["signal"] != "Neutral"]

    output: List[Dict[str, Any]] = []
    for idx, row in results_df.iterrows():
        original_row = data.loc[idx] if idx in data.index else {}

        def _get(key: str, default: Any = None) -> Any:
            v = original_row.get(key) if hasattr(original_row, "get") else None
            if v is None:
                v = row.get(key) if hasattr(row, "get") else None
            return v if v is not None else default

        # v7.3 FIX: None برای اندیکاتورهای گمشده (نه 0.0)
        # تا learner بتواند تفاوت "صفر واقعی" و "داده ندارم" را بفهمد
        def _get_num(key: str) -> Optional[float]:
            v = _get(key)
            if v is None: return None
            try:
                fv = float(v)
                return fv if np.isfinite(fv) else None
            except (TypeError, ValueError):
                return None

        record: Dict[str, Any] = {
            # شناسه‌ها
            "Symbol":  _get("Symbol", ""),
            "Price":   float(_get("Price") or _get("close") or 0.0),
            # سیگنال
            "Signal":       row.get("signal",   "Neutral"),
            "signal":       row.get("signal",   "Neutral"),   # ← هر دو
            "Score":        float(row.get("score",       0.0)),
            "Confidence":   int(  row.get("confidence",  0)),
            "Quality":      float(row.get("quality",     0.0)),
            "Long_Score":   float(row.get("long_score",  0.0)),
            "Tradable_Long": bool(row.get("tradable_long", False)),
            "Risk":         row.get("risk",  "Medium"),
            "risk_level":   row.get("risk",  "Medium"),        # ← v7.3
            "Reasons":      row.get("reasons", ""),
            "Position_Size": float(row.get("position_size_pct", 0.0)),
            # اندیکاتورها — None اگر وجود ندارند (نه 0.0)
            "RSI":          _get_num("RSI"),
            "ADX":          _get_num("ADX"),
            "ATR %":        _get_num("ATR %"),
            "MACD":         _get_num("MACD"),
            "MACD_Histogram": _get_num("MACD_Histogram"),
            "EMA50":        _get_num("EMA50"),
            "EMA200":       _get_num("EMA200"),
            "BB Upper":     _get_num("BB Upper"),
            "BB Lower":     _get_num("BB Lower"),
            "BB Width %":   _get_num("BB Width %"),
            "Volume":       _get_num("Volume"),
            "Volume Change 24h (%)": _get_num("Volume Change 24h (%)"),
            "Market Cap":   _get_num("Market Cap"),
            "24h Change (%)": _get_num("24h Change (%)"),
            "1h Change (%)":  _get_num("1h Change (%)"),
            "Spread %":     _get_num("Spread %"),
            "Turnover":     _get_num("Turnover"),
        }
        # حذف None برای جلوگیری از مشکل در JSON serialization
        record = {k: v for k, v in record.items() if v is not None or isinstance(v, bool)}
        output.append(record)

    logger.info("generate_signals: produced %d signals", len(output))
    return output


__all__ = [
    "CONFIG",
    "validate_config",
    "update_config",
    "is_valid_number",
    "basic_signal_strategy",
    "advanced_signal_strategy",
    "momentum_strategy",
    "mean_reversion_strategy",
    "volume_profile_strategy",
    "trend_pullback_strategy",
    "breakout_strategy",
    "composite_strategy",
    "StrategyRegistry",
    "strategy_registry",
    "STRATEGY_REGISTRY",
    "get_strategy",
    "apply_strategy_to_df",
    "rank_long_candidates",
    "PositionSizer",
    "MarketRegime",
    "MarketRegimeFilter",
    "SignalExplainer",
    "BacktestMetrics",
    "SignalMetrics",
    "combine_timeframe_signals",
    "generate_signals",
]