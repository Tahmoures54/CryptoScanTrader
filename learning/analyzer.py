# learning/analyzer.py
"""
Failure Analyzer - v2.0
Deep analysis of trading patterns with full Long/Short awareness.
Compatible with TradeLearner v2.0 (no direct DB access).
"""

import json
import logging
from datetime import datetime, timedelta
from collections import defaultdict
from typing import Dict, List, Any, Optional, Tuple

logger = logging.getLogger(__name__)


class FailureAnalyzer:
    """
    تحلیل‌گر هوشمند شکست‌های معاملاتی.

    ⚠️  هیچ دسترسی مستقیمی به DB یا conn ندارد.
    همه داده‌ها از طریق public API لرنر گرفته میشه.
    """

    # آستانه‌های تحلیل
    MIN_TRADES_FOR_ANALYSIS  = 5    # حداقل معامله برای تحلیل یک نماد/side
    MIN_TRADES_FOR_GLOBAL    = 10   # حداقل برای تحلیل کلی
    HIGH_LOSS_RATE_THRESHOLD = 60   # نرخ شکست بالا (٪)
    LOW_WIN_RATE_WARNING     = 40   # وین ریت پایین (٪)
    HIGH_WIN_RATE_TARGET     = 60   # وین ریت عالی (٪)
    SIDE_IMBALANCE_THRESHOLD = 20   # اختلاف وین ریت Long/Short

    def __init__(self, learner: Any):
        """
        Args:
            learner: نمونه‌ای از TradeLearner
        """
        self.learner = learner
        self._cache: Dict[str, Any]   = {}
        self._cache_time: Optional[datetime] = None
        self._cache_ttl  = timedelta(seconds=30)   # cache به مدت 30 ثانیه

    # ══════════════════════════════════════════════════════════
    #  Cache Management
    # ══════════════════════════════════════════════════════════

    def _is_cache_valid(self) -> bool:
        if self._cache_time is None:
            return False
        return (datetime.now() - self._cache_time) < self._cache_ttl

    def _get_cached_stats(self) -> Dict:
        """دریافت آمار با cache"""
        if not self._is_cache_valid() or "stats" not in self._cache:
            try:
                self._cache["stats"] = self.learner.get_statistics()
                self._cache_time = datetime.now()
            except Exception as e:
                logger.error(f"Failed to get statistics: {e}")
                self._cache["stats"] = self._empty_stats()
        return self._cache["stats"]

    def _get_cached_side_stats(self) -> Dict[str, Dict]:
        """
        آمار تفکیک‌شده Long/Short.
        از فیلدهای long_stats و short_stats در get_statistics استفاده میکنه.
        """
        stats = self._get_cached_stats()
        return {
            "long":  stats.get("long_stats",  {}),
            "short": stats.get("short_stats", {}),
        }

    @staticmethod
    def _empty_stats() -> Dict:
        return {
            "total_trades":  0,
            "wins":          0,
            "losses":        0,
            "win_rate":      0.0,
            "active_rules":  0,
            "total_saves":   0,
            "avg_win_pct":   0.0,
            "avg_loss_pct":  0.0,
            "avg_duration_min": 0.0,
            "long_stats":    {},
            "short_stats":   {},
        }

    def invalidate_cache(self) -> None:
        """پاک کردن cache - بعد از record جدید صدا بزن"""
        self._cache.clear()
        self._cache_time = None

    # ══════════════════════════════════════════════════════════
    #  Rule Performance
    # ══════════════════════════════════════════════════════════

    def get_rule_performance(self) -> List[Dict]:
        """
        عملکرد هر قانون یاد گرفته شده.

        Returns:
            List of dicts with keys:
            id, type, side, action, severity, count,
            triggers, saves, efficiency, status
        """
        perf: List[Dict] = []

        try:
            # ✅ از public method لرنر استفاده میکنیم
            raw = self.learner.get_rule_performance()
        except Exception as e:
            logger.error(f"Failed to get rule performance from learner: {e}")
            raw = []

        for r in raw:
            triggers   = r.get("triggers",   0)
            saves      = r.get("saves",       0)
            count      = r.get("count",       0)
            efficiency = r.get("efficiency",  0.0)  # ✅ از learner میاد

            # تعیین وضعیت قانون
            if triggers == 0:
                status = "untested"
            elif efficiency >= 70:
                status = "highly_effective"
            elif efficiency >= 40:
                status = "effective"
            elif efficiency >= 10:
                status = "learning"
            else:
                status = "ineffective"

            perf.append({
                "id":         r.get("id",       ""),
                "type":       r.get("type",     ""),
                "side":       r.get("side",     "both"),
                "action":     r.get("action",   "warn"),
                "severity":   r.get("severity", "medium"),
                "count":      count,
                "triggers":   triggers,
                "saves":      saves,
                "efficiency": efficiency,   # ✅ نام درست (dashboard انتظارش را داره)
                "accuracy":   efficiency,   # ✅ alias برای compatibility
                "status":     status,
            })

        return sorted(perf, key=lambda x: x["saves"], reverse=True)

    # ══════════════════════════════════════════════════════════
    #  Suggestions
    # ══════════════════════════════════════════════════════════

    def suggest_improvements(self) -> List[str]:
        """
        پیشنهادات بهبود به صورت string.
        (برای سازگاری با نسخه قبلی dashboard)

        Returns:
            List of suggestion strings
        """
        items = self.get_insights()
        if not items:
            return ["✅ Keep going! Generating more data for deeper AI analysis…"]
        return [f"{item['icon']}  {item['title']}: {item['message']}" for item in items]

    def get_insights(self) -> List[Dict]:
        """
        تولید insights ساختارمند.

        Returns:
            List of dicts:
            {icon, title, message, color, priority, category}
        """
        insights: List[Dict] = []
        stats      = self._get_cached_stats()
        side_stats = self._get_cached_side_stats()
        total      = stats.get("total_trades", 0)

        # ── 1. Win Rate کلی ───────────────────────────────────
        self._analyze_global_winrate(insights, stats, total)

        # ── 2. تفکیک Long/Short ───────────────────────────────
        self._analyze_side_performance(insights, side_stats)

        # ── 3. بدترین نمادها ──────────────────────────────────
        self._analyze_worst_symbols(insights)

        # ── 4. عملکرد قوانین ──────────────────────────────────
        self._analyze_rule_effectiveness(insights, stats)

        # ── 5. میانگین ضرر ────────────────────────────────────
        self._analyze_avg_loss(insights, stats)

        # ── 6. مدت زمان معاملات ───────────────────────────────
        self._analyze_trade_duration(insights, stats)

        # ── 7. داده کافی نیست ────────────────────────────────
        if total < self.MIN_TRADES_FOR_ANALYSIS:
            insights.append({
                "icon":     "📈",
                "title":    "Keep Trading",
                "message":  (
                    f"Only {total} closed trades recorded. "
                    f"Need at least {self.MIN_TRADES_FOR_ANALYSIS} "
                    "for meaningful insights."
                ),
                "color":    "#94a3b8",
                "priority": 0,
                "category": "info",
            })

        # مرتب‌سازی بر اساس اهمیت
        return sorted(insights, key=lambda x: x.get("priority", 0), reverse=True)

    # ──────────────────────────────────────────────────────────
    #  بخش‌های تحلیل
    # ──────────────────────────────────────────────────────────

    def _analyze_global_winrate(
        self, insights: List[Dict], stats: Dict, total: int
    ) -> None:
        if total < self.MIN_TRADES_FOR_GLOBAL:
            return

        win_rate = stats.get("win_rate", 0)

        if win_rate < self.LOW_WIN_RATE_WARNING:
            insights.append({
                "icon":     "📉",
                "title":    "Win Rate Below Target",
                "message":  (
                    f"Win rate is {win_rate:.1f}% "
                    f"(target ≥ {self.LOW_WIN_RATE_WARNING}%). "
                    "The AI is learning to block bad setups. "
                    "Consider lowering your risk % temporarily."
                ),
                "color":    "#ef4444",
                "priority": 10,
                "category": "warning",
            })
        elif win_rate >= self.HIGH_WIN_RATE_TARGET:
            insights.append({
                "icon":     "🚀",
                "title":    "Excellent Win Rate",
                "message":  (
                    f"Win rate is {win_rate:.1f}% — "
                    "the AI rules are working effectively!"
                ),
                "color":    "#10b981",
                "priority": 5,
                "category": "success",
            })
        else:
            insights.append({
                "icon":     "✅",
                "title":    "Acceptable Win Rate",
                "message":  (
                    f"Win rate is {win_rate:.1f}%. "
                    "Trending in the right direction."
                ),
                "color":    "#f59e0b",
                "priority": 3,
                "category": "info",
            })

    def _analyze_side_performance(
        self, insights: List[Dict], side_stats: Dict[str, Dict]
    ) -> None:
        """تحلیل عملکرد Long در برابر Short"""
        long_data  = side_stats.get("long",  {})
        short_data = side_stats.get("short", {})

        for side, data in [("LONG", long_data), ("SHORT", short_data)]:
            t = data.get("total", 0)
            w = data.get("wins",  0)
            if t < self.MIN_TRADES_FOR_ANALYSIS:
                continue

            rate = data.get("win_rate", w / t * 100 if t else 0)

            if rate < 30:
                insights.append({
                    "icon":     "⚠️",
                    "title":    f"Poor {side} Performance",
                    "message":  (
                        f"You are losing most {side} trades "
                        f"({rate:.1f}% win rate over {t} trades). "
                        "Consider pausing or reviewing this direction."
                    ),
                    "color":    "#ef4444",
                    "priority": 9,
                    "category": "warning",
                })
            elif rate > 70:
                insights.append({
                    "icon":     "⭐",
                    "title":    f"Strong {side} Advantage",
                    "message":  (
                        f"{side} setups are extremely profitable "
                        f"({rate:.1f}% win rate over {t} trades). "
                        "Consider increasing allocation here."
                    ),
                    "color":    "#10b981",
                    "priority": 4,
                    "category": "success",
                })

        # بررسی عدم تعادل بین Long و Short
        long_wr  = long_data.get("win_rate",  0)
        short_wr = short_data.get("win_rate", 0)
        lt       = long_data.get("total",     0)
        st       = short_data.get("total",    0)

        if (lt >= self.MIN_TRADES_FOR_ANALYSIS
                and st >= self.MIN_TRADES_FOR_ANALYSIS
                and abs(long_wr - short_wr) > self.SIDE_IMBALANCE_THRESHOLD):

            better  = "LONG"  if long_wr > short_wr else "SHORT"
            worse   = "SHORT" if long_wr > short_wr else "LONG"
            b_wr    = max(long_wr, short_wr)
            w_wr    = min(long_wr, short_wr)

            insights.append({
                "icon":     "📊",
                "title":    f"Strong {better} Bias Detected",
                "message":  (
                    f"{better} trades win {b_wr:.0f}% vs "
                    f"{worse} {w_wr:.0f}%. "
                    f"Consider reducing {worse} exposure "
                    f"and focusing on {better} setups."
                ),
                "color":    "#f59e0b",
                "priority": 7,
                "category": "suggestion",
            })

    def _analyze_worst_symbols(self, insights: List[Dict]) -> None:
        """بررسی نمادهای با بیشترین شکست"""
        try:
            worst = self.learner.get_worst_symbols(min_trades=3)
        except Exception as e:
            logger.error(f"Failed to get worst symbols: {e}")
            return

        if not worst:
            return

        top = worst[0]
        if top.get("loss_rate", 0) > self.HIGH_LOSS_RATE_THRESHOLD:
            avg_pnl = top.get("avg_pnl", 0)
            insights.append({
                "icon":     "🚫",
                "title":    f"Avoid {top['symbol']} ({top.get('side','?').upper()})",
                "message":  (
                    f"Loss rate is {top['loss_rate']}% "
                    f"({top.get('losses',0)}/{top.get('total',0)} trades). "
                    f"Avg PnL: {avg_pnl:+.2f}%. "
                    "This symbol/direction combination is consistently losing."
                ),
                "color":    "#ef4444",
                "priority": 8,
                "category": "warning",
            })

        # نمادهایی که خوب کار میکنن
        for sym in worst:
            if sym.get("loss_rate", 100) < 30 and sym.get("total", 0) >= 5:
                insights.append({
                    "icon":     "💎",
                    "title":    f"Best Symbol: {sym['symbol']} ({sym.get('side','?').upper()})",
                    "message":  (
                        f"Only {sym['loss_rate']}% loss rate "
                        f"over {sym['total']} trades. "
                        f"Avg PnL: {sym.get('avg_pnl',0):+.2f}%."
                    ),
                    "color":    "#10b981",
                    "priority": 3,
                    "category": "success",
                })

    def _analyze_rule_effectiveness(
        self, insights: List[Dict], stats: Dict
    ) -> None:
        """تحلیل اثربخشی قوانین AI"""
        active_rules = stats.get("active_rules", 0)
        saves        = stats.get("total_saves",  0)
        total        = stats.get("total_trades", 0)

        if active_rules == 0:
            insights.append({
                "icon":     "🔓",
                "title":    "No Active Rules",
                "message":  (
                    "AI has not learned any rules yet. "
                    "Need more closed trades with losses to start learning."
                ),
                "color":    "#94a3b8",
                "priority": 2,
                "category": "info",
            })
            return

        if saves > 0 and total > 0:
            save_rate = saves / total * 100
            insights.append({
                "icon":     "🛡️",
                "title":    "AI Protection Active",
                "message":  (
                    f"{active_rules} rules active. "
                    f"Blocked {saves} trades ({save_rate:.1f}% of total). "
                    "Rules are helping avoid repeat mistakes."
                ),
                "color":    "#3b82f6",
                "priority": 4,
                "category": "info",
            })

        # قوانین ناکارامد
        perf     = self.get_rule_performance()
        bad_rules = [
            r for r in perf
            if r["triggers"] >= 5 and r["efficiency"] < 20
        ]
        if bad_rules:
            names = ", ".join(
                r["type"].replace("_", " ").title()
                for r in bad_rules[:2]
            )
            insights.append({
                "icon":     "🔧",
                "title":    "Ineffective Rules Detected",
                "message":  (
                    f"{len(bad_rules)} rule(s) have low efficiency: {names}. "
                    "Consider deactivating them from the Rules tab."
                ),
                "color":    "#f59e0b",
                "priority": 5,
                "category": "suggestion",
            })

    def _analyze_avg_loss(
        self, insights: List[Dict], stats: Dict
    ) -> None:
        """تحلیل میانگین ضرر"""
        avg_loss = stats.get("avg_loss_pct", 0)
        avg_win  = stats.get("avg_win_pct",  0)

        if avg_loss < -3:
            insights.append({
                "icon":     "💸",
                "title":    "Large Average Loss",
                "message":  (
                    f"Average loss is {avg_loss:.2f}%. "
                    "Consider tightening stop-loss levels "
                    "or reducing position size."
                ),
                "color":    "#ef4444",
                "priority": 8,
                "category": "warning",
            })

        # بررسی Risk/Reward
        if avg_win > 0 and avg_loss < 0:
            rr = abs(avg_win / avg_loss)
            if rr < 1.0:
                insights.append({
                    "icon":     "⚖️",
                    "title":    "Poor Risk/Reward Ratio",
                    "message":  (
                        f"Avg win ({avg_win:.2f}%) < Avg loss ({avg_loss:.2f}%). "
                        f"R/R = {rr:.2f}. "
                        "Aim for at least 1.5:1 ratio."
                    ),
                    "color":    "#f59e0b",
                    "priority": 7,
                    "category": "warning",
                })
            elif rr >= 2.0:
                insights.append({
                    "icon":     "🎯",
                    "title":    "Excellent Risk/Reward",
                    "message":  (
                        f"R/R ratio is {rr:.2f} "
                        f"(win {avg_win:.2f}% / loss {avg_loss:.2f}%). "
                        "Great trade management!"
                    ),
                    "color":    "#10b981",
                    "priority": 3,
                    "category": "success",
                })

    def _analyze_trade_duration(
        self, insights: List[Dict], stats: Dict
    ) -> None:
        """تحلیل مدت زمان معاملات"""
        avg_dur = stats.get("avg_duration_min", 0)

        if 0 < avg_dur < 10:
            insights.append({
                "icon":     "⚡",
                "title":    "Very Short Trade Duration",
                "message":  (
                    f"Average trade duration is only {avg_dur:.1f} minutes. "
                    "Frequent stop hunts detected. "
                    "Consider wider stops or lower-volatility windows."
                ),
                "color":    "#f59e0b",
                "priority": 6,
                "category": "warning",
            })
        elif avg_dur > 1440:   # بیش از 24 ساعت
            insights.append({
                "icon":     "⏳",
                "title":    "Very Long Trade Duration",
                "message":  (
                    f"Average trade is open for "
                    f"{avg_dur/60:.1f} hours. "
                    "Consider if your timeframe matches your strategy."
                ),
                "color":    "#94a3b8",
                "priority": 2,
                "category": "info",
            })

    # ══════════════════════════════════════════════════════════
    #  Pattern Analysis (بدون دسترسی مستقیم به DB)
    # ══════════════════════════════════════════════════════════

    def get_failure_pattern_summary(self) -> Dict[str, Any]:
        """
        خلاصه الگوهای شکست از top_failure_reasons.

        Returns:
            {
              total_failures: int,
              patterns: [{type, count, percentage, side}],
              most_common: str | None
            }
        """
        try:
            top = self.learner.get_top_failure_reasons(limit=10)
        except Exception as e:
            logger.error(f"Failed to get failure reasons: {e}")
            return {"total_failures": 0, "patterns": [], "most_common": None}

        if not top:
            return {"total_failures": 0, "patterns": [], "most_common": None}

        total_count = sum(count for _, count in top)

        patterns = []
        for reason_type, count in top:
            # تشخیص side از نام pattern
            if reason_type.startswith("long_"):
                side = "long"
            elif reason_type.startswith("short_"):
                side = "short"
            else:
                side = "both"

            patterns.append({
                "type":       reason_type,
                "label":      reason_type.replace("_", " ").title(),
                "count":      count,
                "percentage": round(count / total_count * 100, 1),
                "side":       side,
            })

        return {
            "total_failures": total_count,
            "patterns":       patterns,
            "most_common":    patterns[0]["type"] if patterns else None,
        }

    def get_performance_trend(self, days: int = 30) -> List[Dict]:
        """
        روند عملکرد در N روز اخیر (بر اساس آمار کلی فعلی).
        توجه: این متد snapshot فعلی را برمیگردونه.
        برای trend واقعی نیاز به time-series data هست.
        """
        stats = self._get_cached_stats()
        return [{
            "date":        datetime.now().strftime("%Y-%m-%d"),
            "win_rate":    stats.get("win_rate", 0),
            "total":       stats.get("total_trades", 0),
            "active_rules": stats.get("active_rules", 0),
        }]

    # ══════════════════════════════════════════════════════════
    #  Utility
    # ══════════════════════════════════════════════════════════

    def get_full_report(self) -> Dict[str, Any]:
        """گزارش کامل برای export یا نمایش"""
        return {
            "generated_at":   datetime.now().isoformat(),
            "statistics":     self._get_cached_stats(),
            "rule_performance": self.get_rule_performance(),
            "failure_patterns": self.get_failure_pattern_summary(),
            "insights":       self.get_insights(),
        }

    def __repr__(self) -> str:
        stats = self._get_cached_stats()
        return (
            f"<FailureAnalyzer | "
            f"trades={stats.get('total_trades', 0)} | "
            f"rules={stats.get('active_rules', 0)}>"
        )