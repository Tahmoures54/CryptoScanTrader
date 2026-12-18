# source/gui/dialogs/premium_window.py
"""
PremiumWindow v2.3 — Adjusted Pricing Edition

Changes:
  - Updated plan prices to reflect true value:
    1 Month: 39 USDT
    3 Months: 99 USDT (15% off)
    12 Months: 299 USDT (36% off)
  - Updated ROI calculation to match new annual plan cost.
  - Kept all v2.2 fixes and sales-optimized layout.
"""
from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional, Tuple
import tkinter as tk
from tkinter import messagebox, ttk

from core.config import (WALLET_ADDRESS, DAILY_FREE_REFRESH_LIMIT, PLAN_PRICE_MAP, AMOUNT_TOLERANCE)
from core.user_status import (
    get_status_summary,
    verify_usdt_transaction,
)
from gui.dialogs.base_dialog import BaseDialog
from gui.ui_theme import Theme

logger = logging.getLogger(__name__)
T = Theme

try:
    import qrcode
    from PIL import Image, ImageTk
    _HAS_QR = True
except ImportError:
    _HAS_QR = False


# ══════════════════════════════════════════════════════════════
# ✅ FIX: تبدیل ایمن مقادیر padding به int
# ══════════════════════════════════════════════════════════════

def _px(value) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        logger.warning("_px: could not convert %r to int, using 0", value)
        return 0


def _pad(a, b=None):
    if b is None:
        return _px(a)
    return (_px(a), _px(b))


# ══════════════════════════════════════════════════════════════
# Plan Definitions (UPDATED PRICING)
# ══════════════════════════════════════════════════════════════

_PLANS: List[Tuple[str, int, float, str]] = [
    (f"1 Month — {PLAN_PRICE_MAP[1]:.0f} USDT", 1, PLAN_PRICE_MAP[1], ""),
    (f"3 Months — {PLAN_PRICE_MAP[3]:.0f} USDT", 3, PLAN_PRICE_MAP[3], "Popular"),
    (f"12 Months — {PLAN_PRICE_MAP[12]:.0f} USDT", 12, PLAN_PRICE_MAP[12], "Best value"),
]

_PLAN_MAP: Dict[str, Tuple[int, float]] = {
    label: (months, price)
    for label, months, price, _ in _PLANS
}

# ── مقایسه Free vs Premium (unchanged) ───────────────────────
_COMPARE_ROWS: List[Tuple[str, str, str]] = [
    ("Daily Scans",          f"{DAILY_FREE_REFRESH_LIMIT} / day", "Unlimited"),
    ("Coins per Scan",       "250",                               "500+"),
    ("All 6 Strategies",     "✅",                                "✅"),
    ("20+ Indicators",       "✅",                                "✅"),
    ("Risk Assessment",      "✅",                                "✅"),
    ("Paper Trading",        "✅",                                "✅"),
    ("Backtesting",          "Limited",                           "✅ Full"),
    ("AI Trade Learner",     "✅",                                "✅"),
    ("AI Win Rate column",   "🔒 Locked",                         "✅ Unlocked"),
    ("Trading Bot",          "7-day trial",                       "✅ Unlimited"),
    ("Auto-Trade Mode",      "🔒 Locked",                         "✅ Unlocked"),
    ("AI-filtered Bot",      "🔒 Locked",                         "✅ Unlocked"),
    ("Priority Support",     "❌",                                "✅ WhatsApp"),
    ("Early Feature Access", "❌",                                "✅ v7.0"),
]

# ── Testimonials (unchanged) ─────────────────────────────────
_TESTIMONIALS: List[Tuple[str, str, str]] = [
    (
        "The Paper Trading tab showed my real win rate was 38%, not 60%. "
        "Fixed it in 2 weeks with the AI learner.",
        "Ahmad R.", "Full-time Trader • Dubai",
    ),
    (
        "Bot ran overnight, hit +6% TP on ETH. Risk engine blocked 2 High-Risk "
        "signals. Woke up profitable.",
        "Maria S.", "Software Engineer & Trader • London",
    ),
    (
        "Learning Dashboard showed I always lost when RSI > 72. "
        "That one insight saved me thousands.",
        "Layla M.", "Quant Trader • Beirut",
    ),
]

# ── Features (unchanged) ─────────────────────────────────────
_FEATURES: List[str] = [
    "Higher market-scan allowance and broader coin coverage",
    "Premium backtesting and AI-assisted trade-learning tools",
    "Additional trading-bot and automation capabilities",
]

# ── ROI Rows (UPDATED with new pricing) ──────────────────────
_ROI_ROWS: List[Tuple[str, str, str]] = [
    ("Average losing trade (no system)",    "−$85",      "DANGER"),
    ("Bad trades per month (typical)",      "×4",        "NEUTRAL"),
    ("Annual loss from avoidable mistakes", "−$1,020",   "DANGER"),
    ("AI blocks ~40% of bad trades",        "+$408 saved","SUCCESS"),
    ("Backtest win rate improvement",       "+$612/yr",  "SUCCESS"),
    ("Annual Premium cost (12‑month plan)", "−$299/yr",  "MUTED"),
    ("Net annual benefit",                  "≈ +$721",   "SUCCESS"),
]


# ══════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════

def _call_safe(obj, method: str) -> None:
    try:
        getattr(obj, method)()
    except Exception as exc:
        logger.debug("Could not call %s: %s", method, exc)


def _get_user_summary(app) -> dict:
    device_id = getattr(app, "device_id", None)
    try:
        return get_status_summary(device_id=device_id)
    except Exception as exc:
        logger.error("_get_user_summary failed: %s", exc)
        return {}


def _roi_color(tag: str) -> str:
    return {
        "DANGER":  T.DANGER_DARK,
        "SUCCESS": T.SUCCESS_DARK,
        "MUTED":   T.TEXT_MUTED,
        "NEUTRAL": T.TEXT_PRIMARY,
    }.get(tag, T.TEXT_SECONDARY)


# ══════════════════════════════════════════════════════════════
# PremiumWindow
# ══════════════════════════════════════════════════════════════

class PremiumWindow(BaseDialog):
    def __init__(self, parent: tk.Widget, app) -> None:
        super().__init__(
            parent, app,
            title="Premium plan and payment",
            width=680, height=820,
            resizable=(False, True),
            min_size=(600, 780),
        )

        self._qr_photo: Optional[ImageTk.PhotoImage] = None
        self._verifying = False
        self._plan_var = tk.StringVar(value=_PLANS[0][0])

        # One page, one sequence: status -> plan -> payment -> verification.
        canvas = tk.Canvas(self.body, bg=T.BG_APP, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self.body, orient="vertical", command=canvas.yview)
        content = tk.Frame(canvas, bg=T.BG_APP)
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=content, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        tk.Label(
            content, text="Choose a Premium plan",
            font=T.font(size=T.FONT_LG, weight="bold"),
            bg=T.BG_APP, fg=T.TEXT_PRIMARY,
        ).pack(anchor="w", padx=_px(T.PAD_LG), pady=_pad(T.PAD_MD, 2))
        tk.Label(
            content,
            text="Pay with USDT on TRON (TRC20). The application checks the public blockchain explorer and stores activation locally. This low-cost approach is not tamper-proof.",
            font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.TEXT_SECONDARY,
            wraplength=620, justify="left",
        ).pack(anchor="w", padx=_px(T.PAD_LG), pady=_pad(0, T.PAD_SM))

        self._build_status_banner(content)
        self._build_features_section(content)
        self._build_plan_section(content)
        self._build_steps_section(content)
        self._build_wallet_section(content)
        self._build_tx_section(content)

        tk.Label(
            content,
            text="Important: replay protection applies only to this installation. Reinstallation or local modification can bypass it. Keep your transaction receipt.",
            font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.TEXT_MUTED,
            wraplength=620, justify="left",
        ).pack(anchor="w", padx=_px(T.PAD_LG), pady=_pad(0, T.PAD_MD))

        self._add_separator()
        self._build_footer_buttons()
        self._plan_var.trace_add("write", lambda *_: self._update_price())
        self._update_price()
    @property
    def _win(self) -> tk.Widget:
        for attr in ("dlg", "window", "root"):
            w = getattr(self, attr, None)
            if w is not None:
                return w
        return self.body

    # ══════════════════════════════════════════════════════════
    # TAB 1 — Why Upgrade?
    # ══════════════════════════════════════════════════════════

    def _build_upgrade_tab(self) -> None:
        canvas    = tk.Canvas(self._tab_upgrade, bg=T.BG_APP, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self._tab_upgrade, orient="vertical", command=canvas.yview)
        scroll_frame = tk.Frame(canvas, bg=T.BG_APP)

        scroll_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.bind(
            "<MouseWheel>",
            lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"),
        )

        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        self._build_status_banner(scroll_frame)
        self._build_features_section(scroll_frame)

    def _build_status_banner(self, parent: tk.Widget) -> None:
        summary = _get_user_summary(self.app)
        if summary.get("is_premium"):
            days = summary.get("plan_days_left")
            raw_plan = summary.get("plan", "Premium")
            if raw_plan.endswith("months"):
                month_count = raw_plan[:-6]
                plan_label = (
                    f"{month_count} month" if month_count == "1"
                    else f"{month_count} months"
                )
            else:
                plan_label = raw_plan.title()
            text = f"Premium active: {plan_label}"
            if days is not None:
                text += f" · {days} day(s) remaining"
            color, bg = T.SUCCESS_DARK, T.SUCCESS_BG
        else:
            used = summary.get("refresh_count", 0)
            text = f"Free access · {used}/{DAILY_FREE_REFRESH_LIMIT} daily scans remaining"
            color, bg = T.TEXT_SECONDARY, T.BG_PANEL

        bar = tk.Frame(parent, bg=bg, pady=_px(T.PAD_SM))
        bar.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_SM))
        tk.Label(
            bar, text=text, font=T.font(size=T.FONT_SM, weight="bold"),
            bg=bg, fg=color,
        ).pack(padx=_px(T.PAD_XL))

        # Scanner and bot trials are separate entitlements.
        trial_lines = []
        if summary.get("trial_active"):
            trial_lines.append(
                f"Scanner trial: {summary.get('trial_days_left', '—')} day(s) remaining"
            )
        if summary.get("bot_trial_active"):
            trial_lines.append(
                f"Trading bot trial: {summary.get('bot_trial_days_left', '—')} day(s) remaining"
            )
        if trial_lines:
            tk.Label(
                parent, text="   ·   ".join(trial_lines),
                font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.INFO_DARK,
                wraplength=600, justify="left",
            ).pack(anchor="w", padx=_px(T.PAD_LG), pady=_pad(0, T.PAD_SM))

    def _build_urgency_banner(self, parent: tk.Widget) -> None:
        summary = _get_user_summary(self.app)
        if summary.get("is_premium"):
            return

        if summary.get("trial_active"):
            days = summary.get("trial_days_left", 0)
            msg  = (
                f"⏰  Your FREE trial expires in {days} day(s). "
                "Upgrade now to keep full access."
            )
        else:
            msg = (
                "⚡  95% of retail traders lose because they lack a system. "
                "Don't be one of them."
            )

        banner = tk.Frame(parent, bg="#B91C1C", pady=_px(T.PAD_SM))
        banner.pack(fill="x", pady=_pad(0, T.PAD_MD))

        tk.Label(
            banner,
            text=msg,
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg="#B91C1C", fg="#FFFFFF",
            wraplength=580, justify="center",
        ).pack(padx=_px(T.PAD_XL))

    def _build_features_section(self, parent: tk.Widget) -> None:
        card = tk.Frame(
            parent, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        card.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_SM))

        tk.Label(
            card,
            text="🚀  What You Unlock with Premium",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM),
            anchor="w",
        ).pack(fill="x")

        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_XL), pady=_px(T.PAD_MD))

        half = len(_FEATURES) // 2 + len(_FEATURES) % 2
        col1 = tk.Frame(inner, bg=T.BG_PANEL)
        col2 = tk.Frame(inner, bg=T.BG_PANEL)
        col1.pack(side="left", fill="x", expand=True)
        col2.pack(side="left", fill="x", expand=True)

        for i, feat in enumerate(_FEATURES):
            col = col1 if i < half else col2
            tk.Label(
                col,
                text=feat,
                font=T.font(size=T.FONT_XS),
                bg=T.BG_PANEL, fg=T.TEXT_SECONDARY,
                anchor="w", justify="left",
            ).pack(anchor="w", pady=1)

    def _build_roi_section(self, parent: tk.Widget) -> None:
        card = tk.Frame(
            parent, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        card.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_SM))

        tk.Label(
            card,
            text="💰  The Real Cost of NOT Going Premium",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg="#FFF8E1", fg="#92400E",
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM),
            anchor="w",
        ).pack(fill="x")

        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_XL), pady=_px(T.PAD_MD))

        for i, (label, value, color_tag) in enumerate(_ROI_ROWS):
            row_bg = T.BG_PANEL if i % 2 == 0 else T.BG_ROW_ALT
            row    = tk.Frame(inner, bg=row_bg)
            row.pack(fill="x")

            tk.Label(
                row,
                text=label,
                font=T.font(size=T.FONT_XS),
                bg=row_bg, fg=T.TEXT_SECONDARY,
                anchor="w", width=38,
            ).pack(side="left", padx=_pad(0, T.PAD_SM))

            tk.Label(
                row,
                text=value,
                font=T.font(size=T.FONT_XS, weight="bold"),
                bg=row_bg, fg=_roi_color(color_tag),
                anchor="e",
            ).pack(side="right", padx=_px(T.PAD_SM))

    def _build_testimonials(self, parent: tk.Widget) -> None:
        card = tk.Frame(
            parent, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        card.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_SM))

        tk.Label(
            card,
            text="💬  What Traders Are Saying",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM),
            anchor="w",
        ).pack(fill="x")

        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_XL), pady=_px(T.PAD_MD))

        for quote, name, role in _TESTIMONIALS:
            t_frame = tk.Frame(
                inner, bg=T.BG_APP,
                highlightthickness=1, highlightbackground=T.BORDER,
            )
            t_frame.pack(fill="x", pady=_px(T.PAD_XS))

            tk.Label(
                t_frame,
                text=f'"{quote}"',
                font=T.font(size=T.FONT_XS),
                bg=T.BG_APP, fg=T.TEXT_SECONDARY,
                wraplength=560, justify="left",
                padx=_px(T.PAD_MD),
                pady=_px(T.PAD_SM),
            ).pack(anchor="w")

            tk.Label(
                t_frame,
                text=f"— {name}  |  {role}",
                font=T.font(size=T.FONT_XS, weight="bold"),
                bg=T.BG_APP, fg=T.TEXT_MUTED,
                padx=_px(T.PAD_MD),
                pady=_px(T.PAD_SM),
            ).pack(anchor="e")

    def _build_upgrade_cta(self, parent: tk.Widget) -> None:
        cta = tk.Frame(parent, bg=T.BG_APP)
        cta.pack(fill="x", padx=_px(T.PAD_MD), pady=_px(T.PAD_MD))

        tk.Button(
            cta,
            text="💎  Upgrade Now — Start in 60 Seconds",
            font=T.font(size=T.FONT_MD, weight="bold"),
            bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY,
            activebackground=T.PRIMARY_DARK,
            activeforeground=T.TEXT_ON_PRIMARY,
            relief="flat", cursor="hand2",
            padx=_px(T.PAD_2XL), pady=_px(T.PAD_MD), bd=0,
            command=lambda: self._nb.select(2),
        ).pack(fill="x")

        tk.Label(
            cta,
            text=(
                "Premium checkout is temporarily unavailable. "
                "Do not send USDT until the subscription service is live."
            ),
            font=T.font(size=T.FONT_XS),
            bg=T.BG_APP, fg=T.TEXT_MUTED,
        ).pack(pady=_pad(T.PAD_XS, 0))

    # ══════════════════════════════════════════════════════════
    # TAB 2 — Compare Plans
    # ══════════════════════════════════════════════════════════

    def _build_compare_tab(self) -> None:
        outer = tk.Frame(self._tab_compare, bg=T.BG_APP)
        outer.pack(fill="both", expand=True, padx=_px(T.PAD_MD), pady=_px(T.PAD_MD))

        tk.Label(
            outer,
            text="Free vs Premium — Every Feature Compared",
            font=T.font(size=T.FONT_MD, weight="bold"),
            bg=T.BG_APP, fg=T.TEXT_PRIMARY,
        ).pack(pady=_pad(0, T.PAD_MD))

        table_frame = tk.Frame(
            outer, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        table_frame.pack(fill="both", expand=True)

        header = tk.Frame(table_frame, bg=T.PRIMARY_GHOST)
        header.pack(fill="x")

        for text, width in [("Feature", 25), ("Free", 12), ("⭐ Premium", 14)]:
            tk.Label(
                header,
                text=text,
                font=T.font(size=T.FONT_SM, weight="bold"),
                bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
                width=width, anchor="center",
                pady=_px(T.PAD_SM),
            ).pack(side="left")

        for i, (feature, free_val, prem_val) in enumerate(_COMPARE_ROWS):
            row_bg = T.BG_PANEL if i % 2 == 0 else T.BG_ROW_ALT
            row    = tk.Frame(table_frame, bg=row_bg)
            row.pack(fill="x")

            tk.Label(
                row, text=feature,
                font=T.font(size=T.FONT_XS),
                bg=row_bg, fg=T.TEXT_SECONDARY,
                width=25, anchor="w",
                padx=_px(T.PAD_SM),
            ).pack(side="left")

            free_color = (
                T.SUCCESS_DARK if free_val == "✅"
                else T.DANGER_DARK if ("🔒" in free_val or free_val == "❌")
                else T.TEXT_SECONDARY
            )
            tk.Label(
                row, text=free_val,
                font=T.font(size=T.FONT_XS),
                bg=row_bg, fg=free_color,
                width=12, anchor="center",
            ).pack(side="left")

            prem_color = T.SUCCESS_DARK if "✅" in prem_val else T.PRIMARY
            tk.Label(
                row, text=prem_val,
                font=T.font(size=T.FONT_XS, weight="bold"),
                bg=row_bg, fg=prem_color,
                width=14, anchor="center",
            ).pack(side="left")

        self._build_price_cards(outer)

    def _build_price_cards(self, parent: tk.Widget) -> None:
        tk.Label(
            parent,
            text="Choose Your Plan",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.BG_APP, fg=T.TEXT_PRIMARY,
        ).pack(pady=_pad(T.PAD_LG, T.PAD_SM))

        cards_row = tk.Frame(parent, bg=T.BG_APP)
        cards_row.pack(fill="x")

        for label, months, price, badge in _PLANS:
            is_popular = (months == 3)
            card_bg    = T.PRIMARY_GHOST if is_popular else T.BG_PANEL
            card       = tk.Frame(
                cards_row,
                bg=card_bg,
                highlightthickness=2,
                highlightbackground=T.GOLD if is_popular else T.BORDER,
            )
            card.pack(side="left", expand=True, fill="x", padx=_px(T.PAD_SM))

            if badge:
                tk.Label(
                    card, text=badge,
                    font=T.font(size=T.FONT_XS, weight="bold"),
                    bg=T.GOLD if is_popular else T.PRIMARY,
                    fg="#FFFFFF",
                    padx=_px(T.PAD_SM), pady=2,
                ).pack(fill="x")

            tk.Label(
                card,
                text=f"{months} Month{'s' if months > 1 else ''}",
                font=T.font(size=T.FONT_SM, weight="bold"),
                bg=card_bg, fg=T.TEXT_PRIMARY,
            ).pack(pady=_pad(T.PAD_SM, 0))

            tk.Label(
                card,
                text=f"{price:.0f} USDT",
                font=T.font(size=T.FONT_LG, weight="bold"),
                bg=card_bg, fg=T.PRIMARY,
            ).pack()

            if months > 1:
                per_month = price / months
                tk.Label(
                    card,
                    text=f"{per_month:.2f} USDT / month",
                    font=T.font(size=T.FONT_XS),
                    bg=card_bg, fg=T.SUCCESS_DARK,
                ).pack()

            tk.Button(
                card,
                text="Select →",
                font=T.font(size=T.FONT_XS, weight="bold"),
                bg=T.PRIMARY        if is_popular else T.BG_APP,
                fg=T.TEXT_ON_PRIMARY if is_popular else T.PRIMARY,
                relief="flat", cursor="hand2",
                padx=_px(T.PAD_MD), pady=_px(T.PAD_XS), bd=0,
                command=lambda lbl=label: self._select_plan_and_go(lbl),
            ).pack(pady=_px(T.PAD_SM))

    def _select_plan_and_go(self, label: str) -> None:
        self._plan_var.set(label)

    # ══════════════════════════════════════════════════════════
    # TAB 3 — Pay & Activate
    # ══════════════════════════════════════════════════════════

    def _build_payment_tab(self) -> None:
        canvas    = tk.Canvas(self._tab_payment, bg=T.BG_APP, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self._tab_payment, orient="vertical", command=canvas.yview)
        scroll_frame = tk.Frame(canvas, bg=T.BG_APP)

        scroll_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.bind(
            "<MouseWheel>",
            lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"),
        )

        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        self._build_plan_section(scroll_frame)
        self._build_wallet_section(scroll_frame)
        self._build_steps_section(scroll_frame)
        self._build_tx_section(scroll_frame)

    def _build_plan_section(self, parent: tk.Widget) -> None:
        section = tk.Frame(
            parent, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        section.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(T.PAD_MD, T.PAD_SM))

        tk.Label(
            section,
            text="💎  Select Plan",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM),
            anchor="w",
        ).pack(fill="x")

        inner = tk.Frame(section, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_XL), pady=_px(T.PAD_SM))

        for label, months, price, badge in _PLANS:
            row = tk.Frame(inner, bg=T.BG_PANEL)
            row.pack(fill="x", pady=2)

            tk.Radiobutton(
                row,
                text=label,
                variable=self._plan_var,
                value=label,
                font=T.font(size=T.FONT_SM),
                bg=T.BG_PANEL, fg=T.TEXT_PRIMARY,
                selectcolor=T.PRIMARY_GHOST,
                activebackground=T.BG_PANEL,
                cursor="hand2",
            ).pack(side="left")

            if badge:
                tk.Label(
                    row, text=badge,
                    font=T.font(size=T.FONT_XS, weight="bold"),
                    bg=T.PRIMARY_LIGHTER, fg=T.PRIMARY_DARK,
                    padx=_px(T.PAD_SM), pady=1,
                ).pack(side="left", padx=_px(T.PAD_SM))

        self._price_lbl = tk.Label(
            inner, text="",
            font=T.font(size=T.FONT_LG, weight="bold"),
            bg=T.BG_PANEL, fg=T.PRIMARY,
        )
        self._price_lbl.pack(pady=_pad(T.PAD_SM, 0))

    def _build_steps_section(self, parent: tk.Widget) -> None:
        card = tk.Frame(
            parent, bg=T.BG_PANEL,
            highlightthickness=1, highlightbackground=T.BORDER,
        )
        card.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_SM))

        tk.Label(
            card,
            text="📋  How to Pay — 4 Steps",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM),
            anchor="w",
        ).pack(fill="x")

        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_XL), pady=_px(T.PAD_MD))

        steps = [
            ("1", "Copy the wallet address below"),
            ("2", "Send exact USDT amount (TRC20 network only)"),
            ("3", "Copy the TX hash from your wallet or TronScan"),
            ("4", "Paste hash below and click Verify & Activate"),
        ]
        for num, text in steps:
            row = tk.Frame(inner, bg=T.BG_PANEL)
            row.pack(fill="x", pady=2)

            tk.Label(
                row, text=num,
                font=T.font(size=T.FONT_SM, weight="bold"),
                bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY,
                width=2,
            ).pack(side="left", padx=_pad(0, T.PAD_SM))

            tk.Label(
                row, text=text,
                font=T.font(size=T.FONT_XS),
                bg=T.BG_PANEL, fg=T.TEXT_SECONDARY,
            ).pack(side="left", anchor="w")

    def _build_wallet_section(self, parent: tk.Widget) -> None:
        card = tk.Frame(parent, bg=T.BG_PANEL, highlightthickness=1, highlightbackground=T.BORDER)
        card.pack(fill="x", padx=_px(T.PAD_MD), pady=_pad(0, T.PAD_MD))
        tk.Label(
            card, text="USDT payment address (TRC20)",
            font=T.font(size=T.FONT_SM, weight="bold"),
            bg=T.PRIMARY_GHOST, fg=T.PRIMARY_DARK,
            padx=_px(T.PAD_MD), pady=_px(T.PAD_SM), anchor="w",
        ).pack(fill="x")
        inner = tk.Frame(card, bg=T.BG_PANEL)
        inner.pack(fill="x", padx=_px(T.PAD_MD), pady=_px(T.PAD_MD))
        tk.Label(
            inner, text=WALLET_ADDRESS or "Payment wallet is not configured",
            font=("Consolas", 9), bg=T.BG_APP, fg=T.TEXT_PRIMARY,
            wraplength=500, justify="left", padx=_px(T.PAD_SM), pady=_px(T.PAD_SM),
        ).pack(fill="x")
        if WALLET_ADDRESS:
            tk.Button(
                inner, text="Copy wallet address",
                command=lambda: (self._win.clipboard_clear(), self._win.clipboard_append(WALLET_ADDRESS)),
                relief="flat", cursor="hand2",
            ).pack(anchor="e", pady=_pad(T.PAD_XS, 0))
        tk.Label(
            inner,
            text="Send the exact amount shown for the selected plan using USDT on TRON (TRC20) only. Transfers on other networks or in other tokens cannot be credited.",
            font=T.font(size=T.FONT_XS), bg=T.BG_PANEL, fg=T.TEXT_SECONDARY,
            wraplength=580, justify="left",
        ).pack(anchor="w", pady=_pad(T.PAD_SM, 0))

    def _build_qr(self, parent: tk.Frame) -> None:
        if not _HAS_QR or not WALLET_ADDRESS:
            tk.Label(
                parent,
                text="QR\nUnavailable",
                font=T.font(size=T.FONT_XS),
                bg=T.PRIMARY_GHOST, fg=T.TEXT_MUTED,
                width=10, height=5,
            ).pack()
            return

        try:
            resample = getattr(getattr(Image, "Resampling", None), "LANCZOS", getattr(Image, "LANCZOS", 1))
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=4,
                border=2,
            )
            qr.add_data(WALLET_ADDRESS)
            qr.make(fit=True)
            img = qr.make_image(fill_color=T.PRIMARY_DARKER, back_color="white")
            img = img.resize((100, 100), resample)
            self._qr_photo = ImageTk.PhotoImage(img)

            tk.Label(parent, image=self._qr_photo, bg=T.BG_PANEL, relief="solid", bd=1).pack()
            tk.Label(parent, text="Scan to copy", font=T.font(size=T.FONT_XS),
                     bg=T.BG_PANEL, fg=T.TEXT_MUTED).pack(pady=_pad(2, 0))

        except Exception as exc:
            logger.warning("QR generation failed: %s", exc)
            tk.Label(parent, text="QR\nUnavailable", font=T.font(size=T.FONT_XS),
                     bg=T.PRIMARY_GHOST, fg=T.TEXT_MUTED, width=10, height=5).pack()

    def _build_tx_section(self, parent: tk.Widget) -> None:
        tk.Label(
            parent, text="After the transfer is confirmed, paste its 64-character transaction hash:",
            font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.TEXT_SECONDARY,
            wraplength=600, justify="left",
        ).pack(anchor="w", padx=_px(T.PAD_LG), pady=_pad(0, T.PAD_XS))
        self._tx_entry = ttk.Entry(parent)
        self._tx_entry.pack(fill="x", padx=_px(T.PAD_LG), pady=_pad(0, T.PAD_MD))

    def _update_price(self) -> None:
        months, price = _PLAN_MAP.get(self._plan_var.get(), (0, 0.0))
        if months and hasattr(self, "_price_lbl"):
            self._price_lbl.config(text=f"Plan price: {price:.0f} USDT")

    def _build_footer_buttons(self) -> None:
        action = tk.Frame(self.footer, bg=T.BG_APP)
        action.pack(fill="x", expand=True, pady=_px(T.PAD_SM))
        self._verify_btn = tk.Button(
            action, text="Verify payment & Activate Premium",
            font=T.font(size=T.FONT_MD, weight="bold"),
            bg=T.PRIMARY, fg=T.TEXT_ON_PRIMARY, relief="flat",
            state="normal" if WALLET_ADDRESS else "disabled",
            cursor="hand2", command=self._verify_and_activate,
            padx=_px(T.PAD_2XL), pady=_px(T.PAD_MD), bd=0,
        )
        self._verify_btn.pack(side="top", fill="x")
        tk.Label(
            action,
            text="No server account or recurring hosting is used. Local activation is convenient, not tamper-proof.",
            font=T.font(size=T.FONT_XS), bg=T.BG_APP, fg=T.TEXT_MUTED,
            wraplength=620, justify="center",
        ).pack(pady=_pad(T.PAD_XS, 0))
        self._progress = ttk.Progressbar(action, mode="indeterminate", length=300)

    def _verify_and_activate(self) -> None:
        if self._verifying:
            return
        tx_hash = self._tx_entry.get().strip() if hasattr(self, "_tx_entry") else ""
        months, _price = _PLAN_MAP.get(self._plan_var.get(), (0, 0.0))
        if not months:
            self.show_warning("Select a plan", "Please select a valid Premium plan.")
            return
        if not tx_hash:
            self.show_warning("Transaction hash required", "Paste the transaction hash after your transfer is confirmed.")
            return
        if not WALLET_ADDRESS:
            self.show_warning("Payment unavailable", "The configured payment wallet is missing. Do not send funds.")
            return

        self._verifying = True
        self._verify_btn.config(state="disabled", text="Checking blockchain…")
        self._progress.pack(fill="x", pady=_pad(T.PAD_SM, 0))
        self._progress.start(12)
        threading.Thread(
            target=self._verification_worker,
            args=(tx_hash, months),
            daemon=True,
            name="premium-payment-verification",
        ).start()

    def _verification_worker(self, tx_hash: str, months: int) -> None:
        try:
            ok, message = verify_usdt_transaction(
                tx_hash=tx_hash,
                months=months,
                device_id=getattr(self.app, "device_id", None),
            )
        except Exception:
            logger.exception("Premium verification worker failed.")
            ok, message = False, "Could not verify the transaction. Please try again later."
        try:
            self._win.after(0, lambda: self._on_verification_complete(ok, message))
        except Exception:
            logger.debug("Premium dialog closed before verification completed.")

    def _on_verification_complete(self, ok: bool, message: str) -> None:
        try:
            if not self._dlg_exists():
                return
            if ok:
                messagebox.showinfo("Premium activated", message, parent=self._win)
                self._tx_entry.delete(0, "end")
                self.close()
            else:
                messagebox.showwarning("Payment not activated", message, parent=self._win)
        finally:
            self._reset_verify_ui()

    def _reset_verify_ui(self) -> None:
        self._verifying = False
        try:
            self._progress.stop()
            self._progress.pack_forget()
        except Exception:
            pass
        if self._dlg_exists():
            try:
                self._verify_btn.config(state="normal", text="✅  Verify & Activate")
            except Exception:
                pass