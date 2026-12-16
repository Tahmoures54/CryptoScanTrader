# source/gui/dialogs/settings_window.py
"""
SettingsWindow — پنجره تنظیمات برنامه.

بخش‌ها:
    - API Settings    : انتخاب منبع و کلید API
    - Analytics       : محدودیت و تنظیمات تحلیل (شامل Signal Quality)
    - Display         : نمایش و رفتار
    - Notifications   : هشدارها
"""
from __future__ import annotations

import configparser
import logging
import os
import threading
import webbrowser
from typing import Dict, List, Optional, Tuple
import tkinter as tk
from tkinter import ttk

from core.config import CONFIG_FILE
from gui.dialogs.base_dialog import BaseDialog
from gui.dialogs.components import (
    SectionFrame,
    safe_clipboard_paste,
    style_button,
)
from gui.gui_helpers import ToolTip
from gui.ui_theme import Theme

logger = logging.getLogger(__name__)
T = Theme

# آدرس‌های مفید
_CMC_API_URL   = "https://coinmarketcap.com/api/pricing/"
_CMC_TEST_URL  = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
_CG_TEST_URL   = "https://api.coingecko.com/api/v3/ping"
_BINANCE_TEST_URL = "https://api.binance.com/api/v3/ping"


class SettingsWindow(BaseDialog):
    """
    پنجره تنظیمات CryptoScanner.

    تغییرات با دکمه Save اعمال و ذخیره می‌شوند.
    اگر منبع API تغییر کند، refresh خودکار انجام می‌شود.
    """

    def __init__(self, parent: tk.Widget, app):
        super().__init__(
            parent,
            app,
            title="⚙️ Settings",
            width=560,
            height=720,
            resizable=(False, True),
            min_size=(480, 500),
        )

        # مقدار فعلی source برای تشخیص تغییر
        self._prev_source: str = self.app.api_source_var.get()

        # وضعیت تست API
        self._testing = False

        self._build_api_section()
        self._build_analytics_section()
        self._build_display_section()
        self._build_notifications_section()

        self._add_separator()
        self._add_ok_cancel(
            ok_text    = "💾 Save & Apply",
            cancel_text= "Cancel",
            ok_command = self._save_and_close,
        )

    # ══════════════════════════════════════════════════════════
    # API Settings
    # ══════════════════════════════════════════════════════════

    def _build_api_section(self) -> None:
        """بخش تنظیمات API."""
        frame = SectionFrame(self.body, title="API Settings", title_icon="🔌")
        frame.pack(fill="x", pady=(0, T.PAD_MD))

        grid = frame.body
        grid.columnconfigure(1, weight=1)

        # API Source
        tk.Label(
            grid,
            text="Data Source:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP,
            fg=T.TEXT_SECONDARY,
        ).grid(row=0, column=0, sticky="w", pady=T.PAD_XS)

        self._api_source_cb = ttk.Combobox(
            grid,
            textvariable=self.app.api_source_var,
            values=["CoinGecko", "CoinMarketCap", "Binance"],
            state="readonly",
            width=22,
        )
        self._api_source_cb.grid(
            row=0, column=1, sticky="w",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        self._api_source_cb.bind(
            "<<ComboboxSelected>>", self._on_source_change
        )
        ToolTip(self._api_source_cb,
                "CoinGecko: رایگان، بدون کلید\nCoinMarketCap: نیاز به API Key\nBinance: دسترسی به کندل‌ها (بدون کلید)")

        # CoinGecko Key (اختیاری)
        tk.Label(
            grid,
            text="CoinGecko Key:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP,
            fg=T.TEXT_SECONDARY,
        ).grid(row=1, column=0, sticky="w", pady=T.PAD_XS)

        self._cg_key_entry = ttk.Entry(grid, width=36, show="")
        self._cg_key_entry.grid(
            row=1, column=1, sticky="ew",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._cg_key_entry, "اختیاری — برای rate limit بیشتر")

        # CMC Key
        tk.Label(
            grid,
            text="CMC API Key:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP,
            fg=T.TEXT_SECONDARY,
        ).grid(row=2, column=0, sticky="w", pady=T.PAD_XS)

        self._cmc_key_entry = ttk.Entry(grid, width=36)
        self._cmc_key_entry.grid(
            row=2, column=1, sticky="ew",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._cmc_key_entry, "کلید از coinmarketcap.com/api/pricing/")

        # Binance Key (اختیاری)
        tk.Label(
            grid,
            text="Binance Key:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_APP,
            fg=T.TEXT_SECONDARY,
        ).grid(row=3, column=0, sticky="w", pady=T.PAD_XS)

        self._binance_key_entry = ttk.Entry(grid, width=36)
        self._binance_key_entry.grid(
            row=3, column=1, sticky="ew",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._binance_key_entry,
                "اختیاری — برای rate limit بیشتر (در صورت نیاز)")

        # دکمه‌های API
        btn_row = tk.Frame(grid, bg=T.BG_APP)
        btn_row.grid(row=4, column=1, sticky="w",
                     padx=T.PAD_SM, pady=(T.PAD_SM, 0))

        api_btns: List[Tuple[str, str, Any]] = [
            ("📋 Paste",    "primary", self._paste_api_key),
            ("🔑 Get Key",  "success", self._open_cmc_page),
            ("🔍 Test",     "ghost",   self._test_api_key),
        ]
        for text, variant, cmd in api_btns:
            btn = tk.Button(btn_row, text=text, command=cmd)
            style_button(btn, variant,
                         padx=T.PAD_MD, pady=T.PAD_XS, bold=False)
            btn.pack(side="left", padx=(0, T.PAD_XS))

        self._test_btn = btn_row.winfo_children()[-1]

        # نتیجه تست
        self._test_result_lbl = tk.Label(
            grid,
            text="",
            font=T.font(size=T.FONT_XS),
            bg=T.BG_APP,
            fg=T.TEXT_MUTED,
        )
        self._test_result_lbl.grid(
            row=5, column=1, sticky="w",
            padx=T.PAD_SM,
        )

        # تنظیم وضعیت اولیه Entryها بر اساس منبع فعلی
        self._on_source_change()

    # ══════════════════════════════════════════════════════════
    # Analytics Settings
    # ══════════════════════════════════════════════════════════

    def _build_analytics_section(self) -> None:
        """بخش تنظیمات analytics."""
        frame = SectionFrame(self.body, title="Advanced Analytics", title_icon="📊")
        frame.pack(fill="x", pady=(0, T.PAD_MD))

        grid = frame.body
        grid.columnconfigure(1, weight=1)

        # تعداد ارزها (Analytics Limit)
        tk.Label(
            grid,
            text="Analytics Limit:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_PANEL,
            fg=T.TEXT_SECONDARY,
        ).grid(row=0, column=0, sticky="w", pady=T.PAD_XS)

        self._adv_limit_entry = ttk.Entry(grid, width=10)
        self._adv_limit_entry.insert(0, str(self.app.adv_limit_var.get()))
        self._adv_limit_entry.grid(
            row=0, column=1, sticky="w",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._adv_limit_entry,
                "تعداد ارزهایی که indicators محاسبه می‌شود (1–1000)\nبیشتر = کندتر")

        tk.Label(
            grid,
            text="(1–1000)",
            font=T.font(size=T.FONT_XS),
            bg=T.BG_PANEL,
            fg=T.TEXT_MUTED,
        ).grid(row=0, column=2, sticky="w")

        # Fetch Count
        tk.Label(
            grid,
            text="Fetch Count:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_PANEL,
            fg=T.TEXT_SECONDARY,
        ).grid(row=1, column=0, sticky="w", pady=T.PAD_XS)

        fetch_count = getattr(self.app, "cnt_entry", None)
        self._fetch_count_entry = ttk.Entry(grid, width=10)
        initial_count = fetch_count.get() if fetch_count else "250"
        self._fetch_count_entry.insert(0, initial_count)
        self._fetch_count_entry.grid(
            row=1, column=1, sticky="w",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._fetch_count_entry,
                "تعداد ارزهایی که از API دریافت می‌شوند\nCoinGecko: max 250 | CMC: max 5000 | Binance: max 1000")

        # ── Signal Quality (NEW) ──────────────────────────────────────
        tk.Label(
            grid,
            text="Signal Quality:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_PANEL,
            fg=T.TEXT_SECONDARY,
        ).grid(row=2, column=0, sticky="w", pady=T.PAD_XS)

        self._signal_quality_cb = ttk.Combobox(
            grid,
            textvariable=self.app.signal_quality_var,
            values=["Low (more signals)", "Medium (balanced)", "High (fewer, safer)"],
            state="readonly",
            width=24,
        )
        self._signal_quality_cb.grid(
            row=2, column=1, sticky="w",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._signal_quality_cb,
                "Higher quality = more indicators required → stronger signals.\n"
                "Low: very low requirements (completeness=1%, conf=10) — risky.\n"
                "High: safest but fewer trades.")

    # ══════════════════════════════════════════════════════════
    # Display Settings
    # ══════════════════════════════════════════════════════════

    def _build_display_section(self) -> None:
        """بخش تنظیمات نمایش و رفتار."""
        frame = SectionFrame(self.body, title="Display & Behavior", title_icon="🎨")
        frame.pack(fill="x", pady=(0, T.PAD_MD))

        checkboxes: List[Tuple[str, Any, str]] = [
            ("✅ Enable Advanced Analytics",
             self.app.enable_advanced_var,
             "محاسبه RSI, MACD, BB, ADX برای هر ارز"),
            ("🛡️ Enable Risk Assessment",
             self.app.enable_risk_var,
             "ارزیابی ریسک هر ارز (Low/Medium/High)"),
            ("🔄 Auto Refresh",
             self.app.auto_refresh_var,
             "بارگذاری خودکار داده‌ها هر ۵ دقیقه"),
            ("🎯 Simple Mode by Default",
             self.app.simple_mode_var,
             "نمایش ستون‌های کمتر برای خوانایی بهتر"),
        ]

        for text, var, tip in checkboxes:
            row = tk.Frame(frame.body, bg=T.BG_PANEL)
            row.pack(fill="x", pady=T.PAD_XS)

            chk = tk.Checkbutton(
                row,
                text=text,
                variable=var,
                font=T.font(size=T.FONT_SM),
                bg=T.BG_PANEL,
                fg=T.TEXT_PRIMARY,
                selectcolor=T.PRIMARY_GHOST,
                activebackground=T.BG_PANEL,
                cursor="hand2",
            )
            chk.pack(side="left")
            ToolTip(chk, tip)

    # ══════════════════════════════════════════════════════════
    # Notifications
    # ══════════════════════════════════════════════════════════

    def _build_notifications_section(self) -> None:
        """بخش تنظیمات هشدارها."""
        frame = SectionFrame(self.body, title="Notifications", title_icon="🔔")
        frame.pack(fill="x", pady=(0, T.PAD_MD))

        grid = frame.body
        grid.columnconfigure(1, weight=1)

        tk.Label(
            grid,
            text="Email for Alerts:",
            font=T.font(size=T.FONT_SM),
            bg=T.BG_PANEL,
            fg=T.TEXT_SECONDARY,
        ).grid(row=0, column=0, sticky="w", pady=T.PAD_XS)

        self._email_entry = ttk.Entry(
            grid,
            textvariable=self.app.email_alert_var,
            width=30,
        )
        self._email_entry.grid(
            row=0, column=1, sticky="ew",
            padx=T.PAD_SM, pady=T.PAD_XS,
        )
        ToolTip(self._email_entry, "آدرس ایمیل برای دریافت هشدارهای سیگنال (اختیاری)")

    # ══════════════════════════════════════════════════════════
    # API Actions
    # ══════════════════════════════════════════════════════════

    def _on_source_change(self, _=None) -> None:
        """هنگام تغییر منبع API، ورودی‌های کلید را تنظیم می‌کند."""
        source = self.app.api_source_var.get()

        # پنهان کردن همه Entryها
        self._cg_key_entry.grid_remove()
        self._cmc_key_entry.grid_remove()
        self._binance_key_entry.grid_remove()
        self._test_result_lbl.config(text="")

        # نمایش Entry مربوطه
        if source == "CoinGecko":
            self._cg_key_entry.grid()
        elif source == "CoinMarketCap":
            self._cmc_key_entry.grid()
        elif source == "Binance":
            self._binance_key_entry.grid()

        # بروزرسانی استایل فیلد کلید
        self._update_key_entry_style(source)

        # فراخوانی متد اصلی app برای تغییرات دیگر
        self.app.on_api_source_change()

    def _update_key_entry_style(self, source: str) -> None:
        """ظاهر فیلد کلید را بر اساس منبع انتخابی تنظیم می‌کند."""
        if source == "CoinMarketCap":
            entry = self._cmc_key_entry
            entry.config(state="normal", foreground="black", background="white")
            # حذف placeholder احتمالی
            if entry.get() in ("Optional — for higher limits", ""):
                entry.delete(0, tk.END)
        else:
            # Binance یا CoinGecko
            entry = self._cg_key_entry if source == "CoinGecko" else self._binance_key_entry
            entry.config(state="normal", foreground="#666666", background="#f0f0f0")
            # اگر خالی بود، placeholder بگذار
            if not entry.get().strip():
                entry.delete(0, tk.END)
                entry.insert(0, "Optional — for higher limits")

    def _paste_api_key(self) -> None:
        """کلید API را از کلیپ‌بورد paste می‌کند."""
        source = self.app.api_source_var.get()
        if source == "CoinMarketCap":
            entry = self._cmc_key_entry
        elif source == "CoinGecko":
            entry = self._cg_key_entry
        else:  # Binance
            entry = self._binance_key_entry

        text = safe_clipboard_paste(self.dlg)
        if text:
            # پاک کردن placeholder در صورت وجود
            if entry.get().startswith("Optional"):
                entry.delete(0, tk.END)
            entry.insert(0, text.strip())

    def _open_cmc_page(self) -> None:
        """صفحه دریافت کلید API را باز می‌کند."""
        source = self.app.api_source_var.get()
        if source == "Binance":
            # برای Binance صفحه ثبت‌نام (یا مستندات) باز شود
            webbrowser.open("https://www.binance.com/en/support/faq/how-to-create-api-keys-on-binance-360002502072")
        else:
            webbrowser.open(_CMC_API_URL)

    def _test_api_key(self) -> None:
        """کلید API را در thread جداگانه تست می‌کند."""
        if self._testing:
            return

        source = self.app.api_source_var.get()
        if source == "CoinMarketCap":
            key = self._cmc_key_entry.get().strip()
        elif source == "CoinGecko":
            key = self._cg_key_entry.get().strip()
        else:  # Binance
            key = self._binance_key_entry.get().strip()

        # حذف placeholder در صورت وجود
        if key.startswith("Optional"):
            key = ""

        if source == "CoinMarketCap" and not key:
            self.show_warning("No Key", "Enter your CoinMarketCap API key first.")
            return

        self._testing = True
        self._test_btn.config(state="disabled", text="⏳")
        self._test_result_lbl.config(text="Testing…", fg=T.TEXT_MUTED)

        threading.Thread(
            target=self._test_worker,
            args=(source, key),
            daemon=True,
            name="api-key-test",
        ).start()

    def _test_worker(self, source: str, key: str) -> None:
        """تست کلید API در thread جداگانه."""
        try:
            import requests

            if source == "CoinMarketCap":
                resp = requests.get(
                    _CMC_TEST_URL,
                    headers={"X-CMC_PRO_API_KEY": key},
                    params={"limit": 1},
                    timeout=10,
                )
                ok      = resp.status_code == 200
                detail  = f"HTTP {resp.status_code}"
                if not ok:
                    try:
                        err = resp.json().get("status", {}).get("error_message", "")
                        if err:
                            detail = err
                    except Exception:
                        pass
            elif source == "Binance":
                resp = requests.get(_BINANCE_TEST_URL, timeout=10)
                ok = resp.status_code == 200
                detail = "API online" if ok else f"HTTP {resp.status_code}"
            else:
                # CoinGecko
                headers = {}
                if key:
                    headers["x-cg-demo-api-key"] = key
                resp    = requests.get(_CG_TEST_URL, headers=headers, timeout=10)
                ok      = resp.status_code == 200
                detail  = "API online" if ok else f"HTTP {resp.status_code}"

            if ok:
                self._safe_ui_call(
                    lambda: self._test_result_lbl.config(
                        text=f"✅  {source} — {detail}",
                        fg=T.SUCCESS_DARK,
                    )
                )
            else:
                self._safe_ui_call(
                    lambda: self._test_result_lbl.config(
                        text=f"❌  {detail}",
                        fg=T.DANGER_DARK,
                    )
                )

        except requests.Timeout:
            self._safe_ui_call(
                lambda: self._test_result_lbl.config(
                    text="⏱  Connection timed out",
                    fg=T.WARNING_DARK,
                )
            )
        except requests.ConnectionError:
            self._safe_ui_call(
                lambda: self._test_result_lbl.config(
                    text="🌐  No internet connection",
                    fg=T.DANGER_DARK,
                )
            )
        except Exception as exc:
            self._safe_ui_call(
                lambda: self._test_result_lbl.config(
                    text=f"❌  {exc}",
                    fg=T.DANGER_DARK,
                )
            )
        finally:
            self._testing = False
            self._safe_ui_call(
                lambda: self._test_btn.config(
                    state="normal", text="🔍 Test"
                )
            )

    # ══════════════════════════════════════════════════════════
    # Validation
    # ══════════════════════════════════════════════════════════

    def _validate(self) -> Optional[str]:
        """
        ورودی‌ها را اعتبارسنجی می‌کند.

        Returns
        -------
        پیام خطا یا None اگر همه چیز درست است.
        """
        source = self.app.api_source_var.get()

        # CMC key required
        if source == "CoinMarketCap":
            key = self._cmc_key_entry.get().strip()
            if not key or key.startswith("Optional"):
                return (
                    "CoinMarketCap API Key is required.\n"
                    "Get your free key at coinmarketcap.com/api/pricing/"
                )

        # Analytics limit
        try:
            limit = int(self._adv_limit_entry.get())
            if not (1 <= limit <= 1000):
                return "Analytics Limit must be between 1 and 1000."
        except ValueError:
            return "Analytics Limit must be a valid integer."

        # Fetch count
        try:
            count = int(self._fetch_count_entry.get())
            if count <= 0:
                return "Fetch Count must be a positive integer."
            if source == "CoinGecko" and count > 250:
                return "CoinGecko supports a maximum of 250 coins per fetch."
            if source == "Binance" and count > 1000:
                return "Binance supports a maximum of 1000 coins per fetch."
        except ValueError:
            return "Fetch Count must be a valid integer."

        # Email (optional but validated if filled)
        email = self.app.email_alert_var.get().strip()
        if email and "@" not in email:
            return f"'{email}' is not a valid email address."

        return None

    # ══════════════════════════════════════════════════════════
    # Save
    # ══════════════════════════════════════════════════════════

    def _save_and_close(self) -> None:
        """تنظیمات را ذخیره و dialog را می‌بندد."""
        error = self._validate()
        if error:
            self.show_error("Invalid Settings", error)
            return

        source    = self.app.api_source_var.get()
        if source == "CoinMarketCap":
            new_key = self._cmc_key_entry.get().strip()
        elif source == "CoinGecko":
            new_key = self._cg_key_entry.get().strip()
        else:  # Binance
            new_key = self._binance_key_entry.get().strip()

        # حذف placeholder در صورت وجود
        if new_key.startswith("Optional"):
            new_key = ""

        new_limit = int(self._adv_limit_entry.get())
        new_count = int(self._fetch_count_entry.get())

        # API key
        self.app.save_api_key(new_key)

        # adv_limit
        self.app.adv_limit_var.set(new_limit)

        # fetch count (اگر cnt_entry موجود باشد)
        cnt_entry = getattr(self.app, "cnt_entry", None)
        if cnt_entry:
            try:
                cnt_entry.delete(0, tk.END)
                cnt_entry.insert(0, str(new_count))
            except Exception:
                pass

        # ذخیره روی دیسک (از متد app)
        self.app.save_settings()

        # تشخیص تغییر منبع
        source_changed = self._prev_source != source

        if source_changed:
            self.show_info(
                "API Source Changed",
                f"Data source changed to {source}.\n"
                f"Refreshing data…",
            )

        self.close()

        if source_changed or True:
            # همیشه refresh برای اطمینان
            try:
                self.app.refresh()
            except Exception as exc:
                logger.warning("Refresh after settings save failed: %s", exc)

    # ══════════════════════════════════════════════════════════
    # Hook
    # ══════════════════════════════════════════════════════════

    def on_close(self) -> bool:
        """بررسی تغییرات ذخیره‌نشده قبل از بستن."""
        source  = self.app.api_source_var.get()
        if source == "CoinMarketCap":
            new_key = self._cmc_key_entry.get().strip()
        elif source == "CoinGecko":
            new_key = self._cg_key_entry.get().strip()
        else:
            new_key = self._binance_key_entry.get().strip()

        # حذف placeholder
        if new_key.startswith("Optional"):
            new_key = ""

        has_changes = (
            new_key != (self.app.api_key or "")
            or source != self._prev_source
        )

        if has_changes:
            return self.ask_confirm(
                "Unsaved Changes",
                "You have unsaved changes. Close without saving?",
            )
        return True