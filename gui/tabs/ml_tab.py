# gui/tabs/ml_tab.py
import tkinter as tk
from tkinter import ttk
import logging
import threading

log = logging.getLogger(__name__)


class MLTab(ttk.Frame):
    """تب یادگیری ماشین"""

    def __init__(self, parent, app=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.app = app
        self._build()

    def _build(self):
        # ─── Header ───
        hdr = ttk.Frame(self)
        hdr.pack(fill="x", padx=10, pady=8)

        ttk.Label(
            hdr,
            text="🤖 Machine Learning Panel",
            font=("Segoe UI", 14, "bold"),
        ).pack(side="left")

        ttk.Button(
            hdr,
            text="🔄 Train Model",
            command=self._train,
        ).pack(side="right", padx=4)

        ttk.Button(
            hdr,
            text="📊 Predict",
            command=self._predict,
        ).pack(side="right", padx=4)

        # ─── Status ───
        self.status_var = tk.StringVar(value="آماده — مدلی بارگذاری نشده")
        ttk.Label(self, textvariable=self.status_var, foreground="gray").pack(
            anchor="w", padx=12
        )

        # ─── Progress ───
        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=10, pady=4)

        # ─── Notebook داخلی ───
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=6)

        # Tab 1 — آموزش
        self._train_tab(nb)
        # Tab 2 — نتایج
        self._results_tab(nb)
        # Tab 3 — تاریخچه
        self._history_tab(nb)

    # ── Tab آموزش ──────────────────────────────────────────
    def _train_tab(self, nb):
        frm = ttk.Frame(nb)
        nb.add(frm, text="⚙️ تنظیمات آموزش")

        opts = ttk.LabelFrame(frm, text="پارامترها", padding=10)
        opts.pack(fill="x", padx=10, pady=8)

        rows = [
            ("الگوریتم:", ["Random Forest", "XGBoost", "LSTM", "SVM"]),
            ("بازه زمانی:", ["1h", "4h", "1d", "1w"]),
            ("دوره آموزش:", ["30 روز", "60 روز", "90 روز", "180 روز"]),
        ]
        self._algo_var = tk.StringVar(value="Random Forest")
        self._tf_var = tk.StringVar(value="4h")
        self._period_var = tk.StringVar(value="90 روز")
        vars_ = [self._algo_var, self._tf_var, self._period_var]

        for i, (label, choices) in enumerate(rows):
            ttk.Label(opts, text=label).grid(row=i, column=0, sticky="w", pady=3)
            cb = ttk.Combobox(opts, values=choices, textvariable=vars_[i], width=18)
            cb.grid(row=i, column=1, sticky="w", padx=8, pady=3)

        # Feature selection
        feat = ttk.LabelFrame(frm, text="ویژگی‌ها", padding=10)
        feat.pack(fill="x", padx=10, pady=4)

        self._feat_vars = {}
        features = ["RSI", "MACD", "Bollinger Bands", "Volume", "EMA", "ATR", "OBV"]
        for i, f in enumerate(features):
            v = tk.BooleanVar(value=True)
            self._feat_vars[f] = v
            ttk.Checkbutton(feat, text=f, variable=v).grid(
                row=i // 3, column=i % 3, sticky="w", padx=6, pady=2
            )

    # ── Tab نتایج ──────────────────────────────────────────
    def _results_tab(self, nb):
        frm = ttk.Frame(nb)
        nb.add(frm, text="📈 نتایج")

        cols = ("symbol", "signal", "confidence", "target", "stop")
        self.result_tree = ttk.Treeview(frm, columns=cols, show="headings", height=15)
        headers = {
            "symbol": "ارز",
            "signal": "سیگنال",
            "confidence": "اطمینان %",
            "target": "هدف",
            "stop": "استاپ",
        }
        for c, h in headers.items():
            self.result_tree.heading(c, text=h)
            self.result_tree.column(c, width=100, anchor="center")

        sb = ttk.Scrollbar(frm, orient="vertical", command=self.result_tree.yview)
        self.result_tree.configure(yscrollcommand=sb.set)
        self.result_tree.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8)

    # ── Tab تاریخچه ────────────────────────────────────────
    def _history_tab(self, nb):
        frm = ttk.Frame(nb)
        nb.add(frm, text="📋 تاریخچه")

        self.log_text = tk.Text(frm, wrap="word", state="disabled", height=20)
        sb = ttk.Scrollbar(frm, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=8)
        sb.pack(side="right", fill="y", pady=8)

        self._log("سیستم یادگیری ماشین آماده است.\n")

    # ── توابع ──────────────────────────────────────────────
    def _log(self, msg: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _train(self):
        self.status_var.set("⏳ در حال آموزش مدل...")
        self.progress.start(10)
        threading.Thread(target=self._do_train, daemon=True).start()

    def _do_train(self):
        import time
        time.sleep(2)  # جای واقعی: train مدل
        self.after(0, self._train_done)

    def _train_done(self):
        self.progress.stop()
        algo = self._algo_var.get()
        self.status_var.set(f"✅ مدل {algo} با موفقیت آموزش دید")
        self._log(f"[آموزش] مدل {algo} — {self._tf_var.get()} — {self._period_var.get()} کامل شد.\n")

    def _predict(self):
        self.status_var.set("🔮 در حال پیش‌بینی...")
        self.progress.start(10)
        threading.Thread(target=self._do_predict, daemon=True).start()

    def _do_predict(self):
        import time
        time.sleep(1)
        self.after(0, self._predict_done)

    def _predict_done(self):
        self.progress.stop()
        self.status_var.set("✅ پیش‌بینی انجام شد")
        # نمونه داده
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        sample = [
            ("BTC", "LONG 🟢", "78%", "$72,000", "$65,000"),
            ("ETH", "LONG 🟢", "65%", "$3,800", "$3,200"),
            ("SOL", "SHORT 🔴", "55%", "$120", "$145"),
        ]
        for row in sample:
            self.result_tree.insert("", "end", values=row)