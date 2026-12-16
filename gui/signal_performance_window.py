# source/gui/signal_performance_window.py
from __future__ import annotations

import csv
import logging
import threading
import os
import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, ttk, scrolledtext
import pandas as pd

from gui.gui_helpers import center_window
from gui.ui_theme import Theme, Styles
from core.utils import safe_float

# Fallback for APPDATA_DIR
try:
    from core.config import APPDATA_DIR
except ImportError:
    APPDATA_DIR = os.path.join(os.path.expanduser("~"), "crypto_scanner_data")
    os.makedirs(APPDATA_DIR, exist_ok=True)

try:
    from backtesting.backtest import BacktestConfig, Backtester
    _HAS_BACKTEST = True
except ImportError:
    _HAS_BACKTEST = False

logger = logging.getLogger(__name__)
T = Theme

# ─────────────────────────────────────────────────────────────────────────────
# Table column constants
# ─────────────────────────────────────────────────────────────────────────────
_LIVE_COLS = (
    "Symbol", "Status", "Signal", "Entry",
    "Exit / Cur", "PnL %", "PnL $", "Reason", "Entry Time"
)
_LIVE_WIDTHS = {
    "Symbol": 80, "Status": 70, "Signal": 100, "Entry": 90,
    "Exit / Cur": 90, "PnL %": 70, "PnL $": 75, "Reason": 90, "Entry Time": 140,
}

_SCENARIOS: Dict[str, Dict[str, Any]] = {
    "🛠️ Custom (Enter your own data)": {
        "capital": "1000", "size": "50", "sl": "3",
        "tp": "6", "strategy": "composite", "trend": "Neutral", "trailing": False,
    },
    "🌟 Scenario 1: Swing Trade (1:3 R/R)": {
        "capital": "2000", "size": "100", "sl": "5",
        "tp": "15", "strategy": "composite", "trend": "Bullish", "trailing": True,
    },
    "⚡ Scenario 2: Quick Scalp (High Freq)": {
        "capital": "500", "size": "50", "sl": "2",
        "tp": "4", "strategy": "advanced", "trend": "Neutral", "trailing": True,
    },
    "📈 Scenario 3: Trend Hunter (Hold)": {
        "capital": "5000", "size": "200", "sl": "10",
        "tp": "30", "strategy": "composite", "trend": "Bullish", "trailing": True,
    },
}

_TRADE_COLS = ("#", "Time", "Type", "Entry", "Exit", "Size ($)", "P&L ($)", "P&L %")
_COL_WIDTHS = {
    "#": 45, "Time": 145, "Type": 65, "Entry": 95,
    "Exit": 95, "Size ($)": 85, "P&L ($)": 95, "P&L %": 80,
}

def _safe_pnl(value: Any) -> Optional[float]:
    if value is None: return None
    try: return float(value)
    except (TypeError, ValueError): return None

def _fmt_price(value: Any, decimals: int = 4) -> str:
    if value is None: return "—"
    try: return f"${float(value):.{decimals}f}"
    except (TypeError, ValueError): return "—"

def _fmt_pnl(value: Any) -> str:
    pnl = _safe_pnl(value)
    if pnl is None: return "—"
    return f"{pnl:+.2f}%"

def _fmt_dollar(value: Any) -> str:
    val = _safe_pnl(value)
    if val is None: return "—"
    return f"${val:+.2f}"

def _safe_stat(stats: Dict[str, Any], key: str, default: float = 0.0) -> float:
    val = stats.get(key, default)
    return _safe_pnl(val) if _safe_pnl(val) is not None else default

# ─────────────────────────────────────────────────────────────────────────────
# Main window
# ─────────────────────────────────────────────────────────────────────────────

class SignalPerformanceWindow(tk.Toplevel):
    PAPER_SETTINGS_FILE = os.path.join(APPDATA_DIR, "paper_trade_settings.json")

    def __init__(self, parent: tk.Widget, main_app: Any) -> None:
        super().__init__(parent)

        self.main_app = main_app
        self.tracker = getattr(main_app, "signal_tracker", None)

        self.title("📊 Smart Trading Center: Paper, Backtest & Real Bot")
        self.resizable(True, True)
        self.minsize(1050, 750)
        center_window(self, 1050, 750)
        self.transient(parent)
        self.grab_set()

        self.configure(bg=T.BG_APP)
        style = ttk.Style(self)
        Styles.apply(style)

        saved = self._load_paper_settings()

        self.paper_size_var      = tk.StringVar(value=str(saved.get("size", 100)))
        self.paper_sl_var        = tk.StringVar(value=str(saved.get("sl", 3.0)))
        self.paper_tp_var        = tk.StringVar(value=str(saved.get("tp", 15.0)))
        self.paper_max_open_var  = tk.StringVar(value=str(saved.get("max_open", 10)))
        self.paper_capital_var   = tk.StringVar(value=str(saved.get("capital", 1000)))

        self.capital_var  = tk.StringVar(value="1000")
        self.size_var     = tk.StringVar(value="50")
        self.strategy_var = tk.StringVar(value="composite")
        self.trend_var    = tk.StringVar(value="Neutral")
        self.sl_var       = tk.StringVar(value="3")
        self.tp_var       = tk.StringVar(value="15")
        self.trailing_var = tk.BooleanVar(value=True)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=T.PAD_LG, pady=T.PAD_LG)

        self.tab_live = tk.Frame(self.notebook, bg=T.BG_APP)
        self.tab_hist = tk.Frame(self.notebook, bg=T.BG_APP)
        self.tab_bot  = tk.Frame(self.notebook, bg=T.BG_APP)

        self.notebook.add(self.tab_live, text=" 🟢 1. Paper Trading (Virtual) ")
        self.notebook.add(self.tab_hist, text=" ⏪ 2. Historical Backtest ")
        self.notebook.add(self.tab_bot,  text=" 🚀 3. Real Auto-Trader (Live) ")
        self.notebook.select(0)

        self._sort_state: Dict[str, bool] = {}
        self._live_rows: List[Dict[str, Any]] = []
        self._last_hist_trades: List[Dict[str, Any]] = []

        self._build_live_tab()
        self._build_hist_tab()
        self._build_real_bot_tab()

        if self.tracker:
            self._update_tracker_params()
            self.load_live_data()

        self._update_bot_status_loop()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _load_paper_settings(self) -> dict:
        if os.path.exists(self.PAPER_SETTINGS_FILE):
            try:
                with open(self.PAPER_SETTINGS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error("Failed to load paper trade settings: %s", e)
        return {}

    def _save_paper_settings(self):
        settings = {
            "size": self.paper_size_var.get(),
            "tp": self.paper_tp_var.get(),
            "sl": self.paper_sl_var.get(),
            "max_open": self.paper_max_open_var.get(),
            "capital": self.paper_capital_var.get(),
        }
        try:
            os.makedirs(os.path.dirname(self.PAPER_SETTINGS_FILE), exist_ok=True)
            with open(self.PAPER_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2)
        except Exception as e:
            logger.error("Failed to save paper trade settings: %s", e)

    def _on_close(self):
        self._save_paper_settings()
        self.destroy()

    def _apply_and_save(self):
        self._save_paper_settings()
        self._update_tracker_params()
        self.load_live_data()

    def _update_tracker_params(self):
        if not self.tracker: return
        try:
            size = float(self.paper_size_var.get())
            tp   = float(self.paper_tp_var.get())
            sl   = float(self.paper_sl_var.get())
            max_open = int(self.paper_max_open_var.get())
            capital = float(self.paper_capital_var.get())
        except (ValueError, TypeError):
            logger.warning("Invalid paper trade settings, using defaults.")
            return

        self.tracker.set_paper_trade_params(size=size, tp=tp, sl=sl, capital=capital, max_open=max_open)

        if hasattr(self.tracker, "db_path"):
            config_dir = os.path.dirname(self.tracker.db_path)
        else:
            config_dir = os.path.join(APPDATA_DIR, "data")
        config_path = os.path.join(config_dir, "bot_config.json")

        try:
            if os.path.exists(config_path):
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            else:
                cfg = {}

            # Update only the trading-related keys
            cfg["fixed_position_quote"] = size
            cfg["position_size"] = size
            cfg["take_profit_percent"] = tp
            cfg["take_profit_pct"] = tp
            cfg["stop_loss_percent"] = sl
            cfg["stop_loss_pct"] = sl
            cfg["account_balance"] = capital
            cfg["max_open_positions"] = max_open
            cfg["max_open_trades"] = max_open

            # FIX: Preserve critical configurations to avoid reverting optimizations
            cfg.setdefault("strategy", "composite")
            cfg.setdefault("spot_mode", True)
            cfg.setdefault("enable_auto_trading", True)
            cfg.setdefault("risk_per_trade_pct", 2.0)
            cfg.setdefault("risk_per_trade", 2.0)
            cfg.setdefault("position_size_mode", "risk_percent")
            cfg.setdefault("trailing_stop_enabled", True)
            cfg.setdefault("trailing_activation_pct", 3.0)
            cfg.setdefault("trailing_distance_pct", 1.5)
            cfg.setdefault("reverse_signal_exit_enabled", True)
            cfg.setdefault("confirmation_enabled", True)
            cfg.setdefault("confirmation_pct", 0.5)
            cfg.setdefault("confirmation_max_minutes", 45)
            cfg.setdefault("invalidation_pct", 1.5)
            cfg.setdefault("max_chase_pct", 1.0)
            cfg.setdefault("min_volume_24h", 100000)
            cfg.setdefault("min_market_cap", 10000000)
            cfg.setdefault("min_quality", 0.65)
            cfg.setdefault("blocked_risk_levels", ["High", "Extreme"])
            cfg.setdefault("trading_pairs", ["BTCUSDT", "ETHUSDT", "XRPUSDT"])

            os.makedirs(config_dir, exist_ok=True)
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=4)
            logger.info("✅ Paper settings saved to %s", config_path)
        except Exception as e:
            logger.error("Failed to update bot_config.json: %s", e)

    def _get_bot_config(self) -> Dict[str, Any]:
        if self.tracker and hasattr(self.tracker, "db_path"):
            cfg_path = os.path.join(os.path.dirname(self.tracker.db_path), "bot_config.json")
        else:
            cfg_path = os.path.join(APPDATA_DIR, "bot_config.json")
        try:
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as fh:
                    return json.load(fh)
        except Exception as exc:
            logger.error(f"Error reading bot_config.json: {exc}")
        return {}

    # =========================================================================
    # TAB 1: PAPER TRADING
    # =========================================================================
    def _build_live_tab(self) -> None:
        main = tk.Frame(self.tab_live, bg=T.BG_APP, padx=T.PAD_MD, pady=T.PAD_MD)
        main.pack(fill="both", expand=True)

        settings_bar = tk.Frame(main, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        settings_bar.pack(fill="x", pady=(0, T.PAD_MD))

        tk.Label(settings_bar, text="⚙️ Paper Trade Settings:", font=T.font(size=T.FONT_SM, weight="bold"), bg=T.BG_PANEL, fg=T.TEXT_PRIMARY).pack(side="left", padx=T.PAD_MD, pady=T.PAD_MD)

        for label, var, width in (
            ("Size ($):",        self.paper_size_var, 8),
            ("Take Profit (%):", self.paper_tp_var,   8),
            ("Stop Loss (%):",   self.paper_sl_var,   8),
            ("Max Open:",        self.paper_max_open_var, 5),
            ("Capital ($):",     self.paper_capital_var, 10),
        ):
            tk.Label(settings_bar, text=label, bg=T.BG_PANEL, fg=T.TEXT_SECONDARY).pack(side="left", padx=(T.PAD_MD, 2))
            ttk.Entry(settings_bar, textvariable=var, width=width).pack(side="left")

        tk.Button(settings_bar, text="Apply All", font=T.font(size=T.FONT_XS, weight="bold"), bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY, relief="flat", cursor="hand2", padx=T.PAD_SM, pady=2, command=self._apply_and_save).pack(side="left", padx=T.PAD_LG)

        card = tk.Frame(main, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        card.pack(fill="x", pady=(0, T.PAD_MD))
        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=T.PAD_2XL, pady=T.PAD_MD)

        def _stat(label: str, attr: str, color: str) -> None:
            f = tk.Frame(inner, bg=T.BG_PANEL)
            f.pack(side="left", padx=T.PAD_XL)
            tk.Label(f, text=label, font=T.font(size=T.FONT_XS), bg=T.BG_PANEL, fg=T.TEXT_MUTED).pack(anchor="w")
            lbl = tk.Label(f, text="—", font=T.font(size=T.FONT_LG, weight="bold"), bg=T.BG_PANEL, fg=color)
            lbl.pack(anchor="w")
            setattr(self, attr, lbl)

        _stat("💰 Equity",         "_lbl_equity",       T.SUCCESS_DARK)
        _stat("📈 Net P&L",        "_lbl_net_pnl",      T.PRIMARY)
        _stat("📊 Return %",       "_lbl_return_pct",   T.INFO)
        _stat("🏆 Win Rate",      "_lbl_win_rate",    T.SUCCESS_DARK)
        _stat("📊 Avg PnL %",     "_lbl_avg_pnl",     T.PRIMARY)
        _stat("✅ Closed",        "_lbl_total_closed", T.TEXT_PRIMARY)
        _stat("🔓 Open",          "_lbl_open",        T.INFO)

        bar = tk.Frame(main, bg=T.BG_APP)
        bar.pack(fill="x", pady=(0, T.PAD_SM))

        tk.Button(bar, text="🔄 Refresh Data", font=T.font(size=T.FONT_SM, weight="bold"), bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY, relief="flat", cursor="hand2", padx=T.PAD_LG, pady=T.PAD_SM, command=self.load_live_data).pack(side="left", padx=(0, T.PAD_SM))
        tk.Button(bar, text="📤 Export CSV", font=T.font(size=T.FONT_SM), bg=T.SUCCESS, fg=T.TEXT_ON_PRIMARY, relief="flat", cursor="hand2", padx=T.PAD_LG, pady=T.PAD_SM, command=self._export_live_csv).pack(side="left")
        tk.Button(bar, text="🗑️ Clear DB", font=T.font(size=T.FONT_SM), bg=T.DANGER, fg=T.TEXT_ON_PRIMARY, relief="flat", cursor="hand2", padx=T.PAD_LG, pady=T.PAD_SM, command=self._clear_live_db).pack(side="left", padx=(T.PAD_SM, 0))

        tk.Label(bar, text="Filter:", bg=T.BG_APP, fg=T.TEXT_SECONDARY).pack(side="left", padx=(T.PAD_LG, T.PAD_SM))

        self._filter_var = tk.StringVar(value="All")
        filter_cb = ttk.Combobox(bar, textvariable=self._filter_var, values=["All", "open", "closed"], state="readonly", width=9)
        filter_cb.pack(side="left")
        filter_cb.bind("<<ComboboxSelected>>", lambda _: self._refresh_live_tree())

        frame = tk.Frame(main, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        frame.pack(fill="both", expand=True)

        self.live_tree = ttk.Treeview(frame, columns=_LIVE_COLS, show="headings", style="Treeview")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.live_tree.yview)
        self.live_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.live_tree.pack(fill="both", expand=True, padx=T.PAD_SM, pady=T.PAD_SM)

        for col in _LIVE_COLS:
            self.live_tree.heading(col, text=col, command=lambda c=col: self._sort_live_by(c))
            self.live_tree.column(col, width=_LIVE_WIDTHS.get(col, 100), anchor="w" if col in {"Symbol", "Signal", "Entry Time"} else "center")

        self.live_tree.tag_configure("profit", foreground=T.SUCCESS_DARK, background=T.SUCCESS_BG)
        self.live_tree.tag_configure("loss",   foreground=T.DANGER_DARK,  background=T.DANGER_BG)
        self.live_tree.tag_configure("open",   foreground=T.INFO,          background=T.INFO_BG)

    def load_live_data(self) -> None:
        if not self.tracker: return
        try:
            data_df   = getattr(self.main_app, "data_df", None)
            custom_tp = safe_float(self.paper_tp_var.get())
            custom_sl = safe_float(self.paper_sl_var.get())

            raw_rows: List[Dict[str, Any]] = self.tracker.get_enriched_trades(current_data=data_df, custom_tp=custom_tp, custom_sl=custom_sl) or []

            self._live_rows = []
            for row in raw_rows:
                if not isinstance(row, dict): continue
                row["_pnl"]   = _safe_pnl(row.get("_pnl"))
                row["_entry"] = _safe_pnl(row.get("_entry"))
                row["_dp"]    = _safe_pnl(row.get("_dp"))
                row["_pnl_amount"] = _safe_pnl(row.get("_pnl_amount"))
                self._live_rows.append(row)

            stats: Dict[str, Any] = self.tracker.get_summary_stats() or {}
            win_rate  = _safe_stat(stats, "win_rate")
            avg_pnl   = _safe_stat(stats, "avg_pnl")
            total_cls = int(_safe_stat(stats, "total_trades"))

            open_count = sum(1 for r in self._live_rows if isinstance(r.get("status"), str) and r["status"] == "open")

            try: initial_cap = float(self.paper_capital_var.get())
            except (ValueError, TypeError): initial_cap = 1000.0

            total_pnl_amount = 0.0
            for r in self._live_rows:
                pnl_amt = r.get("_pnl_amount")
                if pnl_amt is not None: total_pnl_amount += pnl_amt

            current_equity = initial_cap + total_pnl_amount
            return_pct = (total_pnl_amount / initial_cap * 100.0) if initial_cap > 0 else 0.0

            net_color = T.SUCCESS_DARK if total_pnl_amount >= 0 else T.DANGER_DARK
            self._lbl_equity.config(text=f"${current_equity:,.2f}", fg=net_color)
            self._lbl_net_pnl.config(text=f"${total_pnl_amount:+,.2f}", fg=net_color)
            self._lbl_return_pct.config(text=f"{return_pct:+.2f}%", fg=net_color)
            self._lbl_win_rate.config(text=f"{win_rate:.2f}%")
            self._lbl_avg_pnl.config(text=f"{avg_pnl:.2f}%")
            self._lbl_total_closed.config(text=str(total_cls))
            self._lbl_open.config(text=str(open_count))

            self._refresh_live_tree()

        except Exception as exc:
            logger.error(f"Error loading live data in UI: {exc}", exc_info=True)

    def _refresh_live_tree(self) -> None:
        self.live_tree.delete(*self.live_tree.get_children())
        fv = self._filter_var.get()
        rows = [r for r in self._live_rows if fv == "All" or r.get("status") == fv]

        for r in rows:
            pnl    = r.get("_pnl")
            pnl_amt = r.get("_pnl_amount")
            status = r.get("status", "")
            if status == "open": tag = "open"
            elif pnl is not None and pnl >= 0: tag = "profit"
            else: tag = "loss"
            vals = (
                r.get("symbol", ""),
                status.upper(),
                r.get("entry_signal", ""),
                _fmt_price(r.get("_entry")),
                _fmt_price(r.get("_dp")),
                _fmt_pnl(pnl),
                _fmt_dollar(pnl_amt),
                r.get("exit_reason") or "—",
                r.get("entry_time") or "",
            )
            self.live_tree.insert("", "end", values=vals, tags=(tag,))

    def _sort_live_by(self, col: str) -> None:
        asc = not self._sort_state.get(col, False)
        self._sort_state[col] = asc
        key_map = {
            "Symbol": lambda r: str(r.get("symbol") or ""),
            "Status": lambda r: str(r.get("status") or ""),
            "PnL %":  lambda r: float(r.get("_pnl") or 0.0),
            "PnL $":  lambda r: float(r.get("_pnl_amount") or 0.0),
        }
        self._live_rows.sort(key=key_map.get(col, lambda r: ""), reverse=not asc)
        self._refresh_live_tree()

    def _export_live_csv(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"live_trades_{datetime.now():%Y%m%d}.csv", parent=self)
        if not path: return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(_LIVE_COLS)
                for child in self.live_tree.get_children():
                    w.writerow(self.live_tree.item(child)["values"])
            messagebox.showinfo("Export", "Saved successfully.", parent=self)
        except Exception as exc:
            logger.error(f"CSV export failed: {exc}")
            messagebox.showerror("Export Error", str(exc), parent=self)

    def _clear_live_db(self) -> None:
        if not self.tracker: return
        if not callable(getattr(self.tracker, "clear_all_trades", None)):
            messagebox.showerror("Feature Missing", "The 'clear_all_trades' method is missing from SignalTracker.", parent=self)
            return
        if not messagebox.askyesno("Clear Database", "Delete ALL paper trades history?\n\nThis cannot be undone.", parent=self): return
        if self.tracker.clear_all_trades():
            self.load_live_data()
            messagebox.showinfo("Success", "Paper trading database cleared.", parent=self)
        else:
            messagebox.showerror("Error", "Failed to clear the database.", parent=self)

    # =========================================================================
    # TAB 2: HISTORICAL BACKTEST
    # =========================================================================
    def _build_hist_tab(self) -> None:
        main = tk.Frame(self.tab_hist, bg=T.BG_APP, padx=T.PAD_MD, pady=T.PAD_MD)
        main.pack(fill="both", expand=True)

        bar = tk.Frame(main, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        bar.pack(fill="x", pady=(0, T.PAD_MD))

        tk.Label(bar, text="🎯 Preset Scenario:", font=T.font(size=T.FONT_SM, weight="bold"), bg=T.BG_PANEL, fg=T.TEXT_PRIMARY).pack(side="left", padx=T.PAD_MD, pady=T.PAD_MD)

        scen_cb = ttk.Combobox(bar, values=list(_SCENARIOS.keys()), state="readonly", width=48)
        scen_cb.pack(side="left")
        scen_cb.current(0)
        scen_cb.bind("<<ComboboxSelected>>", lambda _: self._apply_scenario(scen_cb.get()))

        card = tk.Frame(main, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        card.pack(fill="x", pady=(0, T.PAD_MD))

        grid = tk.Frame(card, bg=T.BG_PANEL)
        grid.pack(fill="x", padx=T.PAD_XL, pady=T.PAD_MD)

        def _entry(row, col, label, var):
            tk.Label(grid, text=label, bg=T.BG_PANEL, fg=T.TEXT_SECONDARY).grid(row=row, column=col * 2, sticky="w", pady=5, padx=(20 if col else 0, 5))
            ttk.Entry(grid, textvariable=var, width=12).grid(row=row, column=col * 2 + 1, sticky="w")

        def _combo(row, col, label, var, vals):
            tk.Label(grid, text=label, bg=T.BG_PANEL, fg=T.TEXT_SECONDARY).grid(row=row, column=col * 2, sticky="w", pady=5, padx=(20 if col else 0, 5))
            ttk.Combobox(grid, textvariable=var, values=vals, state="readonly", width=11).grid(row=row, column=col * 2 + 1, sticky="w")

        _entry(0, 0, "Capital ($):", self.capital_var)
        _entry(0, 1, "Trade Size ($):", self.size_var)
        _combo(1, 0, "Strategy:", self.strategy_var, ["basic", "advanced", "composite"])
        _combo(1, 1, "Market Trend:", self.trend_var, ["Bullish", "Bearish", "Neutral"])
        _entry(2, 0, "Stop Loss (%):", self.sl_var)
        _entry(2, 1, "Take Profit (%):", self.tp_var)

        tk.Checkbutton(grid, text="Trailing Stop", variable=self.trailing_var, bg=T.BG_PANEL, fg=T.TEXT_PRIMARY, selectcolor=T.PRIMARY_GHOST).grid(row=3, column=0, sticky="w", pady=10)

        act = tk.Frame(main, bg=T.BG_APP)
        act.pack(fill="x", pady=(0, T.PAD_MD))

        self.run_btn = tk.Button(act, text="🚀 Run Backtest", font=T.font(weight="bold"), bg=T.PRIMARY, fg="white", cursor="hand2", padx=20, pady=5, bd=0, command=self.start_backtest)
        self.run_btn.pack(side="left", padx=(0, T.PAD_MD))

        tk.Button(act, text="📤 Export Results", font=T.font(size=T.FONT_SM), bg=T.SUCCESS, fg="white", cursor="hand2", padx=T.PAD_LG, pady=5, bd=0, command=self._export_hist_csv).pack(side="left")

        pane = tk.PanedWindow(main, orient=tk.HORIZONTAL, sashwidth=6)
        pane.pack(fill="both", expand=True)

        tf = tk.Frame(pane, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        pane.add(tf, width=580)

        self.hist_tree = ttk.Treeview(tf, columns=_TRADE_COLS, show="headings", style="Treeview")
        vsb2 = ttk.Scrollbar(tf, orient="vertical", command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=vsb2.set)
        vsb2.pack(side="right", fill="y")
        self.hist_tree.pack(fill="both", expand=True)

        for col in _TRADE_COLS:
            self.hist_tree.heading(col, text=col)
            self.hist_tree.column(col, width=_COL_WIDTHS.get(col, 90), anchor="center")
        self.hist_tree.tag_configure("profit", foreground=T.SUCCESS_DARK, background=T.SUCCESS_BG)
        self.hist_tree.tag_configure("loss",   foreground=T.DANGER_DARK,  background=T.DANGER_BG)

        cf = tk.Frame(pane, bg="#0A1628")
        pane.add(cf, width=440)

        self.console = scrolledtext.ScrolledText(cf, bg="#0A1628", fg=T.PRIMARY_LIGHT, font=("Consolas", 9))
        self.console.pack(fill="both", expand=True)
        self.console.tag_config("info", foreground=T.PRIMARY_LIGHT)
        self.console.tag_config("header", foreground=T.PRIMARY, font=("Consolas", 10, "bold"))
        self.console.tag_config("error", foreground=T.DANGER_DARK)
        self.console.tag_config("warn", foreground="#FFA500")
        self._log("Ready to run historical backtest.\nSelect parameters and click Run.\n", "info")

    def _apply_scenario(self, scen: str) -> None:
        data = _SCENARIOS.get(scen)
        if data:
            self.capital_var.set(data["capital"])
            self.size_var.set(data["size"])
            self.sl_var.set(data["sl"])
            self.tp_var.set(data["tp"])
            self.strategy_var.set(data["strategy"])
            self.trend_var.set(data["trend"])
            self.trailing_var.set(data["trailing"])

    def _log(self, text: str, tag: str = "") -> None:
        self.console.config(state="normal")
        self.console.insert(tk.END, text, tag)
        self.console.see(tk.END)
        self.console.config(state="disabled")

    def start_backtest(self) -> None:
        try:
            df = getattr(self.main_app, "data_df", None)
            if df is None or df.empty:
                messagebox.showerror("Error", "No market data loaded in the main scanner yet.", parent=self)
                return
            params = {
                "capital":  float(self.capital_var.get()),
                "size":     float(self.size_var.get()),
                "sl":       float(self.sl_var.get()),
                "tp":       float(self.tp_var.get()),
                "strategy": self.strategy_var.get(),
                "trend":    self.trend_var.get(),
                "trailing": self.trailing_var.get(),
            }
        except ValueError as exc:
            messagebox.showerror("Error", f"Invalid numeric parameters:\n{exc}", parent=self)
            return
        self.run_btn.config(state="disabled", text="⏳ Running…")
        self.console.config(state="normal")
        self.console.delete(1.0, tk.END)
        self.console.config(state="disabled")
        self.hist_tree.delete(*self.hist_tree.get_children())
        self._log("Starting historical simulation...\n", "info")
        threading.Thread(target=self._run_hist_worker, args=(df, params), daemon=True).start()

    def _run_hist_worker(self, df: pd.DataFrame, params: Dict[str, Any]) -> None:
        import time
        time.sleep(0.3)
        try:
            if not _HAS_BACKTEST:
                self._run_mock_backtest(df, params)
            else:
                cfg = BacktestConfig(
                    initial_capital=params["capital"],
                    trade_size_usd=params["size"],
                    stop_loss_pct=params["sl"],
                    take_profit_pct=params["tp"],
                    strategy=params["strategy"],
                    market_condition=params["trend"],
                    trailing_stop=params["trailing"],
                )
                res = Backtester(cfg).run(df, "ALL")
                self._last_hist_trades = res.trades
                wr  = _safe_pnl(getattr(res, "win_rate",   0)) or 0.0
                pnl = _safe_pnl(getattr(res, "total_pnl_usd", 0)) or 0.0
                self.after(0, lambda: self._log(f"Win Rate : {wr:.2f}%\nNet PnL  : ${pnl:.2f}\n\n", "header"))
                for idx, t in enumerate(res.trades, 1):
                    t_pnl = _safe_pnl(t.get("pnl_usd")) or 0.0
                    tg    = "profit" if t_pnl >= 0 else "loss"
                    self.after(0, lambda i=idx, tr=t, tg_=tg: self.hist_tree.insert(
                        "", "end",
                        values=(
                            i, tr.get("time", ""), tr.get("type", ""),
                            _fmt_price(tr.get("entry")), _fmt_price(tr.get("exit")),
                            f"{_safe_pnl(tr.get('size')) or 0:.2f}",
                            f"{_safe_pnl(tr.get('pnl_usd')) or 0:.2f}",
                            _fmt_pnl(tr.get("pnl_pct")),
                        ),
                        tags=(tg_,),
                    ))
        except Exception as exc:
            logger.error(f"Backtest worker error: {exc}", exc_info=True)
            self.after(0, lambda: self._log(f"Error: {exc}\n", "error"))
        finally:
            if self.winfo_exists():
                self.after(0, lambda: self.run_btn.config(state="normal", text="🚀 Run Backtest"))

    def _run_mock_backtest(self, df: pd.DataFrame, params: Dict[str, Any]) -> None:
        self.after(0, lambda: self._log("⚠️  Simulation Mode — backtest engine not found.\n", "warn"))
        import random
        random.seed(42)
        total_pnl = 0.0
        self._last_hist_trades = []
        for i in range(15):
            pnl_pct = random.uniform(-params["sl"] / 100, params["tp"] / 100)
            pnl_usd = params["size"] * pnl_pct
            total_pnl += pnl_usd
            trade = {
                "time":    f"Day {i + 1}",
                "type":    "LONG",
                "entry":   100.0,
                "exit":    100.0 * (1 + pnl_pct),
                "size":    params["size"],
                "pnl_usd": pnl_usd,
                "pnl_pct": pnl_pct * 100,
            }
            self._last_hist_trades.append(trade)
            tg = "profit" if pnl_usd >= 0 else "loss"
            self.after(0, lambda idx=i, t=trade, tag=tg: self.hist_tree.insert(
                "", "end",
                values=(
                    idx + 1, t["time"], t["type"],
                    _fmt_price(t["entry"]), _fmt_price(t["exit"]),
                    f"{t['size']:.2f}", f"{t['pnl_usd']:.2f}", _fmt_pnl(t["pnl_pct"]),
                ),
                tags=(tag,),
            ))
        self.after(0, lambda: self._log(f"\nSimulation Done.\nTotal P&L : ${total_pnl:.2f}\n", "header"))

    def _export_hist_csv(self) -> None:
        if not self._last_hist_trades:
            messagebox.showwarning("No Data", "Run a backtest first.", parent=self)
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"backtest_{datetime.now():%Y%m%d_%H%M}.csv", parent=self)
        if not path: return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(_TRADE_COLS)
                for child in self.hist_tree.get_children():
                    w.writerow(self.hist_tree.item(child)["values"])
            messagebox.showinfo("Export", "Saved successfully.", parent=self)
        except Exception as exc:
            logger.error(f"Hist CSV export failed: {exc}")
            messagebox.showerror("Export Error", str(exc), parent=self)

    # =========================================================================
    # TAB 3: REAL AUTO-TRADER
    # =========================================================================
    def _build_real_bot_tab(self) -> None:
        main = tk.Frame(self.tab_bot, bg=T.BG_APP, padx=T.PAD_2XL, pady=T.PAD_2XL)
        main.pack(fill="both", expand=True)

        warn = tk.Frame(main, bg=T.DANGER_BG, highlightthickness=1, highlightbackground=T.DANGER_DARK)
        warn.pack(fill="x", pady=(0, T.PAD_2XL))
        tk.Label(warn,
                 text=("⚠️  WARNING: This section executes REAL trades on your exchange account using actual funds.\n"
                       "Make sure you are satisfied with your Paper Trading and Backtest results before starting."),
                 font=T.font(size=T.FONT_MD, weight="bold"),
                 bg=T.DANGER_BG, fg=T.DANGER_DARK, pady=T.PAD_MD).pack()

        content = tk.Frame(main, bg=T.BG_APP)
        content.pack(fill="both", expand=True)

        col_left  = tk.Frame(content, bg=T.BG_APP)
        col_right = tk.Frame(content, bg=T.BG_APP)
        col_left.pack(side="left",  fill="both", expand=True, padx=(0, T.PAD_MD))
        col_right.pack(side="right", fill="both", expand=True, padx=(T.PAD_MD, 0))

        cfg_frame = tk.Frame(col_left, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        cfg_frame.pack(fill="x", pady=(0, T.PAD_LG))

        tk.Label(cfg_frame, text="⚙️ Current Bot Configuration",
                 font=T.font(size=T.FONT_MD, weight="bold"),
                 bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
                 padx=T.PAD_MD, pady=T.PAD_SM).pack(fill="x")

        cfg = self._get_bot_config()
        inner_cfg = tk.Frame(cfg_frame, bg=T.BG_PANEL, padx=T.PAD_LG, pady=T.PAD_LG)
        inner_cfg.pack(fill="x")

        def _cfg_row(label: str, val: str) -> None:
            r = tk.Frame(inner_cfg, bg=T.BG_PANEL)
            r.pack(fill="x", pady=2)
            tk.Label(r, text=label, font=T.font(size=T.FONT_SM), bg=T.BG_PANEL, fg=T.TEXT_SECONDARY, width=20, anchor="w").pack(side="left")
            tk.Label(r, text=val, font=T.font(size=T.FONT_SM, weight="bold"), bg=T.BG_PANEL, fg=T.TEXT_PRIMARY).pack(side="left")

        exchange = str(cfg.get("exchange", "Not Set")).upper()
        _cfg_row("Exchange:", f"{exchange} {'(Simulated)' if exchange == 'SIMULATOR' else '(Real)'}")
        _cfg_row("Risk Per Trade:", f"{cfg.get('risk_per_trade_pct', cfg.get('risk_per_trade', 2.0))}%")
        _cfg_row("Take Profit (TP):", f"{cfg.get('take_profit_pct', 15.0)}%")
        _cfg_row("Stop Loss (SL):", f"{cfg.get('stop_loss_pct', 3.0)}%")
        _cfg_row("Max Open Positions:", str(cfg.get("max_open_positions", 10)))

        tk.Button(inner_cfg, text="Edit Settings...", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_PRIMARY, relief="flat", cursor="hand2", command=self._open_full_bot_panel).pack(anchor="w", pady=(T.PAD_MD, 0))

        stat_frame = tk.Frame(col_right, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        stat_frame.pack(fill="x", pady=(0, T.PAD_LG))

        tk.Label(stat_frame, text="📡 Real Bot Engine Status",
                 font=T.font(size=T.FONT_MD, weight="bold"),
                 bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
                 padx=T.PAD_MD, pady=T.PAD_SM).pack(fill="x")

        self.real_bot_status_lbl = tk.Label(stat_frame, text="Checking status...", font=T.font(size=T.FONT_XL, weight="bold"), bg=T.BG_PANEL, fg=T.TEXT_MUTED, pady=T.PAD_XL)
        self.real_bot_status_lbl.pack()

        ctrl = tk.Frame(col_right, bg=T.BG_APP)
        ctrl.pack(fill="x")

        self.btn_start_real = tk.Button(ctrl, text="▶  START REAL BOT", font=T.font(size=T.FONT_LG, weight="bold"), bg=T.SUCCESS, fg="white", cursor="hand2", padx=T.PAD_2XL, pady=T.PAD_MD, bd=0, command=self._start_real_bot)
        self.btn_start_real.pack(side="left", expand=True, fill="x", padx=(0, T.PAD_SM))
        self.btn_stop_real = tk.Button(ctrl, text="⏹  STOP BOT", font=T.font(size=T.FONT_LG, weight="bold"), bg=T.DANGER, fg="white", cursor="hand2", padx=T.PAD_2XL, pady=T.PAD_MD, bd=0, command=self._stop_real_bot)
        self.btn_stop_real.pack(side="left", expand=True, fill="x", padx=(T.PAD_SM, 0))

        tk.Label(col_left, text="To view live orders, history and detailed PnL\nopen the Full Bot Dashboard.", justify="left", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).pack(anchor="w", pady=(T.PAD_XL, T.PAD_SM))

        tk.Button(col_left, text="⚙️  Open Full Real-Bot Dashboard", font=T.font(size=T.FONT_MD, weight="bold"), bg=T.PRIMARY, fg="white", cursor="hand2", padx=T.PAD_XL, pady=T.PAD_MD, bd=0, command=self._open_full_bot_panel).pack(anchor="w")

    def _open_full_bot_panel(self) -> None:
        if self.main_app:
            self.main_app.open_bot_panel()

    def _start_real_bot(self) -> None:
        if not self.main_app: return
        if not self.main_app._has_bot_access():
            self.main_app._show_bot_locked()
            return
        if not messagebox.askyesno("Start Real Bot", "Are you sure you want to START the Real Auto-Trader?\n\nIt will start buying/selling on your exchange automatically.", parent=self): return
        try:
            self.main_app._ensure_bot()
            bot = self.main_app.trading_bot
            if bot and not getattr(bot, "running", False):
                bot.start()
                messagebox.showinfo("Started", "✅ Real Trading Bot has been successfully STARTED.", parent=self)
        except Exception as exc:
            logger.error(f"Could not start bot: {exc}", exc_info=True)
            messagebox.showerror("Error", f"Could not start bot:\n{exc}", parent=self)

    def _stop_real_bot(self) -> None:
        if not self.main_app: return
        bot = getattr(self.main_app, "trading_bot", None)
        if not bot: return
        if not messagebox.askyesno("Stop Bot", "Are you sure you want to STOP the trading bot?", parent=self): return
        try:
            bot.stop()
            messagebox.showinfo("Stopped", "⏹ Trading Bot stopped.", parent=self)
        except Exception as exc:
            logger.error(f"Could not stop bot: {exc}", exc_info=True)
            messagebox.showerror("Error", f"Could not stop bot:\n{exc}", parent=self)

    def _update_bot_status_loop(self) -> None:
        if not self.winfo_exists(): return
        bot = getattr(self.main_app, "trading_bot", None) if self.main_app else None
        is_running = bool(bot and getattr(bot, "running", False))
        if is_running:
            self.real_bot_status_lbl.config(text="🟢 RUNNING (Live)", fg=T.SUCCESS_DARK)
            self.btn_start_real.config(state="disabled", bg=T.BG_PANEL)
            self.btn_stop_real.config(state="normal",   bg=T.DANGER)
        else:
            self.real_bot_status_lbl.config(text="🔴 STOPPED", fg=T.DANGER_DARK)
            self.btn_start_real.config(state="normal",   bg=T.SUCCESS)
            self.btn_stop_real.config(state="disabled",  bg=T.BG_PANEL)
        self.after(2000, self._update_bot_status_loop)

if __name__ == "__main__":
    pass