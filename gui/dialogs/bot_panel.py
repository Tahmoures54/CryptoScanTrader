# source/gui/dialogs/bot_panel.py
"""
TradingBotPanel — Bot Multi-Instance Fixed Edition (Spot-Only)

Changes vs previous:
  - _attach_bot() از TradingBot.get_instance() استفاده می‌کند (نه TradingBot() مستقیم)
  - start_bot() / stop_bot() به‌درستی با Singleton کار می‌کنند
  - _on_close() ربات را نمی‌کشد — فقط UI را می‌بندد
  - _execute_bot_trade() از open_trade_from_signal() استفاده می‌کند
  - stop_loss_pct / take_profit_pct در _save() به درستی نوشته می‌شوند
  - _recent_trades برای جلوگیری از Duplicate Trade در Auto-Mode حفظ شده
"""
from __future__ import annotations

import csv
import json
import logging
import math
import threading
import time
from datetime import datetime
from functools import lru_cache
from tkinter import filedialog, messagebox, scrolledtext, simpledialog
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING
import tkinter as tk
from tkinter import ttk

from gui.dialogs.base_dialog import BaseDialog
from gui.gui_helpers import LoadingOverlay, ToolTip, center_window, ConfirmDialog
from gui.ui_theme import Theme, Styles
from gui_safety_policy import live_trading_block_reason
from trading.bot_config import BotConfig, load_config, save_config

if TYPE_CHECKING:
    from gui.gui_main import CryptoScannerApp
    from trading.trader import TradingBot

logger = logging.getLogger(__name__)
T = Theme


# ══════════════════════════════════════════════════════════════
# Helper Widgets
# ══════════════════════════════════════════════════════════════

class AutocompleteCombobox(ttk.Combobox):
    def set_completion_list(self, choices: List[str]) -> None:
        self._choices = sorted(str(c) for c in choices)
        self["values"] = self._choices
        self.bind("<KeyRelease>", self._on_key)

    def _on_key(self, _event=None) -> None:
        typed = self.get().lower()
        if not typed:
            self["values"] = getattr(self, "_choices", [])
            return
        filtered = [c for c in getattr(self, "_choices", []) if typed in c.lower()]
        self["values"] = filtered or getattr(self, "_choices", [])


def _make_tree(
    parent: tk.Widget,
    columns: Tuple[str, ...],
    widths: List[int],
    height: int = 10,
) -> ttk.Treeview:
    frame = tk.Frame(parent, bg=T.BG_PANEL)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(
        frame, columns=columns, show="headings",
        style="Treeview", height=height,
    )
    vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    for col, w in zip(columns, widths):
        anchor = "w" if col in ("Symbol", "Time", "Metric") else "center"
        tree.heading(col, text=col)
        tree.column(col, width=w, anchor=anchor, stretch=tk.NO)
    return tree


def _primary_btn(
    parent: tk.Widget,
    text: str,
    command: Any,
    bg: str = T.PRIMARY,
    padx: int = T.PAD_LG,
    pady: int = T.PAD_SM,
) -> tk.Button:
    return tk.Button(
        parent,
        text=text,
        font=T.font(size=T.FONT_SM, weight="bold"),
        bg=bg,
        fg=T.TEXT_ON_PRIMARY,
        activebackground=T.PRIMARY_DARK,
        activeforeground=T.TEXT_ON_PRIMARY,
        relief="flat",
        cursor="hand2",
        padx=padx,
        pady=pady,
        bd=0,
        command=command,
    )


def _validate_risk_params(
    risk_pct: float,
    max_pos: int,
    sl_pct: float,
    tp_pct: float,
) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    if not (0.1 <= risk_pct <= 10.0):
        errors.append(f"Risk per trade {risk_pct:.2f}% must be 0.1–10%.")
    elif risk_pct > 3.0:
        warnings.append(f"Risk {risk_pct:.2f}% is aggressive (recommended ≤ 3%).")
    if not (1 <= int(max_pos) <= 20):
        errors.append("Max positions must be between 1 and 20.")
    if sl_pct <= 0:
        errors.append("Stop loss must be > 0%.")
    if tp_pct <= 0:
        errors.append("Take profit must be > 0%.")
    return errors, warnings


@lru_cache(maxsize=1)
def _get_ccxt_exchanges() -> List[str]:
    ids: set = {"simulator"}
    try:
        import ccxt
        ids.update(x.lower() for x in getattr(ccxt, "exchanges", []) if x)
    except Exception:
        pass
    return sorted(ids)


# ══════════════════════════════════════════════════════════════
# Main Panel
# ══════════════════════════════════════════════════════════════

class TradingBotPanel:

    STATUS_UPDATE_MS    = 2_500
    AUTO_TRADE_CHECK_MS = 10_000

    def __init__(self, parent: tk.Widget, app: "CryptoScannerApp"):
        self.parent = parent
        self.app    = app
        self.dlg:   Optional[tk.Toplevel] = None

        self._config_path: str = getattr(app, "_bot_config_path", "bot_config.json")

        if not self._check_access():
            return

        self.dlg = tk.Toplevel(parent)
        self.dlg.title("🦅 SmartEagle Bot — Spot Only")
        self.dlg.configure(bg=T.BG_APP)
        self.dlg.transient(parent)
        self.dlg.grab_set()
        self.dlg.resizable(True, True)
        self.dlg.minsize(900, 650)
        center_window(self.dlg, 1150, 860)

        self.bot: Optional["TradingBot"] = None

        self.config: BotConfig = self._load_cfg()
        self._update_job:     Optional[str] = None
        self._auto_trade_job: Optional[str] = None
        self.auto_trade_enabled = False
        self._backtest_running  = False
        self._bt_overlay: Optional[LoadingOverlay] = None
        self._log_lock   = threading.Lock()
        self._log_queue: List[Tuple[str, str]] = []
        self._recent_trades: Dict[str, float] = {}
        self._quote_lock = threading.Lock()
        self._quote_refresh_in_progress = False
        self._quote_cache: Dict[str, float] = {}
        self._quote_cache_updated_at = 0.0

        self._apply_styles()
        self._build_ui()

        self._attach_bot()

        self.refresh_signals()
        self._schedule_update()
        self.dlg.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── Access Check ──────────────────────────────────────────────────
    def _has_current_access(self) -> bool:
        """Re-read the local entitlement before every new bot-entry action."""
        try:
            return bool(self.app._has_bot_access())
        except Exception:
            logger.exception("Could not revalidate bot entitlement.")
            return False

    def _check_access(self) -> bool:
        try:
            if not self.app._has_bot_access():
                days = getattr(self.app, "_bot_trial_days_left", lambda: 0)()
                msg = (
                    f"Bot Trial: {days} days remaining.\nUpgrade to Premium for unlimited access."
                    if days else
                    "Trading Bot is available on Premium plans.\nUpgrade to access the bot."
                )
                messagebox.showinfo("Bot Locked", msg, parent=self.parent)
                self.app.open_premium_window()
                return False
        except Exception as e:
            logger.error("_check_access error: %s", e)
            return False
        return True

    # ── Config ────────────────────────────────────────────────────────
    def _load_cfg(self) -> BotConfig:
        try:
            return load_config(self._config_path)
        except Exception:
            return BotConfig()

    def _save_cfg(self) -> None:
        try:
            save_config(self.config, self._config_path)
        except Exception as e:
            logger.error("_save_cfg failed: %s", e)

    def _apply_styles(self) -> None:
        style = ttk.Style(self.dlg)
        Styles.apply(style)

    # ══════════════════════════════════════════════════════════════════
    # FIX: _attach_bot — از Singleton استفاده می‌کند، نه TradingBot() مستقیم
    # ══════════════════════════════════════════════════════════════════
    def _attach_bot(self) -> None:
        existing = getattr(self.app, "trading_bot", None)
        if existing is not None:
            self.bot = existing
            logger.info("BotPanel: attached to existing bot instance.")
            return

        exchange_name = getattr(self.config, "exchange", "").strip().lower()
        api_key       = getattr(self.config, "api_key", "").strip()
        api_secret    = getattr(self.config, "api_secret", "").strip()
        has_keys      = bool(api_key and api_secret)

        if exchange_name and exchange_name != "simulator" and not has_keys:
            logger.warning(
                "No API keys found for %s. Forcing 'simulator' mode.", exchange_name
            )
            self.config.exchange = "simulator"
        elif not exchange_name:
            self.config.exchange = "simulator"

        try:
            from trading.trader import TradingBot

            # FIX: get_instance() — نه TradingBot() مستقیم
            self.bot = TradingBot.get_instance(
                config=self.config,
                learner=getattr(self.app, "learner", None),
                auto_start=False,
            )
            # ثبت در app تا بقیه هم دسترسی داشته باشند
            self.app.trading_bot = self.bot
            logger.info("BotPanel: new spot-only bot instance created via Singleton.")

        except Exception as exc:
            logger.error("BotPanel._attach_bot failed: %s", exc)
            self.bot = None

    # ══════════════════════════════════════════════════════════════════
    # UI Build
    # ══════════════════════════════════════════════════════════════════
    def _build_ui(self) -> None:
        self._build_top_bar()
        self._nb = ttk.Notebook(self.dlg)
        self._nb.pack(fill="both", expand=True, padx=T.PAD_LG, pady=T.PAD_MD)
        self._build_status_tab()
        self._build_open_trades_tab()
        self._build_history_tab()
        self._build_backtest_tab()
        self._build_signals_tab()
        self._build_status_bar()

    def _build_top_bar(self) -> None:
        bar = tk.Frame(self.dlg, bg=T.PRIMARY, height=T.HEADER_HEIGHT)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Label(
            bar, text="🦅  SmartEagle Spot Trading Bot",
            font=T.font(size=T.FONT_LG, weight="bold"),
            bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY,
        ).pack(side="left", padx=T.PAD_2XL)

        for text, bg, fg, cmd in [
            ("⚙️ Settings", T.WARNING, T.TEXT_PRIMARY,    self.open_bot_settings),
            ("🛑 E-Stop",    T.DANGER,  T.TEXT_ON_PRIMARY, self.emergency_stop_bot),
            ("↻ Resume",    T.WARNING, T.TEXT_PRIMARY,    self.resume_bot_entries),
            ("⏹ Stop",      T.DANGER,  T.TEXT_ON_PRIMARY, self.stop_bot),
            ("▶ Start",     T.SUCCESS, T.TEXT_ON_PRIMARY, self.start_bot),
        ]:
            btn = tk.Button(
                bar, text=text,
                font=T.font(size=T.FONT_SM, weight="bold"),
                bg=bg, fg=fg,
                activebackground=T.PRIMARY_DARK,
                activeforeground=T.TEXT_ON_PRIMARY,
                relief="flat", cursor="hand2",
                padx=T.PAD_LG, pady=T.PAD_SM, bd=0, command=cmd,
            )
            btn.pack(side="right", padx=T.PAD_SM, pady=T.PAD_MD)
            if text == "▶ Start":
                self._start_btn = btn
                if live_trading_block_reason(self.config.exchange, getattr(self.config, "testnet", False)):
                    btn.config(state="disabled", text="🔒 Binance Testnet Required")
            elif text == "⏹ Stop":
                self._stop_btn = btn
                self._stop_btn.config(state="disabled")
            elif text == "🛑 E-Stop":
                self._emergency_btn = btn
            elif text == "↻ Resume":
                self._resume_btn = btn
                self._resume_btn.config(state="disabled")

    def _build_status_tab(self) -> None:
        tab = tk.Frame(self._nb, bg=T.BG_APP)
        self._nb.add(tab, text="📊 Status")
        cards_frame = tk.Frame(tab, bg=T.BG_APP)
        cards_frame.pack(fill="x", padx=T.PAD_MD, pady=T.PAD_MD)

        self._metric_labels: Dict[str, tk.Label] = {}
        for label, init_value, color in [
            ("Balance",   "0.00 USDT", T.PRIMARY),
            ("Open P&L",  "0.00 USDT", T.SUCCESS_DARK),
            ("Positions", "0 / 5",     T.INFO),
            ("Win Rate",  "0%",        T.WARNING),
        ]:
            card = tk.Frame(
                cards_frame, bg=T.BG_PANEL,
                highlightthickness=1, highlightbackground=T.BORDER,
            )
            card.pack(side="left", expand=True, fill="both", padx=T.PAD_SM)
            tk.Label(
                card, text=label,
                font=T.font(size=T.FONT_XS), bg=T.BG_PANEL, fg=T.TEXT_MUTED,
            ).pack(pady=(T.PAD_SM, 0))
            lbl = tk.Label(
                card, text=init_value,
                font=T.font(size=T.FONT_XL, weight="bold"),
                bg=T.BG_PANEL, fg=color,
            )
            lbl.pack(pady=(0, T.PAD_SM))
            self._metric_labels[label] = lbl

        recovery_bar = tk.Frame(tab, bg=T.BG_APP)
        recovery_bar.pack(fill="x", padx=T.PAD_MD, pady=(0, T.PAD_SM))
        self._recovery_btn = _primary_btn(
            recovery_bar,
            "🛡 Inspect Exchange Recovery",
            self.inspect_recovery,
            bg=T.WARNING,
        )
        self._recovery_btn.pack(side="left")
        self._recovery_btn.config(state="disabled")
        self._recovery_monitor_btn = _primary_btn(
            recovery_bar,
            "🔌 Connect Recovery Monitor",
            self.start_recovery_monitor,
            bg=T.WARNING,
        )
        self._recovery_monitor_btn.pack(side="left", padx=(T.PAD_SM, 0))
        self._recovery_monitor_btn.config(state="disabled")

        log_frame = tk.Frame(
            tab, bg="#0A1628",
            highlightthickness=1, highlightbackground=T.PRIMARY,
        )
        log_frame.pack(fill="both", expand=True, padx=T.PAD_MD, pady=(0, T.PAD_MD))
        tk.Label(
            log_frame, text="📋  Bot Log",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg="#0D1F3C", fg=T.PRIMARY_LIGHT,
            anchor="w", padx=T.PAD_MD, pady=T.PAD_SM,
        ).pack(fill="x")
        self._log_text = scrolledtext.ScrolledText(
            log_frame, height=10, wrap=tk.WORD,
            font=T.font(size=T.FONT_SM, family=T.FONT_FAMILY_MONO),
            state="disabled", bg="#0A1628", fg=T.PRIMARY_LIGHT,
            insertbackground=T.PRIMARY_LIGHT, borderwidth=0,
        )
        self._log_text.pack(fill="both", expand=True, padx=2, pady=2)
        for tag, fg in [
            ("info",    T.PRIMARY_LIGHT),
            ("success", T.SUCCESS),
            ("warning", T.WARNING),
            ("error",   T.DANGER),
        ]:
            self._log_text.tag_config(tag, foreground=fg)

    def _build_open_trades_tab(self) -> None:
        tab = tk.Frame(self._nb, bg=T.BG_APP)
        self._nb.add(tab, text="📈 Open Trades")
        self._open_tree = _make_tree(
            tab,
            ("Symbol", "Side", "Entry", "Current", "P&L", "SL", "TP", "Age"),
            [90, 65, 90, 90, 85, 65, 65, 70],
            height=12,
        )
        btn_bar = tk.Frame(tab, bg=T.BG_APP)
        btn_bar.pack(pady=T.PAD_MD)
        _primary_btn(btn_bar, "❌ Close Selected", self._close_selected, bg=T.DANGER).pack(side="left", padx=T.PAD_SM)
        _primary_btn(btn_bar, "⚠ Close All",       self._close_all,     bg=T.DANGER).pack(side="left", padx=T.PAD_SM)

    def _build_history_tab(self) -> None:
        tab = tk.Frame(self._nb, bg=T.BG_APP)
        self._nb.add(tab, text="📜 History")
        self._history_tree = _make_tree(
            tab,
            ("Time", "Symbol", "Side", "Entry", "Exit", "P&L", "ROI %"),
            [130, 85, 65, 90, 90, 85, 75],
            height=14,
        )
        self._history_tree.tag_configure("profit",  background=T.SUCCESS_BG, foreground=T.SUCCESS_DARK)
        self._history_tree.tag_configure("loss",    background=T.DANGER_BG,  foreground=T.DANGER_DARK)
        self._history_tree.tag_configure("neutral", background=T.BG_ROW_ALT, foreground=T.TEXT_SECONDARY)
        btn_bar = tk.Frame(tab, bg=T.BG_APP)
        btn_bar.pack(pady=T.PAD_MD)
        _primary_btn(btn_bar, "💾 Export CSV",   self._export_history, bg=T.SUCCESS).pack(side="left", padx=T.PAD_SM)
        _primary_btn(btn_bar, "🗑 Clear History", self._clear_history,  bg=T.DANGER).pack(side="left", padx=T.PAD_SM)

    def _build_backtest_tab(self) -> None:
        tab = tk.Frame(self._nb, bg=T.BG_APP)
        self._nb.add(tab, text="🔬 Quick Backtest")
        params_card = tk.Frame(
            tab, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        params_card.pack(fill="x", padx=T.PAD_MD, pady=T.PAD_MD)
        inner = tk.Frame(params_card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=T.PAD_XL, pady=T.PAD_MD)
        self._bt_vars: Dict[str, Any] = {}
        tk.Label(inner, text="Strategy:", font=T.font(size=T.FONT_SM), bg=T.BG_PANEL, fg=T.TEXT_SECONDARY).grid(row=0, column=0, sticky="w", padx=T.PAD_SM)
        self._bt_vars["strategy"] = tk.StringVar(value="RSI")
        ttk.Combobox(inner, textvariable=self._bt_vars["strategy"], values=["RSI", "MACD", "BB", "Composite"], state="readonly", width=12).grid(row=0, column=1, sticky="w", padx=T.PAD_SM)
        tk.Label(inner, text="Period (days):", font=T.font(size=T.FONT_SM), bg=T.BG_PANEL, fg=T.TEXT_SECONDARY).grid(row=0, column=2, sticky="w", padx=(T.PAD_LG, T.PAD_SM))
        self._bt_vars["period"] = tk.StringVar(value="90")
        ttk.Entry(inner, textvariable=self._bt_vars["period"], width=8).grid(row=0, column=3, sticky="w", padx=T.PAD_SM)
        _primary_btn(inner, "▶ Run Backtest",        self._run_backtest,            bg=T.PRIMARY).grid(row=0, column=4, padx=T.PAD_XL)
        _primary_btn(inner, "📊 Advanced Backtester", self._open_advanced_backtester, bg=T.INFO).grid(row=0, column=5, padx=T.PAD_SM)
        tk.Label(tab, text="📊 Results", font=T.font(size=T.FONT_SM, weight="bold"), bg=T.BG_APP, fg=T.PRIMARY).pack(anchor="w", padx=T.PAD_LG, pady=(T.PAD_SM, 0))
        self._bt_vars["results_tree"] = _make_tree(tab, ("Metric", "Value", "Details"), [160, 160, 320], height=8)

    def _build_signals_tab(self) -> None:
        tab = tk.Frame(self._nb, bg=T.BG_APP)
        self._nb.add(tab, text="📡 Signals")
        toggle_bar = tk.Frame(tab, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        toggle_bar.pack(fill="x", padx=T.PAD_MD, pady=T.PAD_MD)
        inner = tk.Frame(toggle_bar, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=T.PAD_XL, pady=T.PAD_SM)
        self._auto_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            inner, text="🤖  Enable Auto-Trade (Long only)",
            variable=self._auto_var, command=self._toggle_auto_trade,
            font=T.font(size=T.FONT_MD, weight="bold"),
            bg=T.BG_PANEL, fg=T.TEXT_PRIMARY,
            selectcolor=T.PRIMARY_GHOST, activebackground=T.BG_PANEL,
            cursor="hand2",
        ).pack(side="left")
        self._auto_status_lbl = tk.Label(
            inner, text="(Disabled)",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_PANEL, fg=T.TEXT_MUTED,
        )
        self._auto_status_lbl.pack(side="left", padx=T.PAD_MD)
        self._signals_tree = _make_tree(
            tab,
            ("Time", "Symbol", "Signal", "Risk", "Price", "Status"),
            [130, 90, 90, 70, 90, 90],
            height=14,
        )
        self._signals_tree.tag_configure("buy",  background=T.SUCCESS_BG, foreground=T.SUCCESS_DARK)
        self._signals_tree.tag_configure("sell", background=T.DANGER_BG,  foreground=T.DANGER_DARK)
        btn_bar = tk.Frame(tab, bg=T.BG_APP)
        btn_bar.pack(pady=T.PAD_MD)
        _primary_btn(btn_bar, "🗑 Clear",          self.clear_signals, bg=T.DANGER).pack(side="left", padx=T.PAD_SM)
        _primary_btn(btn_bar, "📤 Trade Selected", self._manual_trade, bg=T.PRIMARY).pack(side="left", padx=T.PAD_SM)

    def _build_status_bar(self) -> None:
        self._status_bar = tk.Label(
            self.dlg, text="🔴  Bot: Stopped",
            anchor="w", bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY,
            font=T.font(size=T.FONT_SM), padx=T.PAD_XL,
        )
        self._status_bar.pack(side="bottom", fill="x")

    # ══════════════════════════════════════════════════════════════════
    # FIX: start_bot / stop_bot — کار با Singleton
    # ══════════════════════════════════════════════════════════════════
    def start_bot(self) -> None:
        if not self._has_current_access():
            self._set_running_ui(False)
            messagebox.showinfo(
                "Bot Access Expired",
                "Your Bot trial or Premium access is no longer active. "
                "Existing positions are not stopped by this access check.",
                parent=self.dlg,
            )
            return
        block_reason = live_trading_block_reason(self.config.exchange, getattr(self.config, "testnet", False))
        if block_reason:
            messagebox.showwarning("Live Trading Disabled", block_reason, parent=self.dlg)
            self._set_running_ui(False)
            return
        if not self.bot:
            self._attach_bot()
        if not self.bot:
            messagebox.showerror("Bot Error", "Could not initialize bot.", parent=self.dlg)
            return
        try:
            if not self.bot.running:
                self.bot.start()
            self._update_status()
            self.log(f"✅ Bot started (Spot). Mode: {self.config.exchange.upper()}", "success")
        except Exception as exc:
            messagebox.showerror("Start Error", str(exc), parent=self.dlg)

    def stop_bot(self) -> None:
        if not self.bot:
            return
        try:
            if self.bot.running:
                self.bot.stop()
            self._update_status()
            self.log("⏹ Bot stopped.", "warning")
        except Exception as exc:
            messagebox.showerror("Stop Error", str(exc), parent=self.dlg)

    def emergency_stop_bot(self) -> None:
        if not self.bot:
            self._attach_bot()
        if not self.bot:
            messagebox.showerror("Bot Error", "Could not initialize bot.", parent=self.dlg)
            return
        if not messagebox.askyesno(
            "Emergency Stop",
            "Disable all new entries and cancel pending confirmation entries? "
            "Existing positions will remain monitored for stop-loss and take-profit exits.",
            parent=self.dlg,
        ):
            return
        try:
            self.bot.emergency_stop_trading("operator")
            self._update_status()
            self.log("🛑 Emergency stop active. New entries disabled; open positions remain managed.", "warning")
        except Exception as exc:
            messagebox.showerror("Emergency Stop Error", str(exc), parent=self.dlg)

    def resume_bot_entries(self) -> None:
        if not self.bot:
            return
        if not messagebox.askyesno(
            "Resume Entries",
            "Re-enable new entries? This will not clear any unresolved exchange-recovery lock.",
            parent=self.dlg,
        ):
            return
        try:
            self.bot.reset_emergency_stop()
            self._update_status()
            self.log("▶ New entries re-enabled.", "success")
        except Exception as exc:
            messagebox.showerror("Resume Error", str(exc), parent=self.dlg)

    def _set_running_ui(self, running: bool) -> None:
        if running:
            self._start_btn.config(state="disabled")
            self._stop_btn.config(state="normal")
            self._status_bar.config(text="🟢  Bot: Running", bg=T.SUCCESS_DARK)
            return

        block_reason = live_trading_block_reason(self.config.exchange, getattr(self.config, "testnet", False))
        if block_reason:
            self._start_btn.config(state="disabled", text="🔒 Binance Testnet Required")
            self._status_bar.config(
                text="🔒 Production orders disabled; use Binance Spot Testnet or Simulator",
                bg=T.WARNING,
            )
        else:
            self._start_btn.config(state="normal", text="▶ Start")
            self._status_bar.config(text="🔴  Bot: Stopped", bg=T.PRIMARY)
        self._stop_btn.config(state="disabled")

    # ══════════════════════════════════════════════════════════════════
    # Periodic Update
    # ══════════════════════════════════════════════════════════════════
    def _schedule_update(self) -> None:
        if not self._dlg_alive():
            return
        self._update_status()
        self._update_open_trades()
        self._refresh_open_trade_quotes()
        self._update_history()
        self._flush_log_queue()

        # _update_status() is the single source of truth for the status bar
        # and start/stop/recovery controls. Do not overwrite safety states here.
        self._update_job = self.dlg.after(self.STATUS_UPDATE_MS, self._schedule_update)

    def start_recovery_monitor(self) -> None:
        if not self.bot:
            self._attach_bot()
        if not self.bot:
            messagebox.showerror("Recovery Monitor", "Could not initialize the trading bot.", parent=self.dlg)
            return
        if not messagebox.askyesno(
            "Connect Recovery Monitor",
            "Connect the authenticated Binance Spot User Data Stream in monitor-only mode? "
            "This does not submit, cancel, or modify orders and does not unlock trading.",
            parent=self.dlg,
        ):
            return
        self._recovery_monitor_btn.config(state="disabled", text="Connecting…")

        def worker() -> None:
            try:
                self.bot.start_recovery_monitor()
                error = None
            except Exception as exc:
                error = str(exc)

            def finish() -> None:
                if not self._dlg_alive():
                    return
                self._recovery_monitor_btn.config(
                    state="normal", text="🔌 Connect Recovery Monitor"
                )
                if error:
                    messagebox.showerror("Recovery Monitor Error", error, parent=self.dlg)
                else:
                    self.log(
                        "Authenticated recovery monitor started. Trading remains blocked until a fresh REST inspection and explicit operator acknowledgement.",
                        "warning",
                    )
                    self._update_status()

            self.app._post_to_ui(finish)

        threading.Thread(target=worker, daemon=True, name="RecoveryMonitorStart").start()

    def inspect_recovery(self) -> None:
        if not self.bot:
            return
        if not getattr(self.bot, "recovery_required", False):
            messagebox.showinfo(
                "Recovery",
                "No unresolved local trading state is currently flagged.",
                parent=self.dlg,
            )
            return

        self._recovery_btn.config(state="disabled", text="Inspecting exchange…")

        def worker() -> None:
            try:
                report = self.bot.inspect_recovery()
                error = None
            except Exception as exc:
                report = None
                error = str(exc)

            def finish() -> None:
                if not self._dlg_alive():
                    return
                self._recovery_btn.config(
                    state="normal", text="🛡 Inspect Exchange Recovery"
                )
                if error:
                    messagebox.showerror("Recovery inspection failed", error, parent=self.dlg)
                    return
                window = tk.Toplevel(self.dlg)
                window.title("Exchange Recovery Report")
                window.configure(bg=T.BG_APP)
                window.transient(self.dlg)
                window.geometry("760x560")
                tk.Label(
                    window,
                    text=(
                        "READ-ONLY RECONCILIATION · TRADING REMAINS BLOCKED"
                        if report.get("recovery_required")
                        else "NO RECOVERY REQUIRED"
                    ),
                    bg=T.BG_APP,
                    fg=T.DANGER if report.get("recovery_required") else T.SUCCESS,
                    font=T.font(size=T.FONT_SM, weight="bold"),
                ).pack(fill="x", padx=T.PAD_MD, pady=T.PAD_MD)
                view = scrolledtext.ScrolledText(
                    window, wrap=tk.WORD, font=T.font(size=T.FONT_SM, family=T.FONT_FAMILY_MONO),
                    bg=T.BG_PANEL, fg=T.TEXT_PRIMARY,
                )
                view.pack(fill="both", expand=True, padx=T.PAD_MD, pady=(0, T.PAD_MD))
                view.insert("1.0", json.dumps(report, ensure_ascii=False, indent=2, default=str))
                view.config(state="disabled")

                actions = tk.Frame(window, bg=T.BG_APP)
                actions.pack(fill="x", padx=T.PAD_MD, pady=(0, T.PAD_MD))

                def record_review() -> None:
                    operator = simpledialog.askstring(
                        "Operator identity",
                        "Enter your name or operator ID:",
                        parent=window,
                    )
                    if not operator:
                        return
                    notes = simpledialog.askstring(
                        "Recovery review notes",
                        "Record what you checked directly on the exchange:",
                        parent=window,
                    )
                    if not notes:
                        return
                    if not messagebox.askyesno(
                        "Record review only",
                        "This writes an audit record only. It will NOT clear recovery state "
                        "or enable trading. Continue?",
                        parent=window,
                    ):
                        return
                    try:
                        result = self.bot.record_recovery_review(operator, notes)
                    except Exception as exc:
                        messagebox.showerror("Could not record review", str(exc), parent=window)
                        return
                    messagebox.showinfo(
                        "Review recorded",
                        "The review was saved to the local audit log. Trading remains blocked.\n"
                        + result["audit_file"],
                        parent=window,
                    )

                tk.Button(
                    actions,
                    text="Record Operator Review (does not unlock trading)",
                    command=record_review,
                    bg=T.WARNING,
                    fg=T.TEXT_PRIMARY,
                    relief="flat",
                    padx=12,
                    pady=8,
                ).pack(side="left")

                if report.get("complete"):
                    def acknowledge_and_unlock() -> None:
                        operator = simpledialog.askstring(
                            "Operator identity",
                            "Enter your name or operator ID:",
                            parent=window,
                        )
                        if not operator:
                            return
                        notes = simpledialog.askstring(
                            "Exchange verification",
                            "Describe the balances, open orders, fills and protection you verified directly on Binance:",
                            parent=window,
                        )
                        if not notes:
                            return
                        phrase = simpledialog.askstring(
                            "Explicit confirmation",
                            "Type exactly: I HAVE VERIFIED THE EXCHANGE STATE",
                            parent=window,
                        )
                        if phrase != "I HAVE VERIFIED THE EXCHANGE STATE":
                            messagebox.showerror(
                                "Confirmation required",
                                "The confirmation phrase did not match. Trading remains blocked.",
                                parent=window,
                            )
                            return
                        if not messagebox.askyesno(
                            "Acknowledge recovery",
                            "This will clear the recovery lock and allow new entries if all other safety gates pass. "
                            "Only continue after personally verifying the live Binance account against this report.",
                            parent=window,
                        ):
                            return
                        try:
                            result = self.bot.acknowledge_recovery(
                                operator, notes, phrase
                            )
                        except Exception as exc:
                            messagebox.showerror(
                                "Recovery remains locked", str(exc), parent=window
                            )
                            return
                        self._update_status()
                        messagebox.showinfo(
                            "Recovery acknowledged",
                            "The operator acknowledgement was saved. New entries may resume only after the normal Start action and all safety checks.\n"
                            + result["audit_file"],
                            parent=window,
                        )
                        window.destroy()

                    tk.Button(
                        actions,
                        text="Acknowledge Verified Recovery and Unlock",
                        command=acknowledge_and_unlock,
                        bg=T.SUCCESS,
                        fg=T.TEXT_ON_PRIMARY,
                        relief="flat",
                        padx=12,
                        pady=8,
                    ).pack(side="right")

            try:
                # Never call Tkinter from this worker thread. The main app's
                # dispatcher is scheduled by the Tk main thread.
                self.app._post_to_ui(finish)
            except Exception:
                logger.exception("Could not queue recovery inspection result")

        threading.Thread(target=worker, daemon=True, name="RecoveryInspection").start()

    def _update_status(self) -> None:
        if not self.bot:
            return
        try:
            status = self.bot.get_status()
            running = bool(status.get("running", False))
            emergency_active = bool(status.get("emergency_stop", False))
            recovery_active = bool(status.get("recovery_required", False))
            self._recovery_btn.config(state=("normal" if recovery_active else "disabled"))
            stream = status.get("binance_user_stream") or {}
            monitor_available = (
                recovery_active
                and str(getattr(self.config, "exchange", "simulator") or "simulator").lower()
                == "binance"
                and not bool(stream.get("connected"))
            )
            self._recovery_monitor_btn.config(
                state=("normal" if monitor_available else "disabled")
            )
            self._emergency_btn.config(state=("disabled" if emergency_active else "normal"))
            self._resume_btn.config(
                state=("normal" if emergency_active and not recovery_active else "disabled")
            )
            self._stop_btn.config(state=("normal" if running else "disabled"))

            # Keep all safety states visible; a periodic running-state refresh
            # must never overwrite an emergency or recovery warning.
            exchange = str(getattr(self.config, "exchange", "simulator") or "simulator").lower()
            stream = status.get("binance_user_stream") or {}
            if recovery_active:
                status_text, status_color = (
                    "🛡 RECOVERY REQUIRED · New entries blocked pending manual review",
                    T.DANGER,
                )
            elif emergency_active:
                status_text, status_color = (
                    "🛑 EMERGENCY STOP · New entries disabled; exits monitored",
                    T.DANGER,
                )
            elif exchange == "simulator":
                status_text, status_color = (
                    "🧪 SIMULATOR · " + ("Running" if running else "Stopped"),
                    T.SUCCESS_DARK if running else T.PRIMARY,
                )
            elif exchange == "binance" and bool(getattr(self.config, "testnet", False)):
                if stream.get("needs_rest_reconciliation"):
                    status_text, status_color = (
                        "⚠ BINANCE TESTNET · REST reconciliation required; entries blocked",
                        T.WARNING,
                    )
                elif stream.get("connected"):
                    status_text, status_color = (
                        "🟢 BINANCE TESTNET · User stream connected",
                        T.SUCCESS_DARK,
                    )
                else:
                    status_text, status_color = (
                        "⚠ BINANCE TESTNET · User stream disconnected; entries blocked",
                        T.WARNING,
                    )
            else:
                status_text, status_color = (
                    "🔒 PRODUCTION EXECUTION DISABLED · Testnet validation only",
                    T.WARNING,
                )
            self._status_bar.config(text=status_text, bg=status_color)
            block_reason = live_trading_block_reason(exchange, getattr(self.config, "testnet", False))
            self._start_btn.config(
                state=("disabled" if running or emergency_active or recovery_active or block_reason else "normal"),
                text=("🔒 Testnet Required" if block_reason else ("▶ Start Testnet" if exchange == "binance" else "▶ Start")),
            )
            bal = status.get("current_balance", 0)
            self._metric_labels["Balance"].config(text=f"{bal:.2f} USDT")

            pos_count = len(status.get("positions", {}))
            max_pos   = getattr(self.config, "max_positions", 5)
            self._metric_labels["Positions"].config(text=f"{pos_count} / {max_pos}")

            total_pnl = status.get("total_pnl", 0)
            self._metric_labels["Open P&L"].config(
                text=f"{total_pnl:+.2f} USDT",
                fg=T.SUCCESS_DARK if total_pnl >= 0 else T.DANGER_DARK,
            )
        except Exception:
            logger.exception("Could not refresh authoritative bot status")
            try:
                self._status_bar.config(
                    text="⚠ BOT STATUS UNAVAILABLE · Verify exchange and recovery state",
                    bg=T.DANGER,
                )
                self._start_btn.config(state="disabled")
                self._recovery_btn.config(state="normal")
            except Exception:
                pass

    def _refresh_open_trade_quotes(self) -> None:
        """Fetch open-position quotes off the Tk thread, with one worker at a time."""
        if not self.bot or not self._dlg_alive():
            return
        with self._quote_lock:
            if self._quote_refresh_in_progress:
                return
            self._quote_refresh_in_progress = True

        try:
            positions = self.bot.get_status().get("positions", {})
            symbols = tuple(str(symbol) for symbol in positions)
        except Exception:
            with self._quote_lock:
                self._quote_refresh_in_progress = False
            logger.exception("Could not snapshot positions for quote refresh")
            return

        if not symbols:
            with self._quote_lock:
                self._quote_cache = {}
                self._quote_cache_updated_at = time.monotonic()
                self._quote_refresh_in_progress = False
            return

        def worker() -> None:
            quotes: Dict[str, float] = {}
            try:
                for symbol in symbols:
                    try:
                        ticker = self.bot.exchange.get_ticker(symbol)
                        price = float(ticker.get("last") or ticker.get("close") or 0)
                        if price > 0:
                            quotes[symbol] = price
                    except Exception as exc:
                        logger.debug("Quote refresh failed for %s: %s", symbol, exc)
            finally:
                with self._quote_lock:
                    self._quote_cache.update(quotes)
                    self._quote_cache_updated_at = time.monotonic()
                    self._quote_refresh_in_progress = False
                try:
                    self.app._post_to_ui(self._update_open_trades)
                except Exception:
                    logger.debug("Could not queue open-trade quote render", exc_info=True)

        threading.Thread(target=worker, daemon=True, name="open-trade-quotes").start()

    def _update_open_trades(self) -> None:
        """Render cached prices only; this method performs no exchange I/O."""
        if not self.bot or not self._dlg_alive():
            return
        try:
            positions = self.bot.get_status().get("positions", {})
            with self._quote_lock:
                quotes = dict(self._quote_cache)
            self._open_tree.delete(*self._open_tree.get_children())
            for symbol, pos in positions.items():
                entry = float(pos.get("entry_price", 0))
                side = str(pos.get("side", "long")).lower()
                cur_price = quotes.get(str(symbol), entry)
                pnl_pct = (
                    (cur_price - entry) / entry * 100
                    if side == "long" and entry > 0
                    else (entry - cur_price) / entry * 100
                    if entry > 0 else 0.0
                )
                self._open_tree.insert("", "end", values=(
                    symbol, side.upper(),
                    f"{entry:.4f}", f"{cur_price:.4f}",
                    f"{pnl_pct:+.2f}%",
                    f"{pos.get('stop_loss', 0):.4f}",
                    f"{pos.get('take_profit', 0):.4f}",
                    str(pos.get("entry_time", "—"))[:16],
                ))
        except Exception:
            logger.exception("Could not render open trades")

    def _update_history(self) -> None:
        if not self.bot:
            return
        try:
            history = self.bot.trade_history or []
            self._history_tree.delete(*self._history_tree.get_children())
            for trade in reversed(history[-100:]):
                pnl = float(trade.get("pnl", 0))
                tag = "profit" if pnl > 0 else ("loss" if pnl < 0 else "neutral")
                self._history_tree.insert("", "end", values=(
                    trade.get("time",   "—"),
                    trade.get("symbol", "—"),
                    trade.get("side",   "—"),
                    f"{trade.get('entry_price', 0):.4f}",
                    f"{trade.get('price', 0):.4f}",
                    f"{pnl:+.2f}",
                    f"{trade.get('pnl_pct', 0):+.2f}%",
                ), tags=(tag,))
        except Exception:
            pass

    # ══════════════════════════════════════════════════════════════════
    # Logging
    # ══════════════════════════════════════════════════════════════════
    def log(self, message: str, level: str = "info") -> None:
        ts  = datetime.now().strftime("%H:%M:%S")
        msg = f"[{ts}] {message}\n"
        with self._log_lock:
            self._log_queue.append((msg, level))

    def _flush_log_queue(self) -> None:
        with self._log_lock:
            if not self._log_queue:
                return
            items = list(self._log_queue)
            self._log_queue.clear()
        try:
            self._log_text.config(state="normal")
            for msg, level in items:
                self._log_text.insert(tk.END, msg, level)
            self._log_text.see(tk.END)
            self._log_text.config(state="disabled")
        except Exception:
            pass

    # ══════════════════════════════════════════════════════════════════
    # Signals Tab
    # ══════════════════════════════════════════════════════════════════
    def refresh_signals(self) -> None:
        try:
            signals = getattr(self.app, "latest_signals", []) or []
            self._signals_tree.delete(*self._signals_tree.get_children())
            for sig in signals:
                if not isinstance(sig, dict):
                    continue
                signal_name = sig.get("Signal", sig.get("signal", ""))
                tag = (
                    "buy" if "Buy" in signal_name
                    else "sell" if "Sell" in signal_name
                    else ""
                )
                price = sig.get("Price", sig.get("price", 0))
                self._signals_tree.insert("", "end", values=(
                    datetime.now().strftime("%H:%M:%S"),
                    sig.get("Symbol", sig.get("symbol", "—")),
                    signal_name,
                    sig.get("Risk",   sig.get("risk",   "—")),
                    f"{float(price):.4f}" if price else "—",
                    "Pending",
                ), tags=(tag,))
        except Exception as e:
            logger.error("refresh_signals error: %s", e)

    def clear_signals(self) -> None:
        self._signals_tree.delete(*self._signals_tree.get_children())

    # ══════════════════════════════════════════════════════════════════
    # FIX: _execute_bot_trade — از open_trade_from_signal استفاده می‌کند
    # ══════════════════════════════════════════════════════════════════
    def _execute_bot_trade(self, sig: dict) -> None:
        # This method is reached by both manual and background auto-trading.
        # Revalidate here as the final GUI-side gate for every new entry.
        if not self._has_current_access():
            self.log("New trade rejected: Bot trial or Premium access has expired.", "warning")
            return
        if live_trading_block_reason(self.config.exchange, getattr(self.config, "testnet", False)):
            self.log("Trade rejected by GUI safety policy: live exchange execution is disabled.", "warning")
            return
        if not self.bot:
            self.log("Bot not initialized.", "error")
            return

        if not self.bot.running:
            self.log("Bot is not running. Start the bot first.", "warning")
            return

        symbol = sig.get("Symbol") or sig.get("symbol", "")
        signal_name = sig.get("Signal") or sig.get("signal", "")
        price  = sig.get("Price")  or sig.get("price", 0)

        signal_data = {
            "Symbol": symbol,
            "Signal": signal_name,
            "Price":  float(price) if price else 0,
            "Risk":   sig.get("Risk", sig.get("risk", "Medium")),
            "source": "BotPanel",
        }

        def _worker():
            try:
                ok = self.bot.open_trade_from_signal(signal_data)
                status = "✅ Trade sent" if ok else "⚠ Trade rejected (position exists or limit reached)"
                self.log(f"{status}: {symbol}", "success" if ok else "warning")
            except Exception as e:
                self.log(f"Trade error for {symbol}: {e}", "error")

        threading.Thread(target=_worker, daemon=True, name="manual-trade").start()

    def _manual_trade(self) -> None:
        selection = self._signals_tree.selection()
        if not selection:
            messagebox.showinfo("No Selection", "Please select a signal first.", parent=self.dlg)
            return
        try:
            values = self._signals_tree.item(selection[0]).get("values", [])
            if not values or len(values) < 5:
                return
            sig = {
                "Symbol": values[1],
                "Signal": values[2],
                "Price":  values[4],
            }
            self.log(f"Manual trade: {sig['Symbol']} / {sig['Signal']}", "info")
            self._execute_bot_trade(sig)
        except Exception as e:
            self.log(f"Manual trade error: {e}", "error")

    def _toggle_auto_trade(self) -> None:
        self.auto_trade_enabled = self._auto_var.get()
        if self.auto_trade_enabled:
            if not self._has_current_access():
                self._auto_var.set(False)
                self.auto_trade_enabled = False
                self._auto_status_lbl.config(text="🔒 Premium required", fg=T.WARNING)
                messagebox.showinfo(
                    "Bot Access Required",
                    "Your Bot trial or Premium access is no longer active.",
                    parent=self.dlg,
                )
                return
            block_reason = live_trading_block_reason(self.config.exchange, getattr(self.config, "testnet", False))
            if block_reason:
                self._auto_var.set(False)
                self.auto_trade_enabled = False
                self._auto_status_lbl.config(text="🔒 Binance Spot Testnet required", fg=T.WARNING)
                messagebox.showwarning("Auto-Trade Disabled", block_reason, parent=self.dlg)
                return
            if not self.bot or not self.bot.running:
                messagebox.showwarning(
                    "Bot Not Running",
                    "Please start the bot before enabling Auto-Trade.",
                    parent=self.dlg,
                )
                self._auto_var.set(False)
                self.auto_trade_enabled = False
                return
            self._auto_status_lbl.config(text="✅ Active", fg=T.SUCCESS_DARK)
            self.log("Auto-Trade ENABLED (Long only).", "success")
            self._schedule_auto_trade()
        else:
            self._auto_status_lbl.config(text="(Disabled)", fg=T.TEXT_MUTED)
            self.log("Auto-Trade DISABLED.", "warning")
            if self._auto_trade_job:
                try:
                    self.dlg.after_cancel(self._auto_trade_job)
                except Exception:
                    pass
                self._auto_trade_job = None

    def _schedule_auto_trade(self) -> None:
        if not self.auto_trade_enabled or not self._dlg_alive():
            return
        threading.Thread(
            target=self._auto_trade_worker,
            daemon=True,
            name="auto-trade-worker",
        ).start()
        self._auto_trade_job = self.dlg.after(
            self.AUTO_TRADE_CHECK_MS, self._schedule_auto_trade
        )

    def _auto_trade_worker(self) -> None:
        try:
            # Do not scan or submit new entries after the entitlement expires.
            if not self._has_current_access():
                self.auto_trade_enabled = False
                return
            if not self.bot or not self.bot.running:
                return
            signals = getattr(self.app, "latest_signals", []) or []
            now = time.time()
            for sig in signals:
                if not isinstance(sig, dict):
                    continue
                signal_type = str(sig.get("Signal", sig.get("signal", "")))
                symbol      = str(sig.get("Symbol", sig.get("symbol", "")))

                if "Buy" not in signal_type:
                    continue

                last_trade = self._recent_trades.get(symbol, 0)
                if now - last_trade < 3600:
                    continue

                self.log(f"⚡ Auto-Trade: {symbol} → {signal_type}", "success")
                self._recent_trades[symbol] = now
                self._execute_bot_trade(sig)

        except Exception as exc:
            self.log(f"Auto-Trade error: {exc}", "error")

    # ══════════════════════════════════════════════════════════════════
    # Position Controls
    # ══════════════════════════════════════════════════════════════════
    def _close_selected(self) -> None:
        selection = self._open_tree.selection()
        if not selection:
            return
        try:
            item_vals = self._open_tree.item(selection[0]).get("values", [])
            if not item_vals:
                return
            symbol = item_vals[0]
            if ConfirmDialog.ask(self.dlg, "Close Trade", f"Close trade for {symbol}?", danger=True):
                self.log(f"Closing trade {symbol}…", "warning")
                if self.bot and hasattr(self.bot, "_close_position"):
                    threading.Thread(
                        target=self.bot._close_position,
                        args=(symbol, "manual"),
                        daemon=True,
                    ).start()
        except Exception as e:
            self.log(f"Error closing: {e}", "error")

    def _close_all(self) -> None:
        if not ConfirmDialog.ask(
            self.dlg, "Close All", "Close ALL open positions?", danger=True
        ):
            return
        self.log("Closing all positions…", "warning")
        if not self.bot:
            return
        positions = dict(self.bot.positions)
        for symbol in positions:
            threading.Thread(
                target=self.bot._close_position,
                args=(symbol, "manual"),
                daemon=True,
            ).start()

    # ══════════════════════════════════════════════════════════════════
    # Backtest
    # ══════════════════════════════════════════════════════════════════
    # Strategy labels shown in the panel → identifiers understood by the
    # research engine (backtesting.strategy_research.run_strategy_backtest).
    _BT_STRATEGY_IDS: Dict[str, str] = {
        "RSI": "indicator_rsi",
        "MACD": "indicator_macd",
        "BB": "indicator_bollinger",
        "Composite": "indicator_combo",
    }

    def _run_backtest(self) -> None:
        if self._backtest_running:
            return
        label = str(self._bt_vars["strategy"].get()).strip()
        strategy_id = self._BT_STRATEGY_IDS.get(label)
        try:
            days = int(str(self._bt_vars["period"].get()).strip())
        except ValueError:
            self._display_backtest_result(
                [("Error", "Invalid period", "Enter a whole number of days.")]
            )
            return
        if strategy_id is None:
            self._display_backtest_result([("Error", "Unknown strategy", label)])
            return

        symbol = str(getattr(self.app, "selected_symbol", "") or "BTC/USDT")
        timeframe = str(getattr(self.app, "timeframe", "") or "1h")
        cfg_snapshot = {
            "capital": float(getattr(self.config, "account_balance", 1000.0) or 1000.0),
            "stop_loss_pct": float(getattr(self.config, "stop_loss_pct", 3.0)),
            "take_profit_pct": float(getattr(self.config, "take_profit_pct", 6.0)),
            "fee_pct": float(getattr(self.config, "trading_fee_pct", 0.1)),
        }

        self._backtest_running = True
        self._bt_overlay = LoadingOverlay(self.dlg, text="Running backtest…")
        threading.Thread(
            target=self._backtest_worker,
            args=(symbol, timeframe, days, strategy_id, label, cfg_snapshot),
            daemon=True,
            name="backtest-worker",
        ).start()

    def _backtest_worker(
        self,
        symbol: str,
        timeframe: str,
        days: int,
        strategy_id: str,
        label: str,
        cfg_snapshot: Dict[str, float],
    ) -> None:
        """Run the deterministic research engine on public Binance OHLCV data.

        No result is generated unless the engine actually runs; on any failure
        the error is shown instead of placeholder figures.
        """
        try:
            from backtesting.strategy_research import (
                BinanceHistoricalDataProvider,
                ResearchConfig,
                run_strategy_backtest,
            )

            cfg = ResearchConfig(
                symbol=symbol,
                timeframe=timeframe,
                days=days,
                initial_capital=cfg_snapshot["capital"],
                position_size_pct=10.0,
                commission_pct=cfg_snapshot["fee_pct"],
                slippage_pct=0.05,
                stop_loss_pct=cfg_snapshot["stop_loss_pct"],
                take_profit_pct=cfg_snapshot["take_profit_pct"],
            )
            cfg.validate()
            df = BinanceHistoricalDataProvider().fetch(symbol, timeframe, days)
            res = run_strategy_backtest(df, cfg, strategy=strategy_id)
            note = f"{symbol} {timeframe} · {res.period_start[:10]} → {res.period_end[:10]}"
            rows = [
                ("Strategy", label, note),
                ("Net P&L", f"{res.net_pnl:+.2f} USDT", f"{res.net_return_pct:+.2f}%"),
                ("Total Trades", str(res.total_trades), f"W {res.wins} / L {res.losses}"),
                ("Win Rate", f"{res.win_rate_pct:.2f}%", ""),
                ("Profit Factor", f"{res.profit_factor:.2f}", ""),
                ("Max Drawdown", f"{res.max_drawdown_pct:.2f}%", ""),
                ("Sharpe Ratio", f"{res.sharpe_ratio:.2f}", ""),
                ("Fees Paid", f"{res.fees_paid:.2f} USDT", ""),
            ]
        except Exception as e:
            logger.error("Backtest failed: %s", e, exc_info=True)
            rows = [("Error", "Backtest did not run", str(e))]
        finally:
            self._backtest_running = False
        if self._dlg_alive():
            self.dlg.after(0, lambda: self._display_backtest_result(rows))
            self.dlg.after(0, self._remove_overlay)

    def _display_backtest_result(self, results: List[Tuple]) -> None:
        tree = self._bt_vars.get("results_tree")
        if not tree:
            return
        tree.delete(*tree.get_children())
        for row in results:
            tree.insert("", "end", values=row)

    def _remove_overlay(self) -> None:
        if self._bt_overlay:
            try:
                self._bt_overlay.destroy()
            except Exception:
                pass
            self._bt_overlay = None

    def _open_advanced_backtester(self) -> None:
        try:
            from gui.signal_performance_window import SignalPerformanceWindow
            w = SignalPerformanceWindow(self.dlg, self.app)
            w.notebook.select(1)
        except Exception:
            messagebox.showinfo(
                "Feature Unavailable",
                "Advanced Backtester not available.",
                parent=self.dlg,
            )

    # ══════════════════════════════════════════════════════════════════
    # History Export/Clear
    # ══════════════════════════════════════════════════════════════════
    def _export_history(self) -> None:
        items = self._history_tree.get_children()
        if not items:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV files", "*.csv")]
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["Time", "Symbol", "Side", "Entry", "Exit", "P&L", "ROI %"])
                for item in items:
                    writer.writerow(self._history_tree.item(item)["values"])
            messagebox.showinfo("Export Complete", f"Saved to:\n{path}", parent=self.dlg)
        except OSError as exc:
            messagebox.showerror("Export Failed", str(exc), parent=self.dlg)

    def _clear_history(self) -> None:
        if ConfirmDialog.ask(
            self.dlg, "Clear History", "Clear all trade history?", danger=True
        ):
            self._history_tree.delete(*self._history_tree.get_children())
            self.log("Trade history cleared.", "warning")

    # ══════════════════════════════════════════════════════════════════
    # Settings
    # ══════════════════════════════════════════════════════════════════
    def open_bot_settings(self) -> None:
        BotSettingsWindow(self.dlg, self)

    # ══════════════════════════════════════════════════════════════════
    # FIX: _on_close — ربات را نمی‌کشد، فقط UI را می‌بندد
    # ══════════════════════════════════════════════════════════════════
    def _on_close(self) -> None:
        self.auto_trade_enabled = False

        for job_attr in ("_update_job", "_auto_trade_job"):
            job = getattr(self, job_attr, None)
            if job:
                try:
                    self.dlg.after_cancel(job)
                except Exception:
                    pass
            setattr(self, job_attr, None)

        self._remove_overlay()

        try:
            self.dlg.destroy()
        except Exception:
            pass

    def _dlg_alive(self) -> bool:
        try:
            return bool(self.dlg and self.dlg.winfo_exists())
        except Exception:
            return False


# ══════════════════════════════════════════════════════════════
# Settings Window
# ══════════════════════════════════════════════════════════════

class BotSettingsWindow(BaseDialog):

    _RISK_FIELDS: List[Tuple[str, str, float]] = [
        ("Risk per trade %", "risk_per_trade",  1.0),
        ("Max positions",    "max_positions",   5),
        ("Stop Loss %",      "stop_loss_pct",   2.0),
        ("Take Profit %",    "take_profit_pct", 4.0),
        ("Max daily loss %", "max_daily_loss",  10.0),
        ("Max order quote amount", "max_order_quote", 50.0),
        ("Max total exposure quote", "max_total_exposure_quote", 150.0),
    ]

    def __init__(self, parent: tk.Widget, panel: TradingBotPanel):
        super().__init__(
            parent, panel.app,
            title="⚙️ Bot Settings",
            width=620, height=700,
            resizable=(False, True),
        )
        self.panel  = panel
        self.config = panel.config
        self._build_content()
        self._add_separator()
        self._add_ok_cancel(
            ok_text="💾 Save",
            cancel_text="Cancel",
            ok_command=self._save,
        )

    def _build_content(self) -> None:
        self._build_exchange_section()
        self._build_risk_section()
        self._build_style_section()

    def _build_exchange_section(self) -> None:
        ef = tk.LabelFrame(
            self.body, text="💱  Exchange",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.BG_APP, fg=T.PRIMARY,
            padx=T.PAD_MD, pady=T.PAD_MD,
        )
        ef.pack(fill="x", pady=(0, T.PAD_MD))
        ef.columnconfigure(1, weight=1)

        choices = _get_ccxt_exchanges()
        current = self.config.exchange or ""

        tk.Label(ef, text="Exchange:", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).grid(row=0, column=0, sticky="w", pady=T.PAD_XS)
        self._exchange_var = tk.StringVar(value=current)
        self._exchange_cb  = AutocompleteCombobox(ef, textvariable=self._exchange_var, width=22)
        self._exchange_cb.set_completion_list(choices)
        if current:
            self._exchange_cb.set(current)
        self._exchange_cb.grid(row=0, column=1, sticky="ew", padx=T.PAD_SM, pady=T.PAD_XS)

        tk.Label(ef, text="API Key:", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).grid(row=1, column=0, sticky="w", pady=T.PAD_XS)
        self._api_key_var = tk.StringVar(value=self.config.api_key or "")
        ttk.Entry(ef, textvariable=self._api_key_var, width=32).grid(row=1, column=1, sticky="ew", padx=T.PAD_SM, pady=T.PAD_XS)

        tk.Label(ef, text="Secret:", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).grid(row=2, column=0, sticky="w", pady=T.PAD_XS)
        self._api_secret_var = tk.StringVar(value=self.config.api_secret or "")
        ttk.Entry(ef, textvariable=self._api_secret_var, width=32, show="*").grid(row=2, column=1, sticky="ew", padx=T.PAD_SM, pady=T.PAD_XS)

        tk.Label(ef, text="Testnet:", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).grid(row=3, column=0, sticky="w", pady=T.PAD_XS)
        self._testnet_var = tk.BooleanVar(value=getattr(self.config, "testnet", False))
        tk.Checkbutton(
            ef, variable=self._testnet_var,
            bg=T.BG_APP, activebackground=T.BG_APP,
            selectcolor=T.PRIMARY_GHOST, cursor="hand2",
        ).grid(row=3, column=1, sticky="w", pady=T.PAD_XS)

    def _build_risk_section(self) -> None:
        rf = tk.LabelFrame(
            self.body, text="🛡  Risk Management",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.BG_APP, fg=T.PRIMARY,
            padx=T.PAD_MD, pady=T.PAD_MD,
        )
        rf.pack(fill="x", pady=(0, T.PAD_MD))
        rf.columnconfigure(1, weight=1)
        self._risk_vars: Dict[str, tk.Variable] = {}
        for i, (label, key, default) in enumerate(self._RISK_FIELDS):
            tk.Label(rf, text=label + ":", font=T.font(size=T.FONT_SM), bg=T.BG_APP, fg=T.TEXT_SECONDARY).grid(row=i, column=0, sticky="w", pady=T.PAD_XS)
            val = float(getattr(self.config, key, default))
            var = tk.DoubleVar(value=val)
            ttk.Entry(rf, textvariable=var, width=12).grid(row=i, column=1, sticky="w", padx=T.PAD_SM, pady=T.PAD_XS)
            self._risk_vars[key] = var

        # Make the active sizing algorithm visible: risk_per_trade is ignored
        # by fixed-notional sizing, which is the backward-compatible default.
        next_row = len(self._RISK_FIELDS)
        tk.Label(
            rf, text="Position sizing mode:", font=T.font(size=T.FONT_SM),
            bg=T.BG_APP, fg=T.TEXT_SECONDARY,
        ).grid(row=next_row, column=0, sticky="w", pady=T.PAD_XS)
        self._position_size_mode_var = tk.StringVar(
            value=str(getattr(self.config, "position_size_mode", "fixed") or "fixed")
        )
        ttk.Combobox(
            rf, textvariable=self._position_size_mode_var,
            values=("fixed", "risk_percent"), state="readonly", width=12,
        ).grid(row=next_row, column=1, sticky="w", padx=T.PAD_SM, pady=T.PAD_XS)

        tk.Label(
            rf, text="Fixed position amount (quote):", font=T.font(size=T.FONT_SM),
            bg=T.BG_APP, fg=T.TEXT_SECONDARY,
        ).grid(row=next_row + 1, column=0, sticky="w", pady=T.PAD_XS)
        self._fixed_position_quote_var = tk.DoubleVar(
            value=float(getattr(self.config, "fixed_position_quote", 50.0))
        )
        ttk.Entry(
            rf, textvariable=self._fixed_position_quote_var, width=12,
        ).grid(row=next_row + 1, column=1, sticky="w", padx=T.PAD_SM, pady=T.PAD_XS)
        tk.Label(
            rf,
            text="Fixed mode uses the amount above. Risk % mode sizes from stop distance. Binance entries are also capped by max order quote, total exposure and free balance.",
            font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.TEXT_MUTED,
            wraplength=430, justify="left",
        ).grid(row=next_row + 2, column=0, columnspan=2, sticky="w", pady=(T.PAD_XS, 0))

    def _build_style_section(self) -> None:
        sf = tk.LabelFrame(
            self.body, text="📈  Trading Style",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.BG_APP, fg=T.PRIMARY,
            padx=T.PAD_MD, pady=T.PAD_MD,
        )
        sf.pack(fill="x")
        tk.Label(
            sf, text="Signal strategy:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP, fg=T.TEXT_SECONDARY,
        ).pack(anchor="w", pady=(0, T.PAD_XS))
        self._strategy_labels = {
            "advanced": "Original Strategy (Advanced)",
            "composite": "Composite Strategy",
            "basic": "Basic Signals",
            "momentum": "Momentum",
            "mean_reversion": "Mean Reversion",
            "trend_pullback": "Trend Pullback",
            "breakout": "Breakout",
            "indicator_rsi": "RSI Re-entry",
            "indicator_macd": "MACD Crossover",
            "indicator_bollinger": "Bollinger Band Re-entry",
            "indicator_combo": "Indicator Confluence (2 of 3)",
        }
        current_strategy = getattr(self.config, "strategy", "advanced")
        self._strategy_var = tk.StringVar(
            value=self._strategy_labels.get(
                current_strategy, self._strategy_labels["advanced"]
            )
        )
        self._strategy_cb = ttk.Combobox(
            sf,
            textvariable=self._strategy_var,
            values=list(self._strategy_labels.values()),
            state="readonly",
            width=34,
        )
        self._strategy_cb.pack(anchor="w", fill="x")
        tk.Label(
            sf,
            text=(
                "Advanced is the existing default. Indicator strategies use "
                "RSI re-entry, MACD crossovers, Bollinger re-entry, or a "
                "two-of-three confirmation. All orders still pass through "
                "the shared risk controls."
            ),
            justify="left", wraplength=540,
            font=T.font(size=T.FONT_XS),
            bg=T.BG_APP, fg=T.TEXT_MUTED,
        ).pack(anchor="w", pady=(T.PAD_XS, T.PAD_MD))

        self._use_ai_var = tk.BooleanVar(value=getattr(self.config, "use_ai", False))
        tk.Checkbutton(
            sf, text="Use AI-enhanced signals",
            variable=self._use_ai_var,
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP, fg=T.TEXT_PRIMARY,
            selectcolor=T.PRIMARY_GHOST,
            activebackground=T.BG_APP,
            cursor="hand2",
        ).pack(anchor="w")

        tk.Label(
            sf, text="Minimum signal strength:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP, fg=T.TEXT_SECONDARY,
        ).pack(anchor="w", pady=(T.PAD_MD, 0))

        self._strength_var = tk.DoubleVar(
            value=float(getattr(self.config, "min_signal_strength", 0.6))
        )
        scale_frame = tk.Frame(sf, bg=T.BG_APP)
        scale_frame.pack(fill="x")
        ttk.Scale(
            scale_frame, from_=0.0, to=1.0,
            variable=self._strength_var, orient="horizontal",
        ).pack(side="left", fill="x", expand=True)
        self._strength_lbl = tk.Label(
            scale_frame,
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.BG_APP, fg=T.PRIMARY, width=5,
        )
        self._strength_lbl.pack(side="left", padx=T.PAD_SM)

        def _update_lbl(*_):
            self._strength_lbl.config(text=f"{self._strength_var.get():.2f}")
        self._strength_var.trace_add("write", _update_lbl)
        _update_lbl()

    def _save(self) -> None:
        self.config.exchange   = self._exchange_var.get().strip()
        self.config.api_key    = self._api_key_var.get().strip()
        self.config.api_secret = self._api_secret_var.get().strip()
        self.config.testnet    = self._testnet_var.get()
        self.config.position_size_mode = self._position_size_mode_var.get().strip().lower()
        self.config.fixed_position_quote = float(self._fixed_position_quote_var.get())

        if self.config.position_size_mode not in {"fixed", "risk_percent"}:
            messagebox.showerror("Validation Error", "Choose a supported position sizing mode.", parent=self)
            return
        if self.config.fixed_position_quote <= 0:
            messagebox.showerror("Validation Error", "Fixed position amount must be greater than zero.", parent=self)
            return
        if not math.isfinite(self._risk_vars["max_order_quote"].get()) or self._risk_vars["max_order_quote"].get() <= 0:
            messagebox.showerror("Validation Error", "Maximum order quote amount must be greater than zero.", parent=self)
            return
        if not math.isfinite(self._risk_vars["max_total_exposure_quote"].get()) or self._risk_vars["max_total_exposure_quote"].get() <= 0:
            messagebox.showerror("Validation Error", "Maximum total quote exposure must be greater than zero.", parent=self)
            return

        for key, var in self._risk_vars.items():
            raw = var.get()
            setattr(self.config, key, int(raw) if key == "max_positions" else float(raw))

        selected_label = self._strategy_var.get().strip()
        self.config.strategy = next(
            (key for key, label in self._strategy_labels.items() if label == selected_label),
            "advanced",
        )
        self.config.use_ai              = self._use_ai_var.get()
        self.config.min_signal_strength = self._strength_var.get()

        errors, warnings = _validate_risk_params(
            self.config.risk_per_trade,
            self.config.max_positions,
            self.config.stop_loss_pct,
            self.config.take_profit_pct,
        )

        if errors:
            messagebox.showerror(
                "Validation Error",
                "\n".join(f"• {e}" for e in errors),
                parent=self,
            )
            return

        if warnings:
            joined = "\n".join(f"⚠ {w}" for w in warnings)
            if not messagebox.askyesno(
                "Warning", f"{joined}\n\nSave anyway?", parent=self
            ):
                return

        self.panel._save_cfg()
        # The panel may be attached to a bot created before this settings dialog.
        # Keep its in-memory configuration synchronized with the persisted choice.
        if self.panel.bot is not None:
            self.panel.bot.config = self.config
        messagebox.showinfo("Saved", "Bot configuration saved successfully.", parent=self)

        exchange = self.config.exchange.lower()
        if (
            exchange
            and exchange != "simulator"
            and not (self.config.api_key and self.config.api_secret)
        ):
            messagebox.showwarning(
                "Missing API Keys",
                "You selected a real exchange but left API keys empty.\n"
                "The bot will run in Simulator mode until keys are provided.",
                parent=self,
            )

        self.close()