"""Opportunity-first ML dataset and shadow model.

Only paper trades, observed signals (including unexecuted/missed signals), vetted
backtest samples, and explicitly verified closed exchange trades are eligible for
training. Real fills enter through a strict import API; live order execution is not
connected to this module. Predictions are informational/shadow-only.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

try:
    from core.config import APPDATA_DIR
    DEFAULT_DIR = Path(APPDATA_DIR) / "learning"
except Exception:
    DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "learning"

logger = logging.getLogger(__name__)

FEATURES = (
    "rsi", "macd", "macd_histogram", "adx", "bb_width_pct", "atr_pct",
    "change_1h_pct", "change_24h_pct", "change_7d_pct", "volume_24h",
    "market_cap", "turnover_pct", "score", "quality", "long_score",
    "btc_change_24h", "is_short",
)
ALIASES = {
    "rsi": ("RSI", "rsi"),
    "macd": ("MACD", "macd"),
    "macd_histogram": ("MACD_Histogram", "MACD Histogram", "macd_histogram"),
    "adx": ("ADX", "adx"),
    "bb_width_pct": ("BB Width %", "BB Width", "bb_width_pct"),
    "atr_pct": ("ATR %", "ATR_pct", "atr_pct"),
    "change_1h_pct": ("1h Change (%)", "1h %", "change_1h_pct"),
    "change_24h_pct": ("24h Change (%)", "24h %", "change_24h_pct"),
    "change_7d_pct": ("7d Change (%)", "7d %", "change_7d_pct"),
    "volume_24h": ("Volume", "Tx Volume (24h)", "volume_24h"),
    "market_cap": ("Market Cap", "market_cap"),
    "turnover_pct": ("Turnover Ratio (%)", "Turnover %", "turnover_pct"),
    "score": ("Score", "score"),
    "quality": ("Quality", "quality"),
    "long_score": ("Long_Score", "Long Score", "long_score"),
    "btc_change_24h": ("BTC Change 24h", "btc_change_24h"),
}


def _float(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _parse_time(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if value:
        raw = str(value).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(raw).replace(tzinfo=None)
        except ValueError:
            pass
    return datetime.now()


def _features(row: dict[str, Any], side: str) -> dict[str, float | None]:
    result: dict[str, float | None] = {}
    for feature, aliases in ALIASES.items():
        result[feature] = next(
            (_float(row.get(key)) for key in aliases if _float(row.get(key)) is not None),
            None,
        )
    result["is_short"] = 1.0 if side == "short" else 0.0
    return result


class OpportunityLearning:
    """Persistent opportunity journal plus a lightweight logistic-regression model."""

    STOP_LOSS_PCT = 3.0
    TAKE_PROFIT_PCT = 7.0
    HORIZON_MINUTES = 24 * 60
    ROUND_TRIP_COST_PCT = 0.30  # 0.20% fees + 0.10% slippage, conservative estimate
    MODEL_VERSION = "opportunity-logreg-v2"

    def __init__(self, db_path: str | Path | None = None, model_path: str | Path | None = None):
        root = Path(db_path).parent if db_path else DEFAULT_DIR
        root.mkdir(parents=True, exist_ok=True)
        self.db_path = str(db_path or (root / "opportunities.sqlite3"))
        self.model_path = Path(model_path or (root / "opportunity_model.json"))
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS opportunities (
                    opportunity_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('long','short')),
                    signal TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss_pct REAL NOT NULL,
                    take_profit_pct REAL NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_price REAL NOT NULL,
                    mfe_pct REAL NOT NULL DEFAULT 0,
                    mae_pct REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'tracking'
                        CHECK(status IN ('tracking','closed')),
                    outcome TEXT CHECK(outcome IN ('win','loss','breakeven',NULL)),
                    net_return_pct REAL,
                    exit_reason TEXT,
                    source TEXT NOT NULL DEFAULT 'signal'
                        CHECK(source IN ('signal','paper','backtest')),
                    execution_status TEXT NOT NULL DEFAULT 'unexecuted'
                        CHECK(execution_status IN ('unexecuted','paper')),
                    execution_reason TEXT NOT NULL DEFAULT 'awaiting_paper_decision',
                    paper_trade_id TEXT UNIQUE,
                    shadow_probability REAL,
                    features_json TEXT NOT NULL,
                    label_at TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS real_trade_labels (
                    exchange TEXT NOT NULL,
                    exchange_trade_id TEXT NOT NULL,
                    opportunity_id TEXT UNIQUE,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('long','short')),
                    entry_time TEXT NOT NULL,
                    exit_time TEXT NOT NULL,
                    entry_price REAL NOT NULL CHECK(entry_price > 0),
                    exit_price REAL NOT NULL CHECK(exit_price > 0),
                    net_return_pct REAL NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('win','loss','breakeven')),
                    features_json TEXT NOT NULL,
                    verified INTEGER NOT NULL CHECK(verified = 1),
                    imported_at TEXT NOT NULL,
                    PRIMARY KEY(exchange, exchange_trade_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_real_labels_exit ON real_trade_labels(exit_time)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opp_status_symbol ON opportunities(status, symbol)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opp_observed ON opportunities(observed_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opp_source_outcome ON opportunities(source, outcome)")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(opportunities)").fetchall()}
            if "execution_reason" not in columns:
                conn.execute(
                    "ALTER TABLE opportunities ADD COLUMN execution_reason TEXT NOT NULL DEFAULT 'awaiting_paper_decision'"
                )
            conn.commit()

    @staticmethod
    def _directional_move(side: str, entry: float, price: float) -> float:
        raw = (price - entry) / entry * 100.0
        return raw if side == "long" else -raw

    def _model_payload(self):
        try:
            return json.loads(self.model_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    def predict_probability(self, row: dict[str, Any], side: str) -> float | None:
        model = self._model_payload()
        if not model or model.get("version") != self.MODEL_VERSION:
            return None
        raw = _features(row, side)
        means = np.asarray(model["means"], dtype=float)
        scales = np.asarray(model["scales"], dtype=float)
        weights = np.asarray(model["weights"], dtype=float)
        values = np.asarray([raw.get(k) if raw.get(k) is not None else means[i]
                             for i, k in enumerate(FEATURES)], dtype=float)
        z = np.clip((values - means) / scales, -8, 8)
        logit = float(np.clip(np.dot(z, weights) + model["bias"], -30, 30))
        return round(1.0 / (1.0 + math.exp(-logit)), 4)

    def observe_market(self, rows: list[dict[str, Any]], observed_at: datetime | None = None) -> dict[str, int]:
        now = observed_at or datetime.now()
        stamp = now.isoformat(timespec="seconds")
        counts = {"new_signals": 0, "updated": 0, "closed": 0}
        valid_rows = [r for r in rows if isinstance(r, dict)]
        with self._connect() as conn:
            for row in valid_rows:
                symbol = str(row.get("Symbol") or row.get("symbol") or "").upper().strip()
                price = _float(row.get("Price") or row.get("price"))
                if not symbol or not price or price <= 0:
                    continue
                signal = str(row.get("Signal") or row.get("signal") or "").strip()
                side = "long" if signal in ("Buy Signal", "Strong Buy") else (
                    "short" if signal in ("Sell Signal", "Strong Sell") else None
                )
                active = conn.execute(
                    "SELECT * FROM opportunities WHERE symbol=? AND status='tracking'",
                    (symbol,),
                ).fetchall()
                for item in active:
                    result = self._update_opportunity(conn, item, row, price, now)
                    counts["updated"] += 1
                    if result:
                        counts["closed"] += 1

                if not side:
                    continue
                recent = conn.execute(
                    "SELECT opportunity_id FROM opportunities WHERE symbol=? AND side=? "
                    "AND signal=? AND observed_at>=? ORDER BY observed_at DESC LIMIT 1",
                    (symbol, side, signal, (now - timedelta(minutes=30)).isoformat(timespec="seconds")),
                ).fetchone()
                if recent:
                    continue
                stop = _float(row.get("Stop Loss %") or row.get("stop_loss_pct")) or self.STOP_LOSS_PCT
                target = _float(row.get("Take Profit %") or row.get("take_profit_pct")) or self.TAKE_PROFIT_PCT
                stop = min(max(stop, 0.2), 25.0)
                target = min(max(target, 0.2), 50.0)
                expiry = now + timedelta(minutes=self.HORIZON_MINUTES)
                feature_data = _features(row, side)
                probability = self.predict_probability(row, side)
                conn.execute(
                    "INSERT INTO opportunities (opportunity_id,symbol,side,signal,observed_at,entry_price,"
                    "stop_loss_pct,take_profit_pct,expires_at,last_price,shadow_probability,features_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, symbol, side, signal, stamp, price, stop, target,
                     expiry.isoformat(timespec="seconds"), price, probability,
                     json.dumps(feature_data, allow_nan=False)),
                )
                counts["new_signals"] += 1
            conn.commit()
        return counts

    def _update_opportunity(self, conn, item, row, price: float, now: datetime) -> bool:
        side = item["side"]
        entry = float(item["entry_price"])
        move = self._directional_move(side, entry, price)
        mfe = max(float(item["mfe_pct"] or 0), move)
        mae = max(float(item["mae_pct"] or 0), -move)
        stop_move = -float(item["stop_loss_pct"])
        target_move = float(item["take_profit_pct"])
        # Only consume explicitly scoped observation-range fields. Generic
        # 24h High/Low values may include prices from before signal time.
        high = _float(row.get("Observation High"))
        low = _float(row.get("Observation Low"))
        stop_hit = target_hit = False
        if side == "long":
            stop_price, target_price = entry * (1 - item["stop_loss_pct"] / 100), entry * (1 + item["take_profit_pct"] / 100)
            stop_hit = (low is not None and low <= stop_price) or move <= stop_move
            target_hit = (high is not None and high >= target_price) or move >= target_move
        else:
            stop_price, target_price = entry * (1 + item["stop_loss_pct"] / 100), entry * (1 - item["take_profit_pct"] / 100)
            stop_hit = (high is not None and high >= stop_price) or move <= stop_move
            target_hit = (low is not None and low <= target_price) or move >= target_move

        conn.execute(
            "UPDATE opportunities SET last_price=?,mfe_pct=?,mae_pct=? WHERE opportunity_id=?",
            (price, max(0.0, mfe), max(0.0, mae), item["opportunity_id"]),
        )
        # An executed paper trade is labeled from its actual paper exit, not a synthetic exit.
        if item["execution_status"] == "paper":
            return False
        exit_reason = None
        exit_price = price
        if stop_hit:  # conservative when one observation appears to cross both barriers
            exit_reason, exit_price = "stop_loss", stop_price
        elif target_hit:
            exit_reason, exit_price = "take_profit", target_price
        elif now >= _parse_time(item["expires_at"]):
            exit_reason = "time_expiry"
        if not exit_reason:
            return False
        gross = self._directional_move(side, entry, exit_price)
        net = gross - self.ROUND_TRIP_COST_PCT
        outcome = "win" if net > 0.25 else "loss" if net < -0.25 else "breakeven"
        conn.execute(
            "UPDATE opportunities SET status='closed',outcome=?,net_return_pct=?,exit_reason=?,label_at=? "
            "WHERE opportunity_id=?",
            (outcome, round(net, 5), exit_reason, now.isoformat(timespec="seconds"), item["opportunity_id"]),
        )
        return True

    def sync_paper_trades(self, trades: list[dict[str, Any]]) -> dict[str, int]:
        """Sync only SignalTracker paper trades; this API is never fed live bot history."""
        result = {"linked": 0, "labeled": 0}
        with self._connect() as conn:
            for trade in trades or []:
                if not isinstance(trade, dict):
                    continue
                trade_id = str(trade.get("trade_uid") or trade.get("trade_id") or "").strip()
                symbol = str(trade.get("symbol") or "").upper().strip()
                if not trade_id or not symbol:
                    continue
                status = str(trade.get("status") or "").lower()
                side = str(trade.get("side") or "long").lower()
                side = "short" if side == "short" else "long"
                existing = conn.execute(
                    "SELECT opportunity_id FROM opportunities WHERE paper_trade_id=?",
                    (trade_id,),
                ).fetchone()
                if existing:
                    opportunity_id = existing["opportunity_id"]
                else:
                    entry_time = _parse_time(trade.get("entry_time"))
                    candidates = conn.execute(
                        "SELECT opportunity_id,observed_at FROM opportunities "
                        "WHERE symbol=? AND side=? AND execution_status='unexecuted' "
                        "ORDER BY observed_at DESC LIMIT 20",
                        (symbol, side),
                    ).fetchall()
                    eligible = [
                        (abs((_parse_time(candidate["observed_at"]) - entry_time).total_seconds()), candidate)
                        for candidate in candidates
                    ]
                    eligible = [pair for pair in eligible if pair[0] <= 48 * 3600]
                    match = min(eligible, key=lambda pair: pair[0])[1] if eligible else None
                    if match:
                        opportunity_id = match["opportunity_id"]
                        conn.execute(
                            "UPDATE opportunities SET execution_status='paper',execution_reason='paper_trade_open',"
                            "paper_trade_id=? WHERE opportunity_id=?",
                            (trade_id, opportunity_id),
                        )
                        result["linked"] += 1
                    else:
                        indicators = trade.get("entry_indicators") or {}
                        if isinstance(indicators, str):
                            try:
                                indicators = json.loads(indicators)
                            except ValueError:
                                indicators = {}
                        price = _float(trade.get("entry_price"))
                        if not price or price <= 0:
                            continue
                        opportunity_id = "paper:" + trade_id
                        conn.execute(
                            "INSERT OR IGNORE INTO opportunities "
                            "(opportunity_id,symbol,side,signal,observed_at,entry_price,stop_loss_pct,take_profit_pct,"
                            "expires_at,last_price,source,execution_status,execution_reason,paper_trade_id,features_json) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?, 'paper','paper','paper_trade_imported',?,?)",
                            (opportunity_id,symbol,side,str(trade.get("entry_signal") or "Paper Trade"),
                             entry_time.isoformat(timespec="seconds"),price,self.STOP_LOSS_PCT,self.TAKE_PROFIT_PCT,
                             (entry_time+timedelta(minutes=self.HORIZON_MINUTES)).isoformat(timespec="seconds"),
                             price,trade_id,json.dumps(_features(indicators,side))),
                        )
                if status == "closed":
                    net = _float(trade.get("pnl_pct_net"))
                    if net is None:
                        net = _float(trade.get("pnl_percent")) or _float(trade.get("pnl_pct")) or 0.0
                    outcome = "win" if net > 0.25 else "loss" if net < -0.25 else "breakeven"
                    conn.execute(
                        "UPDATE opportunities SET source='paper',execution_status='paper',execution_reason='paper_trade_closed',status='closed',"
                        "outcome=?,net_return_pct=?,exit_reason=?,label_at=? WHERE opportunity_id=?",
                        (outcome,round(net,5),str(trade.get("exit_reason") or "paper_exit"),
                         str(trade.get("exit_time") or datetime.now().isoformat()),opportunity_id),
                    )
                    result["labeled"] += 1
            conn.commit()
        return result

    def sync_real_trades(self, trades: list[dict[str, Any]]) -> dict[str, int]:
        """Import exchange-verified, closed fills with explicitly net PnL.

        This is an ingestion boundary, not an exchange client. The caller-supplied
        exchange_verified flag is a trust assertion, not cryptographic proof; only
        trusted code that has reconciled the aggregate round trip against exchange
        order/trade history should call this method. Net returns must include fees.
        Duplicate exchange trade records are ignored idempotently.
        """
        result = {"imported": 0, "duplicates": 0, "rejected": 0}
        with self._connect() as conn:
            for trade in trades or []:
                if not isinstance(trade, dict):
                    result["rejected"] += 1
                    continue
                exchange = str(trade.get("exchange") or "").strip().lower()
                trade_id = str(trade.get("exchange_trade_id") or trade.get("trade_id") or "").strip()
                symbol = str(trade.get("symbol") or "").strip().upper()
                side = str(trade.get("side") or "").strip().lower()
                status = str(trade.get("status") or "").strip().lower()
                entry = _float(trade.get("entry_price"))
                exit_price = _float(trade.get("exit_price"))
                net = _float(trade.get("net_return_pct"))
                try:
                    if not trade.get("entry_time") or not trade.get("exit_time"):
                        raise ValueError("Missing fill timestamps")
                    entry_time = datetime.fromisoformat(
                        str(trade["entry_time"]).replace("Z", "+00:00")
                    ).replace(tzinfo=None)
                    exit_time = datetime.fromisoformat(
                        str(trade["exit_time"]).replace("Z", "+00:00")
                    ).replace(tzinfo=None)
                except (TypeError, ValueError):
                    result["rejected"] += 1
                    continue
                verified = trade.get("exchange_verified") is True
                net_confirmed = trade.get("pnl_is_net") is True
                if (exchange != "binance" or not trade_id or not symbol or side not in ("long", "short")
                        or status != "closed" or not verified or not net_confirmed
                        or entry is None or entry <= 0 or exit_price is None or exit_price <= 0
                        or net is None or exit_time < entry_time):
                    result["rejected"] += 1
                    continue
                indicators = trade.get("entry_indicators") or {}
                if isinstance(indicators, str):
                    try:
                        indicators = json.loads(indicators)
                    except ValueError:
                        indicators = {}
                if not isinstance(indicators, dict):
                    indicators = {}
                opportunity_id = str(trade.get("opportunity_id") or "").strip() or None
                if opportunity_id:
                    linked = conn.execute(
                        "SELECT features_json FROM opportunities WHERE opportunity_id=?", (opportunity_id,)
                    ).fetchone()
                    if not linked:
                        result["rejected"] += 1
                        continue
                    # Preserve the exact point-in-time scanner snapshot for a linked trade.
                    try:
                        indicators = json.loads(linked["features_json"])
                    except (TypeError, ValueError):
                        result["rejected"] += 1
                        continue
                feature_snapshot = _features(indicators, side)
                if sum(value is not None for key, value in feature_snapshot.items() if key != "is_short") < 3:
                    result["rejected"] += 1
                    continue
                outcome = "win" if net > 0.25 else "loss" if net < -0.25 else "breakeven"
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO real_trade_labels "
                    "(exchange,exchange_trade_id,opportunity_id,symbol,side,entry_time,exit_time,"
                    "entry_price,exit_price,net_return_pct,outcome,features_json,verified,imported_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                    (exchange,trade_id,opportunity_id,symbol,side,
                     entry_time.isoformat(timespec="seconds"),exit_time.isoformat(timespec="seconds"),
                     entry,exit_price,round(net,5),outcome,
                     json.dumps(feature_snapshot,allow_nan=False),
                     datetime.now().isoformat(timespec="seconds")),
                )
                if cursor.rowcount:
                    result["imported"] += 1
                else:
                    result["duplicates"] += 1
            conn.commit()
        return result

    def mark_execution_decisions(self, decisions: dict[str, str]) -> int:
        """Attach the paper engine's reason when a signal did not become a paper position."""
        updated = 0
        cutoff = (datetime.now() - timedelta(hours=48)).isoformat(timespec="seconds")
        with self._connect() as conn:
            for symbol, reason in (decisions or {}).items():
                symbol = str(symbol or "").upper().strip()
                reason = str(reason or "").strip()[:120]
                if not symbol or not reason:
                    continue
                cursor = conn.execute(
                    "UPDATE opportunities SET execution_reason=? WHERE opportunity_id=("
                    "SELECT opportunity_id FROM opportunities WHERE symbol=? "
                    "AND execution_status='unexecuted' AND observed_at>=? "
                    "ORDER BY observed_at DESC LIMIT 1)",
                    (reason, symbol, cutoff),
                )
                updated += max(0, cursor.rowcount)
            conn.commit()
        return updated

    def record_backtest_sample(self, sample_id: str, symbol: str, side: str, entry_price: float,
                               net_return_pct: float, features: dict[str, Any], observed_at: Any = None) -> bool:
        """Explicit import path for vetted, point-in-time backtest samples."""
        if not sample_id or not symbol or not _float(entry_price) or entry_price <= 0:
            return False
        net = _float(net_return_pct)
        if net is None:
            return False
        outcome = "win" if net > 0.25 else "loss" if net < -0.25 else "breakeven"
        stamp = _parse_time(observed_at).isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO opportunities "
                "(opportunity_id,symbol,side,signal,observed_at,entry_price,stop_loss_pct,take_profit_pct,"
                "expires_at,last_price,status,outcome,net_return_pct,exit_reason,source,execution_status,features_json,label_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'closed',?,?,?,'backtest','unexecuted',?,?)",
                ("backtest:"+str(sample_id),symbol.upper(),"short" if side=="short" else "long","Backtest",
                 stamp,float(entry_price),self.STOP_LOSS_PCT,self.TAKE_PROFIT_PCT,stamp,float(entry_price),
                 outcome,net,"backtest_import",json.dumps(_features(features,"short" if side=="short" else "long")),
                 datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
            return conn.total_changes > 0

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT COUNT(*) AS total,
                SUM(CASE WHEN status='tracking' THEN 1 ELSE 0 END) AS tracking,
                SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) AS labeled,
                SUM(CASE WHEN source='paper' THEN 1 ELSE 0 END) AS paper,
                SUM(CASE WHEN source='signal' THEN 1 ELSE 0 END) AS signals,
                SUM(CASE WHEN source='backtest' THEN 1 ELSE 0 END) AS backtests,
                SUM(CASE WHEN source='signal' AND execution_status='unexecuted' AND outcome='win' THEN 1 ELSE 0 END) AS missed_wins,
                SUM(CASE WHEN source='signal' AND execution_status='unexecuted' AND outcome='loss' THEN 1 ELSE 0 END) AS missed_losses,
                SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN outcome='loss' THEN 1 ELSE 0 END) AS losses
                FROM opportunities
            """).fetchone()
            real = conn.execute("""
                SELECT COUNT(*) AS total,
                SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN outcome='loss' THEN 1 ELSE 0 END) AS losses
                FROM real_trade_labels
            """).fetchone()
        data = {key: int(row[key] or 0) for key in row.keys()}
        data["real_trades"] = int(real["total"] or 0)
        data["total"] += data["real_trades"]
        data["labeled"] += data["real_trades"]
        data["wins"] += int(real["wins"] or 0)
        data["losses"] += int(real["losses"] or 0)
        data["training_samples"] = data["wins"] + data["losses"]
        model = self._model_payload() or {}
        data["last_trained_at"] = model.get("trained_at")
        data["holdout_accuracy"] = model.get("holdout_accuracy")
        data["majority_baseline_accuracy"] = model.get("majority_baseline_accuracy")
        data["beats_baseline"] = model.get("beats_baseline")
        data["source_metrics"] = model.get("source_metrics", {})
        data["training_source_counts"] = model.get("training_source_counts", {})
        return data

    def get_recent_opportunities(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT opportunity_id,symbol,side,signal,observed_at,entry_price,status,outcome,net_return_pct,exit_reason,"
                "mfe_pct,mae_pct,execution_status,execution_reason,source,shadow_probability,paper_trade_id "
                "FROM opportunities ORDER BY observed_at DESC LIMIT ?",
                (max(1,min(int(limit),100)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def _training_rows(self):
        # If a verified live fill is mapped to a scanner opportunity, train on the
        # exchange result only; do not count the same opportunity twice.
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT o.observed_at, o.features_json, o.outcome, o.source
                FROM opportunities o
                WHERE o.status='closed' AND o.outcome IN ('win','loss')
                  AND o.source IN ('signal','paper','backtest')
                  AND NOT EXISTS (
                    SELECT 1 FROM real_trade_labels r
                    WHERE r.opportunity_id=o.opportunity_id
                  )
                UNION ALL
                SELECT r.entry_time AS observed_at, r.features_json, r.outcome, 'real' AS source
                FROM real_trade_labels r
                WHERE r.outcome IN ('win','loss')
                ORDER BY observed_at ASC
            """).fetchall()
        return rows

    def train(self) -> dict[str, Any]:
        rows = self._training_rows()
        total = len(rows)
        if total < 40:
            return {"trained": False, "reason": "need_at_least_40_labeled_samples", "samples": total}
        split = max(1, int(total * 0.8))
        train_rows, test_rows = rows[:split], rows[split:]
        if not test_rows:
            return {"trained": False, "reason": "holdout_set_empty", "samples": total}

        def matrix(items):
            x, y, sources = [], [], []
            for item in items:
                try:
                    features = json.loads(item["features_json"])
                except (TypeError, ValueError):
                    continue
                x.append([_float(features.get(name)) for name in FEATURES])
                y.append(1.0 if item["outcome"] == "win" else 0.0)
                sources.append(str(item["source"]))
            return x, np.asarray(y, dtype=float), np.asarray(sources, dtype=object)

        train_x, train_y, train_sources = matrix(train_rows)
        test_x, test_y, test_sources = matrix(test_rows)
        if len(train_y) < 30 or len(test_y) < 5 or len(set(train_y.tolist())) < 2 or len(set(test_y.tolist())) < 2:
            return {"trained": False, "reason": "insufficient_class_balance", "samples": total}
        x_train = np.asarray(train_x, dtype=float)
        x_test = np.asarray(test_x, dtype=float)
        means = np.zeros(x_train.shape[1], dtype=float)
        for column in range(x_train.shape[1]):
            valid = x_train[:, column][np.isfinite(x_train[:, column])]
            means[column] = float(np.mean(valid)) if valid.size else 0.0
        x_train = np.where(np.isfinite(x_train), x_train, means)
        x_test = np.where(np.isfinite(x_test), x_test, means)
        scales = np.std(x_train, axis=0)
        scales = np.where(scales < 1e-8, 1.0, scales)
        x_train = np.clip((x_train - means) / scales, -8, 8)
        x_test = np.clip((x_test - means) / scales, -8, 8)

        weights = np.zeros(x_train.shape[1], dtype=float)
        bias = 0.0
        learning_rate = 0.08
        # Reduce domination by whichever data source happens to have the most rows.
        source_counts = {source: int(np.sum(train_sources == source)) for source in set(train_sources)}
        sample_weights = np.asarray(
            [1.0 / math.sqrt(source_counts[source]) for source in train_sources], dtype=float
        )
        sample_weights /= float(np.mean(sample_weights))
        for _ in range(600):
            logits = np.clip(x_train @ weights + bias, -30, 30)
            probs = 1.0 / (1.0 + np.exp(-logits))
            error = (probs - train_y) * sample_weights
            weights -= learning_rate * ((x_train.T @ error) / np.sum(sample_weights) + 0.01 * weights)
            bias -= learning_rate * float(np.sum(error) / np.sum(sample_weights))

        test_probs = 1.0 / (1.0 + np.exp(-np.clip(x_test @ weights + bias, -30, 30)))
        predictions = (test_probs >= 0.5).astype(float)
        accuracy = float(np.mean(predictions == test_y))
        precision = float(np.sum((predictions == 1) & (test_y == 1)) / max(1, np.sum(predictions == 1)))
        baseline = float(max(np.mean(test_y), 1.0 - np.mean(test_y)))
        source_metrics = {}
        for source in sorted(set(test_sources)):
            mask = test_sources == source
            source_y, source_pred = test_y[mask], predictions[mask]
            source_metrics[source] = {
                "samples": int(len(source_y)),
                "accuracy": round(float(np.mean(source_pred == source_y)), 4),
                "precision": round(float(np.sum((source_pred == 1) & (source_y == 1))
                                        / max(1, np.sum(source_pred == 1))), 4),
                "majority_baseline_accuracy": round(float(max(np.mean(source_y), 1.0 - np.mean(source_y))), 4),
            }
        report = {
            "version": self.MODEL_VERSION,
            "trained_at": datetime.now().isoformat(timespec="seconds"),
            "samples": total,
            "train_samples": int(len(train_y)),
            "holdout_samples": int(len(test_y)),
            "holdout_accuracy": round(accuracy, 4),
            "holdout_precision": round(precision, 4),
            "majority_baseline_accuracy": round(baseline, 4),
            "beats_baseline": bool(accuracy > baseline),
            "source_metrics": source_metrics,
            "training_source_counts": source_counts,
            "features": list(FEATURES),
            "means": means.tolist(),
            "scales": scales.tolist(),
            "weights": weights.tolist(),
            "bias": float(bias),
            "mode": "shadow_only",
        }
        temp = self.model_path.with_suffix(".tmp")
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
        temp.replace(self.model_path)
        return {"trained": True, **{k: report[k] for k in (
            "samples","train_samples","holdout_samples","holdout_accuracy",
            "holdout_precision","majority_baseline_accuracy","beats_baseline","source_metrics",
            "training_source_counts","trained_at"
        )}}

    def predict_latest(self, limit: int = 20) -> list[dict[str, Any]]:
        model = self._model_payload()
        if not model:
            return []
        rows = self.get_recent_opportunities(limit)
        # Predictions are recorded at signal time. Never recompute from post-entry prices.
        return rows
