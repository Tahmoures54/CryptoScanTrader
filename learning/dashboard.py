# learning/dashboard.py
"""
Smart AI Learning Dashboard - v2.1
FIX: Fixed TclError on mouse wheel scroll after window close.
"""

import tkinter as tk
from tkinter import ttk, messagebox
import logging
import threading
import platform
from typing import Any, Optional, List, Dict

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
#  تشخیص فونت مناسب بر اساس سیستم‌عامل
# ─────────────────────────────────────────────────────────────
def _get_font(size: int = 10, weight: str = "normal") -> tuple:
    """انتخاب فونت بر اساس OS"""
    os_name = platform.system()
    if os_name == "Windows":
        family = "Segoe UI"
    elif os_name == "Darwin":
        family = "SF Pro Display"
    else:
        family = "DejaVu Sans"
    return (family, size, weight)


# ─────────────────────────────────────────────────────────────
#  Theme
# ─────────────────────────────────────────────────────────────
class Theme:
    BG_MAIN   = "#0f172a"
    BG_TAB    = "#1e293b"
    BG_CARD   = "#334155"
    BG_HOVER  = "#475569"
    FG_WHITE  = "#f8fafc"
    FG_MUTED  = "#94a3b8"
    FG_GREEN  = "#10b981"
    FG_RED    = "#ef4444"
    FG_BLUE   = "#3b82f6"
    FG_YELLOW = "#f59e0b"
    FG_PURPLE = "#a855f7"

    # رنگ‌بندی Treeview
    ROW_ODD   = "#1e293b"
    ROW_EVEN  = "#263548"
    ROW_BLOCK = "#3b1f1f"   # قوانین block
    ROW_WARN  = "#3b3020"   # قوانین warn


# ─────────────────────────────────────────────────────────────
#  Widget های کمکی
# ─────────────────────────────────────────────────────────────
class ScrollableFrame(tk.Frame):
    """Frame با scrollbar عمودی (ایمن در برابر بسته شدن پنجره)"""

    def __init__(self, parent, bg: str = Theme.BG_TAB, **kwargs):
        super().__init__(parent, bg=bg, **kwargs)

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview
        )
        self.inner = tk.Frame(self.canvas, bg=bg)

        self.inner.bind(
            "<Configure>",
            lambda e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all")
            ),
        )

        self.canvas_window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")

        # FIX v2.1: Bind mousewheel only when entering/exiting the canvas
        self.canvas.bind("<Enter>", self._on_enter)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def _on_canvas_configure(self, event):
        # Adjust the window width to match the canvas width
        self.canvas.itemconfig(self.canvas_window, width=event.width)

    def _on_enter(self, event):
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _on_leave(self, event):
        self.canvas.unbind_all("<MouseWheel>")
        
    def _on_mousewheel(self, event):
        if self.canvas.winfo_exists():
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")


class StatCard(tk.Frame):
    """کارت نمایش یک آمار"""

    def __init__(
        self,
        parent,
        title: str,
        value: str,
        color: str,
        subtitle: str = "",
    ):
        super().__init__(parent, bg=Theme.BG_CARD, padx=10)
        # عنوان
        tk.Label(
            self,
            text=title,
            fg=Theme.FG_MUTED,
            bg=Theme.BG_CARD,
            font=_get_font(9),
        ).pack(pady=(12, 0))
        # مقدار اصلی
        tk.Label(
            self,
            text=value,
            fg=color,
            bg=Theme.BG_CARD,
            font=_get_font(20, "bold"),
        ).pack(pady=2)
        # زیرنویس اختیاری
        if subtitle:
            tk.Label(
                self,
                text=subtitle,
                fg=Theme.FG_MUTED,
                bg=Theme.BG_CARD,
                font=_get_font(8),
            ).pack(pady=(0, 10))
        else:
            tk.Label(self, text="", bg=Theme.BG_CARD).pack(pady=(0, 8))


class LoadingOverlay(tk.Frame):
    """نمایش loading هنگام refresh"""

    def __init__(self, parent):
        super().__init__(parent, bg=Theme.BG_MAIN)
        tk.Label(
            self,
            text="⏳ Loading data...",
            fg=Theme.FG_BLUE,
            bg=Theme.BG_MAIN,
            font=_get_font(14, "bold"),
        ).place(relx=0.5, rely=0.5, anchor="center")


# ─────────────────────────────────────────────────────────────
#  Dashboard اصلی
# ─────────────────────────────────────────────────────────────
class LearningDashboard:

    def __init__(
        self,
        parent: tk.Widget,
        learner: Any,       # TradeLearner
        opportunity_learning: Any = None,
    ):
        self.learner  = learner
        self.opportunity_learning = opportunity_learning
        self._loading = False
        self._training = False

        # ── Window ────────────────────────────────────────────
        self.window = tk.Toplevel(parent)
        self.window.title("🤖 Smart AI Learning Center")
        self.window.geometry("980x700")
        self.window.minsize(800, 550)
        self.window.configure(bg=Theme.BG_MAIN)
        self.window.transient(parent)

        # بستن ایمن
        self.window.protocol("WM_DELETE_WINDOW", self._on_close)

        self._apply_styles()
        self._create_widgets()
        self.refresh()

    # ══════════════════════════════════════════════════════════
    #  Style
    # ══════════════════════════════════════════════════════════
    def _apply_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")

        style.configure(
            "TNotebook",
            background=Theme.BG_MAIN,
            borderwidth=0,
        )
        style.configure(
            "TNotebook.Tab",
            background=Theme.BG_CARD,
            foreground=Theme.FG_WHITE,
            padding=[14, 8],
            font=_get_font(10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", Theme.FG_BLUE)],
            foreground=[("selected", Theme.FG_WHITE)],
        )
        style.configure(
            "Treeview",
            background=Theme.ROW_ODD,
            foreground=Theme.FG_WHITE,
            fieldbackground=Theme.ROW_ODD,
            rowheight=28,
            font=_get_font(10),
        )
        style.configure(
            "Treeview.Heading",
            background=Theme.BG_CARD,
            foreground=Theme.FG_BLUE,
            font=_get_font(10, "bold"),
        )
        style.map(
            "Treeview",
            background=[("selected", Theme.FG_BLUE)],
        )

    # ══════════════════════════════════════════════════════════
    #  Widgets
    # ══════════════════════════════════════════════════════════
    def _create_widgets(self) -> None:
        # ── Header ───────────────────────────────────────────
        header = tk.Frame(self.window, bg=Theme.BG_MAIN)
        header.pack(fill="x", padx=20, pady=(15, 5))

        tk.Label(
            header,
            text="🤖 Smart AI Learning Center",
            font=_get_font(18, "bold"),
            fg=Theme.FG_BLUE,
            bg=Theme.BG_MAIN,
        ).pack(side="left")

        # وضعیت آخرین refresh
        self.status_label = tk.Label(
            header,
            text="",
            font=_get_font(9),
            fg=Theme.FG_MUTED,
            bg=Theme.BG_MAIN,
        )
        self.status_label.pack(side="right")

        # ── Notebook ─────────────────────────────────────────
        self.notebook = ttk.Notebook(self.window)
        self.notebook.pack(fill="both", expand=True, padx=15, pady=5)

        self.overview_tab     = self._make_tab("📊 Overview")
        self.rules_tab        = self._make_tab("🛡️ Active Rules")
        self.suggestions_tab  = self._make_tab("💡 AI Insights")
        self.symbols_tab      = self._make_tab("📉 Worst Symbols")
        self.opportunities_tab = self._make_tab("🎯 Opportunities & ML")
        self._build_opportunities_tab()

        # ── Buttons ──────────────────────────────────────────
        btn_frame = tk.Frame(self.window, bg=Theme.BG_MAIN)
        btn_frame.pack(pady=10)

        self._btn(
            btn_frame, "🔄 Refresh", self.refresh,
            Theme.FG_BLUE,
        ).pack(side="left", padx=8)

        self._btn(
            btn_frame, "🗑️ Cleanup Old Trades", self._cleanup,
            Theme.FG_YELLOW,
        ).pack(side="left", padx=8)

        self._btn(
            btn_frame, "✕ Close", self._on_close,
            Theme.FG_RED,
        ).pack(side="left", padx=8)

    def _build_opportunities_tab(self) -> None:
        toolbar = tk.Frame(self.opportunities_tab, bg=Theme.BG_TAB)
        toolbar.pack(fill="x", padx=12, pady=10)
        self._btn(
            toolbar, "🧠 Train Shadow Model", self._train_opportunity_model,
            Theme.FG_BLUE,
        ).pack(side="left", padx=4)
        self.opportunity_status = tk.Label(
            toolbar,
            text="Training accepts Paper, observed signals, vetted backtests, and verified closed exchange fills.",
            fg=Theme.FG_MUTED,
            bg=Theme.BG_TAB,
            font=_get_font(9),
        )
        self.opportunity_status.pack(side="left", padx=12)
        self.opportunities_content = tk.Frame(self.opportunities_tab, bg=Theme.BG_TAB)
        self.opportunities_content.pack(fill="both", expand=True, padx=10, pady=5)

    def _train_opportunity_model(self) -> None:
        if not self.opportunity_learning or self._training:
            return
        self._training = True
        self.opportunity_status.config(text="Training and validating on a chronological holdout…")
        def worker():
            try:
                result = self.opportunity_learning.train()
                self.window.after(0, lambda: self._finish_opportunity_training(result))
            except Exception as exc:
                logger.exception("Opportunity model training failed")
                self.window.after(0, lambda error=str(exc): self._finish_opportunity_training(
                    {"trained": False, "reason": error}
                ))
        threading.Thread(target=worker, daemon=True).start()

    def _finish_opportunity_training(self, result: Dict[str, Any]) -> None:
        self._training = False
        if result.get("trained"):
            baseline = result.get("majority_baseline_accuracy", 0) * 100
            accuracy = result.get("holdout_accuracy", 0) * 100
            source_metrics = result.get("source_metrics", {})
            source_status = " | ".join(
                f"{source}: {metrics.get('accuracy', 0) * 100:.0f}% ({metrics.get('samples', 0)} test)"
                for source, metrics in sorted(source_metrics.items())
            )
            status = (
                f"Shadow model trained: {result.get('samples')} samples | "
                f"holdout accuracy {accuracy:.1f}% vs baseline {baseline:.1f}%."
                + (f" By source: {source_status}." if source_status else "")
                + " It does not control live or paper entries."
            )
            self.opportunity_status.config(text=status, fg=Theme.FG_GREEN)
        else:
            reason = result.get("reason", "unknown")
            samples = result.get("samples", 0)
            self.opportunity_status.config(
                text=f"Not trained: {reason} (eligible samples: {samples}).",
                fg=Theme.FG_YELLOW,
            )
        self.refresh()

    def _make_tab(self, title: str) -> tk.Frame:
        frame = tk.Frame(self.notebook, bg=Theme.BG_TAB)
        self.notebook.add(frame, text=title)
        return frame

    @staticmethod
    def _btn(parent, text: str, cmd, bg: str) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg="white",
            font=_get_font(10, "bold"),
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        )

    # ══════════════════════════════════════════════════════════
    #  Refresh (در thread جداگانه)
    # ══════════════════════════════════════════════════════════
    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.status_label.config(text="⏳ Refreshing…")

        def _worker():
            try:
                # داده‌ها را در thread جداگانه بگیر
                stats    = self._safe_call(self.learner.get_statistics, {})
                rules    = self._safe_call(self.learner.get_rule_performance, [])
                failures = self._safe_call(self.learner.get_top_failure_reasons, [])
                symbols  = self._safe_call(self.learner.get_worst_symbols, [])
                opportunity_summary = self.opportunity_learning.get_summary() if self.opportunity_learning else {}
                recent_opportunities = self.opportunity_learning.get_recent_opportunities(30) if self.opportunity_learning else []

                # UI را در main thread آپدیت کن
                self.window.after(
                    0,
                    lambda: self._apply_data(stats, rules, failures, symbols,
                                             opportunity_summary, recent_opportunities),
                )
            except Exception as e:
                logger.error(f"Refresh worker error: {e}", exc_info=True)
                self.window.after(
                    0,
                    lambda: self.status_label.config(
                        text=f"❌ Error: {e}", fg=Theme.FG_RED
                    ),
                )
            finally:
                self._loading = False

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_data(
        self,
        stats:    Dict,
        rules:    List[Dict],
        failures: List,
        symbols:  List[Dict],
        opportunity_summary: Dict | None = None,
        recent_opportunities: List[Dict] | None = None,
    ) -> None:
        from datetime import datetime

        self._update_overview(stats)
        self._update_rules(rules)
        self._update_suggestions(stats, failures)
        self._update_symbols(symbols)
        self._update_opportunities(opportunity_summary or {}, recent_opportunities or [])

        now = datetime.now().strftime("%H:%M:%S")
        self.status_label.config(
            text=f"✅ Updated at {now}", fg=Theme.FG_GREEN
        )

    @staticmethod
    def _safe_call(func, default):
        """صدا زدن ایمن با مقدار پیش‌فرض در صورت خطا"""
        try:
            return func()
        except Exception as e:
            logger.error(f"Error calling {func.__name__}: {e}")
            return default

    def _update_opportunities(self, summary: Dict, recent: List[Dict]) -> None:
        if not hasattr(self, "opportunities_content"):
            return
        for widget in self.opportunities_content.winfo_children():
            widget.destroy()
        if not self.opportunity_learning:
            tk.Label(
                self.opportunities_content,
                text="Opportunity learning is not connected.",
                fg=Theme.FG_MUTED, bg=Theme.BG_TAB, font=_get_font(10),
            ).pack(anchor="w", padx=12, pady=12)
            return

        cards = [
            ("Observed signals", summary.get("signals", 0)),
            ("Paper samples", summary.get("paper", 0)),
            ("Verified real fills", summary.get("real_trades", 0)),
            ("Missed wins", summary.get("missed_wins", 0)),
            ("Missed losses", summary.get("missed_losses", 0)),
            ("Tracking", summary.get("tracking", 0)),
            ("Training samples", summary.get("training_samples", 0)),
        ]
        cards_frame = tk.Frame(self.opportunities_content, bg=Theme.BG_TAB)
        cards_frame.pack(fill="x", padx=6, pady=6)
        for title, value in cards:
            card = tk.Frame(cards_frame, bg=Theme.BG_CARD, padx=12, pady=8)
            card.pack(side="left", fill="x", expand=True, padx=4)
            tk.Label(card, text=str(value), fg=Theme.FG_BLUE, bg=Theme.BG_CARD,
                     font=_get_font(15, "bold")).pack()
            tk.Label(card, text=title, fg=Theme.FG_MUTED, bg=Theme.BG_CARD,
                     font=_get_font(8)).pack()

        note = (
            "Training sources: paper trades + executed/unexecuted directional signals + vetted backtests. "
            "Unexecuted signals are evaluated with conservative simulated exits. "
            "Verified real fills are imported separately and never double-count a linked signal. "
            "Source-balanced training and per-source holdout metrics are used. Model mode: shadow only."
        )
        tk.Label(
            self.opportunities_content, text=note, justify="left", wraplength=900,
            fg=Theme.FG_MUTED, bg=Theme.BG_TAB, font=_get_font(9),
        ).pack(anchor="w", padx=12, pady=5)

        model_accuracy = summary.get("holdout_accuracy")
        baseline = summary.get("majority_baseline_accuracy")
        if model_accuracy is not None and baseline is not None:
            validation = (
                f"Last model holdout: {model_accuracy * 100:.1f}% accuracy | "
                f"majority baseline: {baseline * 100:.1f}% | "
                f"{'above' if summary.get('beats_baseline') else 'not above'} baseline. "
                "Validation is historical, not a profit guarantee."
            )
            tk.Label(
                self.opportunities_content, text=validation, fg=Theme.FG_BLUE,
                bg=Theme.BG_TAB, font=_get_font(9, "bold"),
            ).pack(anchor="w", padx=12, pady=4)

        columns = ("symbol", "side", "signal", "execution", "reason", "status", "outcome", "net", "ml")
        tree = ttk.Treeview(self.opportunities_content, columns=columns, show="headings", height=12)
        headers = {
            "symbol": "Symbol", "side": "Side", "signal": "Signal",
            "execution": "Execution", "reason": "Why not executed",
            "status": "Status", "outcome": "Outcome", "net": "Net %",
            "ml": "Shadow ML %",
        }
        widths = {"symbol": 70, "side": 55, "signal": 90, "execution": 75,
                  "reason": 180, "status": 65, "outcome": 65, "net": 65, "ml": 80}
        for column in columns:
            tree.heading(column, text=headers[column])
            tree.column(column, width=widths[column], anchor="center")
        for item in recent:
            net = item.get("net_return_pct")
            tree.insert("", "end", values=(
                item.get("symbol", ""), item.get("side", ""),
                item.get("signal", ""), "Paper" if item.get("execution_status") == "paper" else "Unexecuted",
                item.get("status", ""), item.get("outcome") or "Pending",
                f"{float(net):+.2f}" if net is not None else "—",
                f"{float(item['shadow_probability']) * 100:.1f}" if item.get("shadow_probability") is not None else "—",
            ))
        tree.pack(fill="both", expand=True, padx=8, pady=8)

    # ══════════════════════════════════════════════════════════
    #  تب Overview
    # ══════════════════════════════════════════════════════════
    def _update_overview(self, stats: Dict) -> None:
        for w in self.overview_tab.winfo_children():
            w.destroy()

        # ── کارت‌های اصلی ────────────────────────────────────
        win_rate = stats.get("win_rate", 0)
        cards_data = [
            (
                "Total Trades",
                str(stats.get("total_trades", 0)),
                Theme.FG_WHITE,
                f"W:{stats.get('wins',0)} / L:{stats.get('losses',0)}",
            ),
            (
                "Win Rate",
                f"{win_rate}%",
                Theme.FG_GREEN if win_rate >= 50 else Theme.FG_RED,
                "Target: ≥ 50%",
            ),
            (
                "Active Rules",
                str(stats.get("active_rules", 0)),
                Theme.FG_BLUE,
                "Learned patterns",
            ),
            (
                "Losses Prevented",
                str(stats.get("total_saves", 0)),
                Theme.FG_YELLOW,
                "By AI rules",
            ),
        ]

        cards_row = tk.Frame(self.overview_tab, bg=Theme.BG_TAB)
        cards_row.pack(fill="x", padx=15, pady=15)

        for i, (title, val, color, sub) in enumerate(cards_data):
            card = StatCard(cards_row, title, val, color, sub)
            card.grid(row=0, column=i, padx=8, sticky="nsew")
            cards_row.columnconfigure(i, weight=1)

        # ── Long / Short Breakdown ────────────────────────────
        long_s  = stats.get("long_stats",  {})
        short_s = stats.get("short_stats", {})

        if long_s or short_s:
            sep = tk.Frame(
                self.overview_tab, bg=Theme.FG_BLUE, height=1
            )
            sep.pack(fill="x", padx=20, pady=5)

            breakdown = tk.Frame(self.overview_tab, bg=Theme.BG_TAB)
            breakdown.pack(fill="x", padx=15, pady=5)

            for side_label, side_data, color in [
                ("📈 LONG", long_s, Theme.FG_GREEN),
                ("📉 SHORT", short_s, Theme.FG_RED),
            ]:
                col = tk.Frame(breakdown, bg=Theme.BG_CARD, padx=10)
                col.pack(side="left", fill="both", expand=True, padx=8, pady=5)

                tk.Label(
                    col,
                    text=side_label,
                    fg=color,
                    bg=Theme.BG_CARD,
                    font=_get_font(12, "bold"),
                ).pack(pady=(10, 2))

                for key, label in [
                    ("total",    "Trades"),
                    ("wins",     "Wins"),
                    ("losses",   "Losses"),
                    ("win_rate", "Win Rate"),
                ]:
                    val = side_data.get(key, 0)
                    display = f"{val}%" if key == "win_rate" else str(val)
                    row_f = tk.Frame(col, bg=Theme.BG_CARD)
                    row_f.pack(fill="x", padx=5)
                    tk.Label(
                        row_f,
                        text=f"{label}:",
                        fg=Theme.FG_MUTED,
                        bg=Theme.BG_CARD,
                        font=_get_font(10),
                        width=10,
                        anchor="w",
                    ).pack(side="left")
                    tk.Label(
                        row_f,
                        text=display,
                        fg=Theme.FG_WHITE,
                        bg=Theme.BG_CARD,
                        font=_get_font(10, "bold"),
                    ).pack(side="left")

                tk.Label(col, text="", bg=Theme.BG_CARD).pack(pady=5)

        # ── Average PnL ──────────────────────────────────────
        pnl_frame = tk.Frame(self.overview_tab, bg=Theme.BG_TAB)
        pnl_frame.pack(fill="x", padx=15, pady=5)

        for label, key, color in [
            ("Avg Win", "avg_win_pct", Theme.FG_GREEN),
            ("Avg Loss", "avg_loss_pct", Theme.FG_RED),
            ("Avg Duration", "avg_duration_min", Theme.FG_BLUE),
        ]:
            val = stats.get(key, 0)
            suffix = " min" if "duration" in key else "%"
            pnl_card = StatCard(
                pnl_frame,
                label,
                f"{val:+.2f}{suffix}" if "duration" not in key else f"{val:.1f}{suffix}",
                color,
            )
            pnl_card.pack(side="left", fill="both", expand=True, padx=8)

    # ══════════════════════════════════════════════════════════
    #  تب Active Rules
    # ══════════════════════════════════════════════════════════
    def _update_rules(self, rules: List[Dict]) -> None:
        for w in self.rules_tab.winfo_children():
            w.destroy()

        # ── Toolbar ──────────────────────────────────────────
        toolbar = tk.Frame(self.rules_tab, bg=Theme.BG_TAB)
        toolbar.pack(fill="x", padx=15, pady=(10, 0))

        tk.Label(
            toolbar,
            text=f"Total active rules: {len(rules)}",
            fg=Theme.FG_MUTED,
            bg=Theme.BG_TAB,
            font=_get_font(10),
        ).pack(side="left")

        tk.Button(
            toolbar,
            text="🚫 Deactivate Selected",
            command=lambda: self._deactivate_selected(tree),
            bg=Theme.FG_RED,
            fg="white",
            font=_get_font(9),
            relief="flat",
            padx=8,
            cursor="hand2",
        ).pack(side="right")

        # ── Treeview + Scrollbar ──────────────────────────────
        tree_frame = tk.Frame(self.rules_tab, bg=Theme.BG_TAB)
        tree_frame.pack(fill="both", expand=True, padx=15, pady=8)

        cols = ("Type", "Direction", "Action", "Seen", "Triggers", "Saves", "Efficiency")
        tree = ttk.Treeview(
            tree_frame,
            columns=cols,
            show="headings",
            selectmode="browse",
        )

        # ستون‌ها
        col_widths = {
            "Type":       220,
            "Direction":   80,
            "Action":      70,
            "Seen":        60,
            "Triggers":    70,
            "Saves":       60,
            "Efficiency": 100,
        }
        for col in cols:
            tree.heading(col, text=col, anchor="w")
            tree.column(col, width=col_widths.get(col, 80), anchor="w")

        # رنگ‌بندی ردیف‌ها
        tree.tag_configure("block", background=Theme.ROW_BLOCK)
        tree.tag_configure("warn",  background=Theme.ROW_WARN)
        tree.tag_configure("even",  background=Theme.ROW_EVEN)

        # پر کردن داده
        for i, rule in enumerate(rules):
            action = rule.get("action", "warn")
            tag    = "block" if action == "block" else ("warn" if i % 2 else "even")

            eff = rule.get("efficiency", 0)
            eff_display = f"{eff:.1f}%" if eff > 0 else "—"

            tree.insert(
                "",
                "end",
                iid=rule.get("id", f"rule_{i}"),
                values=(
                    rule.get("type", "").replace("_", " ").title(),
                    rule.get("side", "both").upper(),
                    action.upper(),
                    rule.get("count", 0),
                    rule.get("triggers", 0),
                    rule.get("saves", 0),
                    eff_display,
                ),
                tags=(tag,),
            )

        # Scrollbar عمودی
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # ── Legend ───────────────────────────────────────────
        legend = tk.Frame(self.rules_tab, bg=Theme.BG_TAB)
        legend.pack(fill="x", padx=15, pady=(0, 8))

        for color, label in [
            (Theme.FG_RED,    "■ BLOCK rule"),
            (Theme.FG_YELLOW, "■ WARN rule"),
        ]:
            tk.Label(
                legend,
                text=label,
                fg=color,
                bg=Theme.BG_TAB,
                font=_get_font(9),
            ).pack(side="left", padx=10)

    def _deactivate_selected(self, tree: ttk.Treeview) -> None:
        selected = tree.selection()
        if not selected:
            messagebox.showinfo(
                "No selection",
                "Please select a rule to deactivate.",
                parent=self.window,
            )
            return

        rule_id = selected[0]
        if messagebox.askyesno(
            "Confirm",
            f"Deactivate rule '{rule_id}'?",
            parent=self.window,
        ):
            success = self.learner.deactivate_rule(rule_id)
            if success:
                tree.delete(rule_id)
                messagebox.showinfo(
                    "Done",
                    f"Rule '{rule_id}' deactivated.",
                    parent=self.window,
                )
            else:
                messagebox.showerror(
                    "Error",
                    f"Could not deactivate rule '{rule_id}'.",
                    parent=self.window,
                )

    # ══════════════════════════════════════════════════════════
    #  تب AI Insights
    # ══════════════════════════════════════════════════════════
    def _update_suggestions(
        self, stats: Dict, failures: List
    ) -> None:
        for w in self.suggestions_tab.winfo_children():
            w.destroy()

        scroll = ScrollableFrame(self.suggestions_tab)
        scroll.pack(fill="both", expand=True, padx=5, pady=5)
        inner = scroll.inner

        suggestions = self._generate_insights(stats, failures)

        if not suggestions:
            tk.Label(
                inner,
                text="💤 No insights yet. Need more trade data.",
                fg=Theme.FG_MUTED,
                bg=Theme.BG_TAB,
                font=_get_font(12),
            ).pack(pady=30)
            return

        for item in suggestions:
            self._insight_card(inner, item)

    def _generate_insights(
        self, stats: Dict, failures: List
    ) -> List[Dict]:
        """
        تولید insights از داده‌های واقعی learner.
        هر insight: {icon, title, message, color}
        """
        insights: List[Dict] = []

        win_rate = stats.get("win_rate", 0)
        total    = stats.get("total_trades", 0)
        saves    = stats.get("total_saves", 0)

        # ── Win Rate ─────────────────────────────────────────
        if total >= 5:
            if win_rate >= 60:
                insights.append({
                    "icon":    "🏆",
                    "title":   "Excellent Win Rate",
                    "message": f"Win rate is {win_rate}% — well above the 50% target.",
                    "color":   Theme.FG_GREEN,
                })
            elif win_rate >= 50:
                insights.append({
                    "icon":    "✅",
                    "title":   "Good Win Rate",
                    "message": f"Win rate is {win_rate}%. Keep it up!",
                    "color":   Theme.FG_GREEN,
                })
            else:
                insights.append({
                    "icon":    "⚠️",
                    "title":   "Win Rate Below Target",
                    "message": (
                        f"Win rate is {win_rate}% (target ≥ 50%). "
                        "Review recent losses for patterns."
                    ),
                    "color":   Theme.FG_RED,
                })

        # ── Long vs Short ────────────────────────────────────
        long_wr  = stats.get("long_stats",  {}).get("win_rate", None)
        short_wr = stats.get("short_stats", {}).get("win_rate", None)

        if long_wr is not None and short_wr is not None:
            if abs(long_wr - short_wr) > 20:
                better  = "LONG"  if long_wr  > short_wr  else "SHORT"
                worse   = "SHORT" if long_wr  > short_wr  else "LONG"
                better_wr = max(long_wr, short_wr)
                worse_wr  = min(long_wr, short_wr)
                insights.append({
                    "icon":    "📊",
                    "title":   f"Strong {better} Bias Detected",
                    "message": (
                        f"{better} trades win {better_wr:.0f}% vs "
                        f"{worse} {worse_wr:.0f}%. "
                        f"Consider reducing {worse} exposure."
                    ),
                    "color":   Theme.FG_YELLOW,
                })

        # ── Rule Effectiveness ───────────────────────────────
        if saves > 0 and total > 0:
            insights.append({
                "icon":    "🛡️",
                "title":   "AI Protection Active",
                "message": (
                    f"AI rules have blocked {saves} potentially losing "
                    f"trades out of {total} total."
                ),
                "color":   Theme.FG_BLUE,
            })

        # ── Top Failure Patterns ─────────────────────────────
        if failures:
            top_type, top_count = failures[0]
            readable = top_type.replace("_", " ").title()
            insights.append({
                "icon":    "🔴",
                "title":   "Most Common Failure",
                "message": (
                    f"'{readable}' caused losses {top_count} times. "
                    "A blocking rule should be active for this pattern."
                ),
                "color":   Theme.FG_RED,
            })

        # ── Average Loss ─────────────────────────────────────
        avg_loss = stats.get("avg_loss_pct", 0)
        if avg_loss < -3:
            insights.append({
                "icon":    "💸",
                "title":   "Large Average Loss",
                "message": (
                    f"Average loss is {avg_loss:.2f}%. "
                    "Consider tightening stop-loss levels."
                ),
                "color":   Theme.FG_RED,
            })

        # ── Not enough data ───────────────────────────────────
        if total < 5:
            insights.append({
                "icon":    "📈",
                "title":   "Keep Trading",
                "message": (
                    f"Only {total} closed trades recorded. "
                    "Need at least 5 for meaningful insights."
                ),
                "color":   Theme.FG_MUTED,
            })

        return insights

    def _insight_card(self, parent: tk.Widget, item: Dict) -> None:
        """یک کارت insight"""
        card = tk.Frame(parent, bg=Theme.BG_CARD, pady=2)
        card.pack(fill="x", padx=10, pady=6)

        # نوار رنگی سمت چپ
        accent = tk.Frame(card, bg=item["color"], width=4)
        accent.pack(side="left", fill="y")

        content = tk.Frame(card, bg=Theme.BG_CARD)
        content.pack(side="left", fill="both", expand=True, padx=12, pady=10)

        # عنوان
        tk.Label(
            content,
            text=f"{item['icon']}  {item['title']}",
            fg=item["color"],
            bg=Theme.BG_CARD,
            font=_get_font(11, "bold"),
            anchor="w",
        ).pack(fill="x")

        # متن
        tk.Label(
            content,
            text=item["message"],
            fg=Theme.FG_WHITE,
            bg=Theme.BG_CARD,
            font=_get_font(10),
            anchor="w",
            justify="left",
            wraplength=820,
        ).pack(fill="x", pady=(3, 0))

    # ══════════════════════════════════════════════════════════
    #  تب Worst Symbols
    # ══════════════════════════════════════════════════════════
    def _update_symbols(self, symbols: List[Dict]) -> None:
        for w in self.symbols_tab.winfo_children():
            w.destroy()

        tk.Label(
            self.symbols_tab,
            text="Symbols with highest loss rate (min 3 trades)",
            fg=Theme.FG_MUTED,
            bg=Theme.BG_TAB,
            font=_get_font(10),
        ).pack(anchor="w", padx=15, pady=(10, 5))

        tree_frame = tk.Frame(self.symbols_tab, bg=Theme.BG_TAB)
        tree_frame.pack(fill="both", expand=True, padx=15, pady=5)

        cols = ("Symbol", "Side", "Total", "Losses", "Loss Rate %", "Avg PnL %")
        tree = ttk.Treeview(
            tree_frame,
            columns=cols,
            show="headings",
        )

        for col in cols:
            tree.heading(col, text=col)
            tree.column(col, width=120, anchor="center")

        tree.tag_configure("high",   foreground=Theme.FG_RED)
        tree.tag_configure("medium", foreground=Theme.FG_YELLOW)
        tree.tag_configure("low",    foreground=Theme.FG_GREEN)

        for sym in symbols:
            loss_rate = sym.get("loss_rate", 0)
            tag = (
                "high"   if loss_rate >= 60
                else "medium" if loss_rate >= 40
                else "low"
            )
            tree.insert(
                "",
                "end",
                values=(
                    sym.get("symbol", "?"),
                    sym.get("side",   "?").upper(),
                    sym.get("total",  0),
                    sym.get("losses", 0),
                    f"{loss_rate:.1f}%",
                    f"{sym.get('avg_pnl', 0):+.2f}%",
                ),
                tags=(tag,),
            )

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    # ══════════════════════════════════════════════════════════
    #  Actions
    # ══════════════════════════════════════════════════════════
    def _cleanup(self) -> None:
        if messagebox.askyesno(
            "Cleanup",
            "Delete all closed trades older than 90 days?",
            parent=self.window,
        ):
            deleted = self.learner.cleanup_old_trades(days=90)
            messagebox.showinfo(
                "Done",
                f"Removed {deleted} old trade records.",
                parent=self.window,
            )
            self.refresh()

    def _on_close(self) -> None:
        # FIX v2.1: Unbind any remaining global mousewheel events before destroying
        try:
            self.window.unbind_all("<MouseWheel>")
        except Exception:
            pass
        self.window.destroy()