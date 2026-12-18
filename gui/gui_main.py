# source/gui/gui_main.py
"""
Main application class for the Advanced Crypto Scanner.
Version: 6.0.6 — Dynamic Strategy Config + Binance + Refresh Queue + Price Fix
"""
from __future__ import annotations
import matplotlib
matplotlib.use("TkAgg")

import configparser
import json
import logging
import os
from pathlib import Path
import queue
import threading
import time
import webbrowser
from datetime import datetime
from tkinter.filedialog import asksaveasfilename
from typing import Any, Dict, List, Optional, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import tkinter as tk
from PIL import Image, ImageTk
from tkinter import messagebox, ttk

from core.config import (
    APP_VERSION, CATEGORIES, SIGNAL_OPTIONS, DEFAULT_ADV_LIMIT,
    API_KEY_FILE, CONFIG_FILE, CACHE_FILE, CACHE_EXPIRY_MIN,
    TRIAL_DAYS, DAILY_FREE_REFRESH_LIMIT, REFRESH_INTERVAL_MS,
)
from core.encryption import get_device_id
from core import user_status
from core.utils import resource_path, LRUCache, fmt, fmt_mcap, fmt_volume, safe_float, make_pair

from api.api_coingecko import CoinGeckoClient
from api.api_coinmarketcap import CoinMarketCapClient
from api.api_tronscan import TronscanClient

from analysis.indicators import calculate_rsi, calculate_all_indicators
from analysis.signals import apply_strategy_to_df, CONFIG as SIG_CONFIG
from analysis.risk import assess_risk_batch

from gui.ui_theme import ModernTheme
from gui.ui_factory import UIFactory
from gui.gui_helpers import center_window
from gui.signal_performance_window import SignalPerformanceWindow

from gui.dialogs.note_window import NoteWindow
from gui.dialogs.settings_window import SettingsWindow
from gui.dialogs.premium_window import PremiumWindow
from gui.dialogs.bot_panel import TradingBotPanel

from learning.learner import TradeLearner
from learning.analyzer import FailureAnalyzer
from learning.dashboard import LearningDashboard
from learning.opportunity_learning import OpportunityLearning

from signal_tracker import SignalTracker

# Binance data provider
from binance_data_provider import build_binance_dataframe

logger = logging.getLogger(__name__)

# ── Signal Quality Map ──────────────────────────────────────────────────
QUALITY_MAP = {
    "Low (more signals)":    (0.01, 10),
    "Medium (balanced)":     (0.35, 50),
    "High (fewer, safer)":   (0.60, 65),
}

class CryptoScannerApp:
    APP_VERSION = APP_VERSION
    CATEGORIES = CATEGORIES
    SIGNAL_OPTIONS = SIGNAL_OPTIONS

    _COLS_FULL = [
        "#", "Rank", "Name", "Symbol", "Price", "1h %", "24h %", "7d %",
        "Pullback %", "RSI", "MACD", "BB Width %", "Stoch %K", "Stoch %D",
        "ADX", "Tx Volume", "Active Addr", "Turnover %", "Market Cap",
        "Signal", "Risk", "AI Win %", "BOT", "LINK", "TV",
    ]
    _COLS_SIMPLE = [
        "#", "Rank", "Name", "Symbol", "Price", "24h %",
        "Market Cap", "Signal", "Risk", "AI Win %", "BOT", "LINK", "TV",
    ]
    _COL_WIDTHS = {
        "#": 50, "Rank": 60, "Name": 140, "Symbol": 80, "Price": 100,
        "1h %": 70, "24h %": 70, "7d %": 70, "Pullback %": 80,
        "RSI": 60, "MACD": 80, "BB Width %": 80, "Stoch %K": 70,
        "Stoch %D": 70, "ADX": 60, "Tx Volume": 90, "Active Addr": 90,
        "Turnover %": 80, "Market Cap": 110, "Signal": 100, "Risk": 80,
        "AI Win %": 85, "BOT": 70, "LINK": 60, "TV": 50,
    }

    def __init__(self, root: tk.Tk):
        self.root = root
        self.theme = ModernTheme()
        self.ui_factory = UIFactory(self)

        self.api_key: str = self._load_api_key()
        self.data_df: pd.DataFrame = pd.DataFrame()
        self.filtered_df: pd.DataFrame = pd.DataFrame()
        self.latest_signals: List[Dict[str, Any]] = []
        self.last_global_metrics: Optional[Dict] = None

        self.trading_bot = None
        self.trading_bot_lock = threading.RLock()
        self._bot_quote_cache: Optional[str] = None
        
        # FIX: Path to bot_config.json to read strategy dynamically
        self._bot_config_path = os.path.join("data", "bot_config.json")
        if not os.path.exists(self._bot_config_path):
            self._bot_config_path = "bot_config.json" # Fallback

        self._refresh_lock = threading.Lock()
        self._refresh_in_progress: bool = False
        self._pending_refresh: bool = False
        self._ui_callbacks = queue.Queue()
        self._ui_dispatch_job: Optional[str] = None
        self._ui_dispatch_stopped = False

        self.enable_advanced_var = tk.BooleanVar(value=False)
        self.enable_risk_var     = tk.BooleanVar(value=True)
        self.simple_mode_var     = tk.BooleanVar(value=False)
        self.auto_refresh_var    = tk.BooleanVar(value=True)
        self.api_source_var      = tk.StringVar(value="Auto (Recommended)")
        self.adv_limit_var       = tk.IntVar(value=DEFAULT_ADV_LIMIT)
        self.email_alert_var     = tk.StringVar(value="")
        self.signal_quality_var  = tk.StringVar(value="Medium (balanced)")

        self._load_settings()

        self.history_cache = LRUCache(maxsize=200)
        self.device_id     = get_device_id()
        self.user_status   = self._load_user_status()

        from core.user_manager import UserManager
        self.user_manager = UserManager(device_id=self.device_id)

        self.learner       = TradeLearner()
        self.analyzer      = FailureAnalyzer(self.learner)
        self.signal_tracker = SignalTracker(learner=self.learner)
        self.opportunity_learning = OpportunityLearning()

        self.cg_client = CoinGeckoClient()
        self.tron_client = TronscanClient()

        try:
            self.cmc_client = CoinMarketCapClient(api_key=self.api_key)
        except (ValueError, Exception) as e:
            logger.warning("CMC client not available: %s", e)
            self.cmc_client = None

        self.remaining_time = 0
        self.ticker_running = True
        self.gainers_index, self.losers_index = 0, 0
        self._fade_image_orig: Optional[Image.Image]    = None
        self._fade_label:      Optional[tk.Label]       = None
        self._fade_photo:      Optional[ImageTk.PhotoImage] = None
        self._ticker_job:  Optional[str] = None
        self._timer_job:   Optional[str] = None
        self._fade_job:    Optional[str] = None

        self._setup_main_window()
        self.ui_factory.build_all()

        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._start_ui_dispatcher()
        self.root.after(100, self._post_init)

    def _setup_main_window(self):
        self.root.title(f"🚀 Advanced Crypto Scanner  v{self.APP_VERSION}")
        self.root.geometry("1850x950")
        self.root.minsize(1400, 700)
        try:
            ico = resource_path("app_icon.ico")
            if os.path.exists(ico):
                self.root.iconbitmap(ico)
        except Exception:
            pass

    def _post_init(self):
        if self.handle_disclaimer():
            self.update_plan_display()
            self.refresh()
            self._start_tickers()
        else:
            self.root.destroy()

    def _on_closing(self):
        self._ui_dispatch_stopped = True
        if self._ui_dispatch_job:
            try:
                self.root.after_cancel(self._ui_dispatch_job)
            except Exception:
                pass
            self._ui_dispatch_job = None
        self.ticker_running = False
        for job in (self._ticker_job, self._timer_job, self._fade_job):
            if job:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
        self.root.destroy()

    def _load_settings(self):
        cfg = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            cfg.read(CONFIG_FILE)
            if cfg.has_section("Settings"):
                self.api_source_var.set(cfg.get("Settings", "api_source", fallback="Auto (Recommended)"))
                self.enable_advanced_var.set(cfg.getboolean("Settings", "enable_advanced", fallback=False))
                self.enable_risk_var.set(cfg.getboolean("Settings", "enable_risk", fallback=True))
                self.adv_limit_var.set(cfg.getint("Settings", "adv_limit", fallback=DEFAULT_ADV_LIMIT))
                self.auto_refresh_var.set(cfg.getboolean("Settings", "auto_refresh", fallback=True))
                self.email_alert_var.set(cfg.get("Settings", "email_alert", fallback=""))
                self.signal_quality_var.set(cfg.get("Settings", "signal_quality", fallback="Medium (balanced)"))

    def _load_api_key(self) -> str:
        try:
            with open(API_KEY_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""

    def save_api_key(self, key: str):
        self.api_key = key.strip()
        try:
            with open(API_KEY_FILE, "w", encoding="utf-8") as f:
                f.write(self.api_key)
        except OSError as exc:
            logger.error("Cannot save API key: %s", exc)
        if self.api_key:
            try:
                self.cmc_client = CoinMarketCapClient(api_key=self.api_key)
            except Exception as e:
                logger.warning("CMC client still could not be created: %s", e)
                self.cmc_client = None
        else:
            self.cmc_client = None

    def save_settings(self):
        cfg = configparser.ConfigParser()
        if os.path.exists(CONFIG_FILE):
            cfg.read(CONFIG_FILE)
        if not cfg.has_section("Settings"):
            cfg.add_section("Settings")
        cfg.set("Settings", "api_source", self.api_source_var.get())
        cfg.set("Settings", "enable_advanced", str(self.enable_advanced_var.get()))
        cfg.set("Settings", "enable_risk", str(self.enable_risk_var.get()))
        cfg.set("Settings", "adv_limit", str(self.adv_limit_var.get()))
        cfg.set("Settings", "auto_refresh", str(self.auto_refresh_var.get()))
        cfg.set("Settings", "email_alert", self.email_alert_var.get())
        cfg.set("Settings", "signal_quality", self.signal_quality_var.get())
        try:
            with open(CONFIG_FILE, "w") as f:
                cfg.write(f)
        except OSError as exc:
            logger.error("Failed to save settings: %s", exc)

    def _load_user_status(self) -> dict:
        for args in [(self.device_id,), ()]:
            try:
                return user_status.load_user_status(*args)
            except (TypeError, AttributeError):
                continue
            except Exception:
                break
        return {"plan": "free", "trial_active": False, "refresh_count": 0}

    def _save_user_status(self, status: dict):
        for args in [(status, self.device_id), (status,)]:
            try:
                user_status.save_user_status(*args)
                return
            except (TypeError, AttributeError):
                continue
            except Exception as exc:
                logger.error("save_user_status failed: %s", exc)

    def _can_refresh(self) -> bool:
        for args in [(self.device_id,), ()]:
            try:
                return bool(user_status.can_refresh(*args))
            except (TypeError, AttributeError):
                continue
            except Exception:
                return False
        return False

    def _consume_refresh(self):
        for args in [(self.device_id,), ()]:
            try:
                user_status.consume_refresh(*args)
                return
            except (TypeError, AttributeError):
                continue
            except Exception:
                return

    def _show_refresh_blocked(self):
        messagebox.showwarning("Limit Reached", "Daily free refresh limit reached.\nPlease upgrade to Premium to continue.")
        self.open_premium_window()

    def _is_paid_plan_active(self, status: Optional[dict] = None) -> bool:
        """Never infer paid access from editable desktop-local subscription fields."""
        try:
            return bool(user_status.is_premium_active(status=status or self.user_status or {}))
        except Exception:
            return False

    def _has_bot_access(self) -> bool:
        for args in [(self.device_id,), ()]:
            try:
                return bool(user_status.has_bot_access(*args)
                            )
            except AttributeError:
                return self._is_paid_plan_active(self._load_user_status())
            except TypeError:
                continue
            except Exception:
                return False
        return False

    def _bot_trial_days_left(self) -> Optional[int]:
        st = self._load_user_status()
        if self._is_paid_plan_active(st):
            return None
        if not st.get("bot_trial_active"):
            return 0
        start_str = st.get("bot_trial_start")
        if not start_str:
            return None
        try:
            start = datetime.strptime(start_str, "%Y-%m-%d").date()
            return max(0, 7 - (datetime.now().date() - start).days)
        except ValueError:
            return None

    def _apply_signal_quality(self):
        quality = self.signal_quality_var.get()
        completeness, min_conf = QUALITY_MAP.get(quality, (0.35, 50))
        SIG_CONFIG["min_data_completeness"] = completeness
        SIG_CONFIG["min_confidence"] = min_conf
        logger.debug("Signal quality set to %s (completeness=%.2f, min_conf=%d)", quality, completeness, min_conf)

    def _get_active_strategy(self) -> str:
        """FIX v6.0.5: Read strategy directly from bot_config.json to avoid hardcoded 'basic'."""
        try:
            with open(self._bot_config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            return cfg.get("strategy", "composite")
        except Exception:
            return "composite" # Fallback to most powerful strategy

    def _start_ui_dispatcher(self):
        """Schedule the UI callback pump from the Tk main thread only."""
        if not self._ui_dispatch_stopped and self._ui_dispatch_job is None:
            self._ui_dispatch_job = self.root.after(40, self._drain_ui_callbacks)

    def _post_to_ui(self, callback):
        """Queue a callback without making any Tk call from a worker thread."""
        if not self._ui_dispatch_stopped:
            self._ui_callbacks.put(callback)

    def _drain_ui_callbacks(self):
        self._ui_dispatch_job = None
        if self._ui_dispatch_stopped:
            return
        for _ in range(100):
            try:
                callback = self._ui_callbacks.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                logger.exception("Queued UI callback failed")
        self._start_ui_dispatcher()

    def _restore_refresh_controls(self):
        """Restore Refresh after a failed/empty request; run on the Tk thread."""
        # A queued callback can run just before the worker's finally block.
        # Wait for the worker to release the refresh lock before retrying.
        if self._refresh_in_progress:
            self.root.after(50, self._restore_refresh_controls)
            return
        self.refresh_button.config(state="normal")
        if self._pending_refresh:
            self._pending_refresh = False
            self.root.after(100, self.refresh)

    def refresh(self):
        if self._refresh_in_progress:
            self._pending_refresh = True
            self._ui_status("⏳ Refresh already in progress — queued for next cycle…")
            return

        if self.api_source_var.get() == "CoinMarketCap":
            if not self.api_key:
                messagebox.showwarning("API Key Missing", "Please enter your CoinMarketCap API key in Settings.")
                self.open_settings()
                return
            if self.cmc_client is None:
                try:
                    self.cmc_client = CoinMarketCapClient(api_key=self.api_key)
                except Exception as e:
                    messagebox.showwarning("API Error", f"Could not initialize CMC client: {e}")
                    return

        if not self._can_refresh():
            self._show_refresh_blocked()
            return

        self._apply_signal_quality()
        # Snapshot every Tk-backed setting before the worker starts. Worker
        # threads must never read StringVar/IntVar or Entry widgets.
        try:
            fetch_count = int(self.cnt_entry.get())
        except (ValueError, AttributeError):
            fetch_count = 250
        refresh_options = {
            "api_source": self.api_source_var.get(),
            "fetch_count": fetch_count,
            "enable_risk": bool(self.enable_risk_var.get()),
            "enable_advanced": bool(self.enable_advanced_var.get()),
            "adv_limit": int(self.adv_limit_var.get()),
        }

        with self._refresh_lock:
            if self._refresh_in_progress:
                self._pending_refresh = True
                self._ui_status("⏳ Refresh already in progress — queued…")
                return
            self._refresh_in_progress = True

        self._ui_status("Refreshing…")
        self.refresh_button.config(state="disabled")
        threading.Thread(target=self._do_refresh, args=(refresh_options,), daemon=True, name="refresh-worker").start()

    def _do_refresh(self, refresh_options: Optional[Dict[str, Any]] = None):
        options = refresh_options or {}
        try:
            api_source = options.get("api_source", "Auto (Recommended)")
            fetch_count = options.get("fetch_count", 250)
            risk_enabled = options.get("enable_risk", True)
            advanced_enabled = options.get("enable_advanced", False)
            adv_limit = options.get("adv_limit", DEFAULT_ADV_LIMIT)
            strategy = self._get_active_strategy()

            if api_source in ("Binance", "Auto (Recommended)"):
                self._ui_status("Fetching top coins & indicators via Binance…")
                df = build_binance_dataframe(limit=fetch_count, max_workers=3)
                source_info = df.attrs.get("data_sources", {}) if isinstance(df, pd.DataFrame) else {}
                universe_source = source_info.get("universe", "Unknown")
                failed_sources = source_info.get("failed_sources", [])
                if failed_sources:
                    fallback_notice = (
                        f"⚠ Data source fallback: {', '.join(failed_sources)} unavailable; "
                        f"using {universe_source} for the market list."
                    )
                    logger.warning(fallback_notice)
                    self._ui_status(fallback_notice)
                else:
                    self._ui_status(f"Market list: {universe_source}; candles: Binance.")

                if df.empty:
                    detail = (
                        f"No valid Binance candle data was returned. "
                        f"Market list source: {universe_source}. "
                        "The scanner did not generate signals from incomplete data."
                    )
                    if failed_sources:
                        detail += f" Failed sources: {', '.join(failed_sources)}."
                    self._post_to_ui(lambda msg=detail: messagebox.showwarning("Market Data Unavailable", msg))
                    self._post_to_ui(self._restore_refresh_controls)
                    return

                # 🔴 FIX v6.0.6: Map 'close' to 'Price' so SignalTracker can evaluate open trades!
                if "Price" not in df.columns:
                    if "close" in df.columns:
                        df["Price"] = df["close"]
                    elif "Close" in df.columns:
                        df["Price"] = df["Close"]

                try:
                    result = apply_strategy_to_df(df, strategy=strategy, enrich=True, return_frame=True)
                    if isinstance(result, pd.DataFrame) and not result.empty:
                        # Map lowercase outputs to Title Case
                        if "signal" in result.columns:
                            df["Signal"] = result["signal"].values
                        if "risk" in result.columns:
                            df["Risk"] = result["risk"].values
                        elif "Risk_Level" in result.columns:
                            df["Risk"] = result["Risk_Level"].values
                    else:
                        df["Signal"] = "Neutral"
                except Exception as e:
                    logger.error("Signal error on Binance data: %s", e)
                    df["Signal"] = "Neutral"

                if risk_enabled:
                    try:
                        risk_result = assess_risk_batch(df)
                        if isinstance(risk_result, pd.DataFrame):
                            df = risk_result
                        if "Risk_Level" in df.columns and "Risk" not in df.columns:
                            df["Risk"] = df["Risk_Level"]
                        elif "Risk" not in df.columns:
                            df["Risk"] = "N/A"
                    except Exception as e:
                        logger.error("Risk assessment error (Binance): %s", e)
                        df["Risk"] = "N/A"
                else:
                    df["Risk"] = "N/A"

                # Preserve source diagnostics if later enrichment returns a new DataFrame.
                df.attrs["data_sources"] = source_info

                btc_row = df[df["Symbol"] == "BTC"]
                btc_price = float(btc_row.iloc[0]["Price"]) if not btc_row.empty else None

                self._consume_refresh()
                self.user_status = self._load_user_status()
                self._post_to_ui(lambda: self._finish_refresh(btc_price, {}, df))
                return

            # Original CoinGecko / CMC Path
            api_client = self.cmc_client if api_source == "CoinMarketCap" else self.cg_client
            if api_client is None:
                self._post_to_ui(lambda: messagebox.showerror("Error", "CoinMarketCap client is not available."))
                self._post_to_ui(self._restore_refresh_controls)
                with self._refresh_lock:
                    self._refresh_in_progress = False
                return

            self._ui_status("Step 1/3: Fetching global metrics…")
            g_data = api_client.get_global_metrics()
            if isinstance(g_data, dict) and g_data.get("error") == "NO_INTERNET":
                self._handle_offline()
                return

            self._ui_status("Step 2/3: Fetching listings…")
            limit = fetch_count
            coins = api_client.get_listings(limit=limit)
            if not coins or (isinstance(coins, dict) and coins.get("error") == "NO_INTERNET"):
                self._handle_offline()
                return

            df = self._parse_listings(api_source, coins)
            if df.empty:
                self._post_to_ui(lambda: self._finish_refresh(None, g_data, df))
                return

            btc_price = self._extract_btc_price(df)

            if advanced_enabled:
                self._ui_status("Step 3/3: Calculating indicators…")
                df = self._enrich_advanced(df, api_source, strategy, adv_limit=adv_limit)
            else:
                df = self._apply_basic_signals(df, strategy)

            if risk_enabled:
                try:
                    risk_result = assess_risk_batch(df)
                    if isinstance(risk_result, pd.DataFrame):
                        df = risk_result
                    if "Risk_Level" in df.columns and "Risk" not in df.columns:
                        df["Risk"] = df["Risk_Level"]
                    elif "Risk" not in df.columns:
                        df["Risk"] = "N/A"
                except Exception as e:
                    logger.error("Risk assessment error: %s", e)
                    df["Risk"] = "N/A"
            else:
                df["Risk"] = "N/A"

            self._save_offline(btc_price, g_data, df)
            self._consume_refresh()
            self.user_status = self._load_user_status()
            self._post_to_ui(lambda: self._finish_refresh(btc_price, g_data, df))

        except Exception as exc:
            logger.exception("Unexpected error in _do_refresh")
            self._post_to_ui(lambda error=str(exc): messagebox.showerror("Error", f"Unexpected error during refresh:\n{error}"))
            self._post_to_ui(self._restore_refresh_controls)
        finally:
            with self._refresh_lock:
                self._refresh_in_progress = False

    def _apply_basic_signals(self, df: pd.DataFrame, strategy: str) -> pd.DataFrame:
        try:
            result = apply_strategy_to_df(df.copy(), strategy=strategy, enrich=True, return_frame=True)
            if isinstance(result, pd.DataFrame) and not result.empty:
                if "signal" in result.columns:
                    df["Signal"] = result["signal"].values
                return df
            df["Signal"] = "Neutral"
            return df
        except Exception as e:
            logger.error("Basic Signal error: %s", e)
            df["Signal"] = "Neutral"
            return df

    def _enrich_advanced(self, df: pd.DataFrame, api: str, strategy: str, adv_limit: Optional[int] = None) -> pd.DataFrame:
        df_copy = df.copy()
        adv_limit = DEFAULT_ADV_LIMIT if adv_limit is None else max(1, int(adv_limit))
        adv_results = []
        for _, row in df_copy.head(adv_limit).iterrows():
            data = self._fetch_historical(row, api)
            if isinstance(data, dict) and data.get("error") == "NO_INTERNET":
                self._post_to_ui(self._restore_refresh_controls)
                return df
            adv_results.append(data)

        if adv_results:
            adv_df = pd.DataFrame([res for res in adv_results if res], index=df_copy.head(len(adv_results)).index)
            for col in adv_df.columns:
                df_copy[col] = adv_df[col]

        try:
            result = apply_strategy_to_df(df_copy, strategy=strategy, enrich=True, return_frame=True)
            if isinstance(result, pd.DataFrame) and not result.empty:
                if "signal" in result.columns:
                    df_copy["Signal"] = result["signal"].values
                return df_copy
            df_copy["Signal"] = "Neutral"
            return df_copy
        except Exception as e:
            logger.error("Advanced Signal error: %s", e)
            df_copy["Signal"] = "Neutral"
            return df_copy

    def _parse_listings(self, api: str, data: Any) -> pd.DataFrame:
        rows = []
        if api == "CoinMarketCap":
            coins = data.get("data", [])
            for r, c in enumerate(coins, 1):
                q = (c.get("quote") or {}).get("USD")
                if not q: continue
                rows.append({
                    "Rank": r, "Name": c.get("name"), "Symbol": c.get("symbol"),
                    "Slug": c.get("slug"), "AssetKey": f"cmc:{c.get('slug', c.get('symbol', ''))}",
                    "Price": q.get("price"), "1h Change (%)": q.get("percent_change_1h"),
                    "24h Change (%)": q.get("percent_change_24h"), "7d Change (%)": q.get("percent_change_7d"),
                    "Volume": q.get("volume_24h"), "Market Cap": q.get("market_cap"), "Tags": c.get("tags", []),
                })
        else:
            for c in data:
                rows.append({
                    "Rank": c.get("market_cap_rank"), "Name": c.get("name"), "Symbol": (c.get("symbol") or "").upper(),
                    "Slug": c.get("id"), "AssetKey": f"cg:{c.get('id', '')}", "Price": c.get("current_price"),
                    "1h Change (%)": c.get("price_change_percentage_1h_in_currency"), "24h Change (%)": c.get("price_change_percentage_24h"),
                    "7d Change (%)": c.get("price_change_percentage_7d_in_currency"), "Volume": c.get("total_volume"),
                    "Market Cap": c.get("market_cap"), "Tags": [c.get("id")],
                })

        df = pd.DataFrame(rows)
        if not df.empty:
            df["Turnover Ratio (%)"] = np.where(df["Market Cap"].gt(0) & df["Volume"].notna(), df["Volume"] / df["Market Cap"] * 100, np.nan)
        return df

    def _fetch_historical(self, row: pd.Series, api: str) -> Optional[Dict]:
        symbol, slug = row.get("Symbol", ""), row.get("Slug", "")
        key = f"{api}_{slug or symbol}"
        cached = self.history_cache.get(key)
        if cached and time.time() - cached["ts"] < CACHE_EXPIRY_MIN * 60:
            return cached["data"]
        api_client = self.cmc_client if api == "CoinMarketCap" else self.cg_client
        hist = api_client.get_historical_data(slug if api == "CoinGecko" else symbol, days=60)
        if not hist or (isinstance(hist, dict) and hist.get("error")):
            return hist or None
        if api == "CoinMarketCap":
            quotes = hist.get("data", {}).get(symbol, [{}])[0].get("quotes", [])
        else:
            quotes = [{"quote": {"USD": {"open": p[1], "high": p[2], "low": p[3], "close": p[4]}}} for p in hist]

        result: Dict[str, Any] = {}
        if len(quotes) > 30:
            try:
                closes = [q["quote"]["USD"]["close"] for q in quotes]
                highs = [q["quote"]["USD"]["high"] for q in quotes]
                lows = [q["quote"]["USD"]["low"] for q in quotes]
                result["closes"] = closes
                high_14 = max(highs[-15:-1]) if len(highs) >= 15 else max(highs)
                if high_14 > 0 and pd.notna(row.get("Price")):
                    result["pullback_from_high"] = (high_14 - float(row["Price"])) / high_14 * 100
                ind = calculate_all_indicators(highs, lows, closes)
                result.update({k: v for k, v in ind.items()})
            except Exception as e:
                logger.warning("Indicator calc failed for %s: %s", symbol, e)

        self.history_cache.set(key, {"data": result, "ts": time.time()})
        return result

    def _finish_refresh(self, btc_price, g_data, df):
        if not isinstance(df, pd.DataFrame):
            logger.error("Data is not a DataFrame in _finish_refresh!")
            return

        self.last_global_metrics = g_data
        if btc_price:
            self.price_label.config(text=f"${btc_price:,.2f}")
        if g_data:
            cond = self._get_market_condition(g_data)
            self.trend_label.config(text=cond)
            dom = g_data.get("data", {}).get("btc_dominance") if self.api_source_var.get() == "CoinMarketCap" else g_data.get("data", {}).get("market_cap_percentage", {}).get("btc", 0)
            self.dom_label.config(text=f"{dom:.2f}%")
        else:
            self.trend_label.config(text="N/A")
            self.dom_label.config(text="N/A")

        self.data_df = df

        if not df.empty and "Symbol" in df.columns:
            quote = self._get_bot_quote(default="USDT")
            self.latest_signals = df.apply(
                lambda r: {
                    # Preserve the full point-in-time indicator snapshot for ML
                    # and the paper signal tracker, not just the display columns.
                    **r.to_dict(),
                    "Symbol": str(r.get("Symbol", "")).upper(),
                    "AssetKey": r.get("AssetKey", f"unknown:{r.get('Symbol', '')}"),
                    "Slug": r.get("Slug", ""),
                    "Pair": make_pair(r.get("Symbol", ""), quote),
                    "Price": safe_float(r.get("Price")),
                    "Signal": r.get("Signal", "Neutral"),
                    "Risk": r.get("Risk", "N/A"),
                    "RSI": safe_float(r.get("RSI")),
                    "24h Change (%)": safe_float(r.get("24h Change (%)")),
                    "1h Change (%)": safe_float(r.get("1h Change (%)")),
                    "Market Cap": safe_float(r.get("Market Cap")),
                    "Volume": safe_float(r.get("Volume")),
                },
                axis=1,
            ).tolist()

            def track_signals_worker(signal_list):
                try:
                    # Log every directional signal, even when paper trading is disabled,
                    # blocked by risk/capital limits, or never confirmed.
                    observed = self.opportunity_learning.observe_market(signal_list)
                    if observed.get("new_signals") or observed.get("closed"):
                        logger.info("ML opportunity journal: %s", observed)
                    res = self.signal_tracker.process_new_signals(signal_list)
                    # This source is SignalTracker's paper journal only. Live exchange
                    # trade history is deliberately never passed to OpportunityLearning.
                    paper_trades = self.signal_tracker.get_enriched_trades(current_data=signal_list)
                    synced = self.opportunity_learning.sync_paper_trades(paper_trades)
                    if synced.get("labeled") or synced.get("linked"):
                        logger.info("ML paper-trade sync: %s", synced)
                    self.opportunity_learning.mark_execution_decisions(
                        getattr(self.signal_tracker, "last_signal_decisions", {})
                    )
                    if isinstance(res, dict):
                        opened = res.get("opened", 0)
                        closed = res.get("closed", 0)
                        if opened > 0 or closed > 0:
                            logger.info("📊 PAPER TRADING: Opened %d new trades, Closed %d trades.", opened, closed)
                except Exception as e:
                    logger.error("❌ PAPER/OPPORTUNITY LEARNING ERROR: %s", e, exc_info=True)

            threading.Thread(target=track_signals_worker, args=(self.latest_signals,), daemon=True, name="paper-trade-worker").start()
        else:
            self.latest_signals = []

        self.apply_filter()
        source_info = df.attrs.get("data_sources", {}) if isinstance(df, pd.DataFrame) else {}
        universe_source = source_info.get("universe")
        candle_source = source_info.get("candles")
        failed_sources = source_info.get("failed_sources", [])
        if universe_source and candle_source:
            if failed_sources:
                status_text = (
                    f"⚠ Refreshed {datetime.now():%H:%M:%S} | "
                    f"List: {universe_source} | Candles: {candle_source} | "
                    f"Fallback after: {', '.join(failed_sources)}"
                )
            else:
                status_text = (
                    f"✅ Refreshed {datetime.now():%H:%M:%S} | "
                    f"List: {universe_source} | Candles: {candle_source}"
                )
        else:
            status_text = f"✅ Last refreshed: {datetime.now():%H:%M:%S} | Tracking signals..."
        self.status_label.config(text=status_text)

        if self._pending_refresh:
            self._pending_refresh = False
            self.root.after(100, self.refresh)
        else:
            self.refresh_button.config(state="normal")

        if self._timer_job:
            try: self.root.after_cancel(self._timer_job)
            except Exception: pass
            self._timer_job = None

        self.remaining_time = REFRESH_INTERVAL_MS // 1000
        self._update_timer()
        self._update_tickers()
        self.update_plan_display()
        self.root.after(100, self._show_fade_image)

    def _get_market_condition(self, g_data: Optional[Dict]) -> str:
        if not g_data: return "Neutral"
        try:
            if self.api_source_var.get() == "CoinMarketCap":
                change = g_data.get("data", {}).get("quote", {}).get("USD", {}).get("market_cap_change_24h", 0)
            else:
                change = g_data.get("data", {}).get("market_cap_change_percentage_24h_usd", 0)
            change = float(change or 0)
            if change > 2.0: return "Strong Bull"
            if change > 0.5: return "Bullish"
            if change < -2.0: return "Strong Bear"
            if change < -0.5: return "Bearish"
            return "Neutral"
        except Exception:
            return "Neutral"

    def apply_filter(self, _=None):
        if self.data_df.empty:
            self._update_tree(pd.DataFrame())
            return
        mask = pd.Series(True, index=self.data_df.index)
        if self.cb_cat.get() != "All":
            tags = self.CATEGORIES.get(self.cb_cat.get(), [])
            if self.api_source_var.get() == "CoinGecko":
                mask &= self.data_df["Slug"].str.contains("|".join(tags), case=False, na=False)
            else:
                mask &= self.data_df["Tags"].apply(lambda x: any(t in x for t in tags) if isinstance(x, list) else False)
        if self.cb_sig.get() != "All":
            mask &= self.data_df.get("Signal", pd.Series(dtype=str)) == self.cb_sig.get()
        if self.cb_risk.get() != "All":
            mask &= self.data_df.get("Risk", pd.Series(dtype=str)) == self.cb_risk.get()
        if self.search_var.get():
            mask &= self.data_df["Symbol"].str.lower().str.contains(self.search_var.get().lower()) | self.data_df["Name"].str.lower().str.contains(self.search_var.get().lower())
        self.filtered_df = self.data_df[mask]
        self._update_tree(self.filtered_df)

    def _update_tree(self, df: pd.DataFrame):
        self.tree.delete(*self.tree.get_children())
        if df.empty: return
        self.user_status = self._load_user_status()
        bot_ok = self._has_bot_access()
        is_vip = self._is_paid_plan_active(self.user_status)
        try:
            df_sorted = df.sort_values(by=["1h Change (%)", "Rank"], ascending=[False, True], na_position="last")
        except Exception:
            df_sorted = df
        for i, (_, row) in enumerate(df_sorted.iterrows(), 1):
            sig = str(row.get("Signal", "Neutral"))
            rsk = str(row.get("Risk", "N/A"))
            bot_cell = "SEND" if bot_ok and sig in ("Strong Buy", "Buy Signal") else ""
            ai_cell = self._compute_ai_cell(sig, safe_float(row.get("RSI")), is_vip)
            values = (
                i, row.get("Rank"), row.get("Name"), row.get("Symbol"), fmt(row.get("Price"), ".4f"),
                fmt(row.get("1h Change (%)"), ".2f"), fmt(row.get("24h Change (%)"), ".2f"), fmt(row.get("7d Change (%)"), ".2f"),
                fmt(row.get("pullback_from_high"), ".1f"), fmt(row.get("RSI"), ".1f"), fmt(row.get("MACD"), ".4f"),
                fmt(row.get("BB Width"), ".1f"), fmt(row.get("Stoch %K"), ".1f"), fmt(row.get("Stoch %D"), ".1f"), fmt(row.get("ADX"), ".1f"),
                fmt_volume(row.get("Tx Volume (24h)")), row.get("Active Addresses", "--") or "--", fmt(row.get("Turnover Ratio (%)"), ".2f"),
                fmt_mcap(row.get("Market Cap")), sig, rsk, ai_cell, bot_cell, "🔗", "📈",
            )
            tags = ([sig, rsk, "link", "TV_link"] + (["BOT_link"] if bot_cell else []) + (["VIP"] if "VIP" in ai_cell else []))
            self.tree.insert("", "end", values=values, tags=tuple(tags))

    def _get_btc_change(self) -> Optional[float]:
        if self.data_df.empty: return None
        row = self.data_df[self.data_df["Symbol"] == "BTC"]
        if row.empty: return None
        return safe_float(row.iloc[0].get("24h Change (%)"))

    def _compute_ai_cell(self, sig: str, rsi: Optional[float], is_vip: bool) -> str:
        if sig not in ("Strong Buy", "Buy Signal", "Strong Sell", "Sell Signal"): return "--"
        if not is_vip: return "🔒 VIP"
        base = 50.0
        btc_ch = self._get_btc_change()
        if sig in ("Strong Buy", "Buy Signal"):
            if rsi and rsi < 30: base += 22
            elif rsi and rsi < 45: base += 12
            if btc_ch and btc_ch > 0: base += 15
        else:
            if rsi and rsi > 70: base += 22
            elif rsi and rsi > 55: base += 12
            if btc_ch and btc_ch < 0: base += 15
        wr = max(15.0, min(96.0, base))
        icon = "🔥" if wr >= 80 else "🟢" if wr >= 60 else "📊"
        return f"{icon} {wr:.0f}%"

    def _sort_column(self, col: str, reverse: bool):
        def key_func(k):
            v = self.tree.set(k, col)
            if v in ("--", "N/A", "", "🔒 VIP"): return float("-inf")
            for icon in ("🔥 ", "🟢 ", "📊 "): v = v.replace(icon, "")
            v = v.replace("%", "").replace("B", "e9").replace("M", "e6").replace("K", "e3")
            return safe_float(v) or v
        items = sorted([(key_func(k), k) for k in self.tree.get_children()], reverse=reverse)
        for i, (_, k) in enumerate(items):
            self.tree.move(k, "", i)
        self.tree.heading(col, command=lambda: self._sort_column(col, not reverse))

    def _on_click(self, event):
        if self.tree.identify("region", event.x, event.y) != "cell": return
        col_id = self.tree.identify_column(event.x)
        item = self.tree.identify_row(event.y)
        if not item or not col_id: return
        self.tree.selection_set(item)
        col_idx = int(col_id.replace("#", "")) - 1
        col_name = self._COLS_FULL[col_idx]
        values = self.tree.item(item)["values"]
        if col_name == "BOT":
            self._handle_bot_click(values)
        elif col_name in ("LINK", "TV"):
            symbol = str(values[self._COLS_FULL.index("Symbol")]) if "Symbol" in self._COLS_FULL else ""
            slug_s = self.filtered_df.loc[self.filtered_df["Symbol"] == symbol, "Slug"]
            slug = slug_s.iloc[0] if not slug_s.empty else symbol.lower()
            url = ""
            if col_name == "LINK":
                url = f"https://coinmarketcap.com/currencies/{slug}" if self.api_source_var.get() == "CoinMarketCap" else f"https://www.coingecko.com/en/coins/{slug}"
            elif col_name == "TV":
                url = f"https://www.tradingview.com/symbols/{symbol}USDT"
            if url: webbrowser.open_new_tab(url)

    def _on_motion(self, event):
        col_id = self.tree.identify_column(event.x)
        if not col_id:
            self.root.config(cursor="")
            return
        col_name = self._COLS_FULL[int(col_id.replace("#", "")) - 1]
        self.root.config(cursor="hand2" if col_name in ("LINK", "TV", "BOT") else "")

    def _handle_bot_click(self, values):
        bot_val = str(values[self._COLS_FULL.index("BOT")]) if "BOT" in self._COLS_FULL else ""
        if bot_val == "SEND":
            if self._has_bot_access(): self._send_to_bot(values)
            else: self._show_bot_locked()

    def _send_to_bot(self, values):
        def _v(col: str) -> Any:
            try: return values[self._COLS_FULL.index(col)]
            except (ValueError, IndexError): return None
        sym = str(_v("Symbol") or "")
        if not messagebox.askyesno("Confirm Bot Trade", f"Send {sym} signal to bot?\n\n⚠️ May place a real order.", parent=self.root): return
        data = {"Symbol": make_pair(sym, self._get_bot_quote()), "Signal": _v("Signal"), "Risk": _v("Risk"), "Price": safe_float(_v("Price")), "source": "GUI_TABLE"}
        def worker():
            self._ui_status(f"Bot: sending {data['Symbol']}…")
            self._ensure_bot()
            ok = self.trading_bot.open_trade_from_signal(data)
            self._ui_status(f"✅ Bot: trade for {data['Symbol']} sent" if ok else f"❌ Bot: failed for {data['Symbol']}")
        threading.Thread(target=worker, daemon=True).start()

    def _ensure_bot(self):
        with self.trading_bot_lock:
            if self.trading_bot is not None: return
            from trading.trader import TradingBot
            from trading.bot_config import load_config
            try: cfg = load_config(self._bot_config_path)
            except TypeError: cfg = load_config()
            self.trading_bot = TradingBot(config=cfg, auto_start=True)

    def _get_bot_quote(self, default: str = "USDT") -> str:
        if self._bot_quote_cache: return self._bot_quote_cache
        try:
            from trading.bot_config import load_config
            cfg = load_config(self._bot_config_path)
            self._bot_quote_cache = (getattr(cfg, "quote_currency", None) or default).upper()
            return self._bot_quote_cache
        except Exception:
            return default.upper()

    def _show_bot_locked(self):
        left = self._bot_trial_days_left()
        msg = f"Bot Trial active ({left} day(s) left)." if left and left > 0 else "Trading Bot requires Premium."
        messagebox.showinfo("Bot Locked", msg, parent=self.root)
        self.open_premium_window()

    def _update_timer(self):
        if self._timer_job:
            try: self.root.after_cancel(self._timer_job)
            except Exception: pass
            self._timer_job = None
        if self.remaining_time > 0:
            m, s = divmod(self.remaining_time, 60)
            try:
                if self.timer_label.winfo_exists(): self.timer_label.config(text=f"{m}:{s:02d}")
            except Exception: pass
            self.remaining_time -= 1
            self._timer_job = self.root.after(1000, self._update_timer)
        else:
            try:
                if self.timer_label.winfo_exists(): self.timer_label.config(text="0:00")
            except Exception: pass
            if self.auto_refresh_var.get(): self.refresh()

    def _start_tickers(self):
        self._update_tickers()
        self._ticker_job = self.root.after(3000, self._cycle_tickers)

    def _cycle_tickers(self):
        if not self.ticker_running: return
        self.gainers_index += 1
        self.losers_index += 1
        self._update_tickers()
        self._ticker_job = self.root.after(3000, self._cycle_tickers)

    def _update_tickers(self):
        if self.filtered_df.empty or "1h Change (%)" not in self.filtered_df.columns: return
        try:
            gainers = self.filtered_df.nlargest(10, "1h Change (%)")[["Symbol", "1h Change (%)"]].dropna()
            losers = self.filtered_df.nsmallest(10, "1h Change (%)")[["Symbol", "1h Change (%)"]].dropna()
            if not gainers.empty:
                r = gainers.iloc[self.gainers_index % len(gainers)]
                self.gainers_label.config(text=f"{r['Symbol']} +{r['1h Change (%)']:.2f}%", fg=self.theme.SUCCESS)
            if not losers.empty:
                r = losers.iloc[self.losers_index % len(losers)]
                self.losers_label.config(text=f"{r['Symbol']} {r['1h Change (%)']:.2f}%", fg=self.theme.DANGER)
        except Exception: pass

    def plot_chart(self):
        item = self.tree.focus()
        if not item: return messagebox.showwarning("No Selection", "Select a coin first.")
        values = self.tree.item(item)["values"]
        symbol = values[self._COLS_FULL.index("Symbol")]
        row = self.data_df[self.data_df["Symbol"] == symbol].iloc[0]
        closes = row.get("closes")
        if not closes: return messagebox.showwarning("No Data", "Fetch advanced data first.")
        rsi = calculate_rsi(closes)
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 8), sharex=True, gridspec_kw={"height_ratios": [3, 1]})
        ax1.plot(closes, color=self.theme.PRIMARY, label=f"{symbol} Price")
        ax1.set_title(f"{symbol} — Price & RSI")
        ax1.set_ylabel("Price (USD)")
        ax1.legend()
        ax1.grid(True, alpha=0.3)
        ax2.plot(rsi, color="#7C3AED", label="RSI")
        ax2.axhline(70, color=self.theme.DANGER, ls="--")
        ax2.axhline(30, color=self.theme.SUCCESS, ls="--")
        ax2.set_ylabel("RSI")
        ax2.set_ylim(0, 100)
        ax2.legend()
        ax2.grid(True, alpha=0.3)
        plt.xlabel("Candle index")
        plt.tight_layout()
        plt.show()

    def _ui_status(self, text: str):
        self._post_to_ui(lambda: self.status_label.config(text=text))

    def toggle_simple_mode(self):
        cols = self._COLS_SIMPLE if self.simple_mode_var.get() else self._COLS_FULL
        for c in self._COLS_FULL:
            self.tree.column(c, width=self._COL_WIDTHS.get(c, 0) if c in cols else 0)
        self.apply_filter()

    def open_user_guide(self):
        """Open the maintained HTML guide from the docs directory."""
        candidates = [
            Path(resource_path(os.path.join("docs", "user-guide.html"))),
            Path(__file__).resolve().parents[1] / "docs" / "user-guide.html",
        ]
        guide_path = next((path.resolve() for path in candidates if path.is_file()), None)
        if guide_path is None:
            messagebox.showerror(
                "User Guide Not Found",
                "The HTML user guide could not be found. Reinstall or restore the docs/user-guide.html file.",
                parent=self.root,
            )
            return
        webbrowser.open_new_tab(guide_path.as_uri())
    def open_note_window(self): NoteWindow(self.root, self)
    def open_settings(self): SettingsWindow(self.root, self)
    def open_learning_dashboard(self): LearningDashboard(self.root, self.learner, self.opportunity_learning)
    def open_premium_window(self): PremiumWindow(self.root, self)
    def open_bot_panel(self):
        if self._has_bot_access(): TradingBotPanel(self.root, self)
        else: self._show_bot_locked()
    def open_signal_performance(self):
        try: SignalPerformanceWindow(self.root, self)
        except Exception as e: logger.error("Error opening Performance window: %s", e)
    def open_signal_backtester(self):
        try:
            dash = SignalPerformanceWindow(self.root, self)
            dash.notebook.select(1)
        except Exception as e:
            logger.error("Error opening Backtest window: %s", e)
            messagebox.showerror("Error", "Could not open Backtest Dashboard.")

    def clear_filters(self):
        self.cb_cat.current(0)
        self.cb_sig.current(0)
        self.cb_risk.current(0)
        self.search_var.set("")
        self.apply_filter()

    def save_to_excel(self):
        if self.filtered_df.empty: return messagebox.showwarning("No Data", "Nothing to export.")
        path = asksaveasfilename(defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")])
        if not path: return
        self.filtered_df.drop(columns=["closes"], errors="ignore").to_excel(path, index=False)
        messagebox.showinfo("Saved", f"✅ Exported to {path}")

    def handle_disclaimer(self, show_always: bool = False):
        cfg = configparser.ConfigParser()
        cfg.read(CONFIG_FILE)
        if not show_always and cfg.has_section("Settings") and cfg.getboolean("Settings", "disclaimer_accepted", fallback=False):
            return True
        accepted = messagebox.askokcancel("Disclaimer", "⚠️ This tool is for informational purposes only.\nCryptocurrency trading involves significant risk.")
        if accepted:
            if not cfg.has_section("Settings"): cfg.add_section("Settings")
            cfg.set("Settings", "disclaimer_accepted", "True")
            with open(CONFIG_FILE, "w") as f: cfg.write(f)
        return accepted

    def update_plan_display(self):
        self.user_status = self._load_user_status()
        st = self.user_status
        if st.get("trial_active") and st.get("trial_start"):
            try:
                start = datetime.strptime(st["trial_start"], "%Y-%m-%d").date()
                left = max(0, TRIAL_DAYS - (datetime.now().date() - start).days)
            except ValueError: left = 0
            text, color = f"Trial ({left}d)", self.theme.SUCCESS
        elif self._is_paid_plan_active(st):
            exp = st.get("plan_expiry")
            try: left = max(0, (datetime.strptime(exp, "%Y-%m-%d").date() - datetime.now().date()).days) if exp else 0
            except ValueError: left = 0
            name = (st.get("plan") or "").replace("months", "M")
            text, color = f"Premium {name} ({left}d)", self.theme.PRIMARY
        else:
            cnt = st.get("refresh_count", 0)
            text, color = f"Free ({cnt}/{DAILY_FREE_REFRESH_LIMIT})", self.theme.TEXT_GRAY
        try: self.plan_label.config(text=text, fg=color)
        except Exception: pass

    def show_about(self):
        messagebox.showinfo("About", f"🚀 Advanced Crypto Scanner v{self.APP_VERSION}\n\nProfessional cryptocurrency trading assistant.", parent=self.root)

    def set_alerts(self): pass

    def on_api_source_change(self, _=None):
        source = self.api_source_var.get()
        if source in ("Binance", "Auto (Recommended)", "CoinMarketCap"):
            self.cnt_entry.delete(0, tk.END)
            self.cnt_entry.insert(0, "1000")
        elif source == "CoinGecko":
            self.cnt_entry.delete(0, tk.END)
            self.cnt_entry.insert(0, "1000")
        else:
            self.cnt_entry.delete(0, tk.END)
            self.cnt_entry.insert(0, "250")

    def _handle_offline(self):
        self._post_to_ui(lambda: messagebox.showwarning("No Internet", "No internet connection. Loading cached data."))
        btc, g, df = self._load_offline()
        if not df.empty:
            self._post_to_ui(lambda: self._finish_refresh(btc, g, df))
        self._post_to_ui(self._restore_refresh_controls)
        with self._refresh_lock: self._refresh_in_progress = False

    def _load_offline(self) -> Tuple[Optional[float], dict, pd.DataFrame]:
        try:
            with open(CACHE_FILE, "r") as f: data = json.load(f)
            return data.get("btc_price"), data.get("global_metrics", {}), pd.DataFrame(data.get("data_df", []))
        except Exception:
            return None, {}, pd.DataFrame()

    def _save_offline(self, btc_price, g_data, df: pd.DataFrame):
        try:
            if isinstance(df, pd.DataFrame):
                with open(CACHE_FILE, "w") as f:
                    json.dump({
                        "data_df": df.drop(columns=["closes", "AssetKey"], errors="ignore").to_dict("records"),
                        "global_metrics": g_data, "btc_price": btc_price, "timestamp": str(datetime.now())
                    }, f, default=str)
        except Exception as e:
            logger.error("Could not save offline cache: %s", e)

    def _show_fade_image(self):
        if self._fade_job:
            try: self.root.after_cancel(self._fade_job)
            except Exception: pass
            self._fade_job = None
        try:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            img_path = os.path.join(base_dir, "eagle.png")
            if not os.path.exists(img_path): img_path = resource_path("eagle.png")
            if not os.path.exists(img_path):
                logger.error("Eagle image NOT FOUND: %s", img_path)
                return
            self._fade_image_orig = Image.open(img_path).convert("RGBA")
            win_w = self.root.winfo_width()
            win_h = self.root.winfo_height()
            if win_w < 100 or win_h < 100: win_w, win_h = 1850, 950
            self._fade_image_orig = self._fade_image_orig.resize((win_w, win_h), Image.Resampling.LANCZOS)
            bg_color_hex = self.root.cget("bg") or "#1e1e1e"
            if not self._fade_label or not self._fade_label.winfo_exists():
                self._fade_label = tk.Label(self.root, bg=bg_color_hex)
                self._fade_label.place(x=0, y=0, relwidth=1, relheight=1)
            bg_rgb = self.root.winfo_rgb(bg_color_hex)
            bg_color = tuple(x >> 8 for x in bg_rgb) + (255,)
            bg_img = Image.new("RGBA", self._fade_image_orig.size, bg_color)
            blended = Image.alpha_composite(bg_img, self._fade_image_orig)
            self._fade_photo = ImageTk.PhotoImage(blended)
            self._fade_label.config(image=self._fade_photo)
            self._fade_label.lift()
            self._fade_job = self.root.after(2000, lambda: self._fade_step(255))
        except Exception as e:
            logger.error("Error loading eagle image: %s", e)

    def _fade_step(self, alpha: int):
        if alpha <= 0 or not self._fade_image_orig:
            self._cleanup_fade()
            return
        try:
            img_copy = self._fade_image_orig.copy()
            r, g, b, a = img_copy.split()
            a = a.point(lambda p: int(p * (alpha / 255.0)))
            img_copy.putalpha(a)
            bg_color_hex = self.root.cget("bg") or "#1e1e1e"
            bg_rgb = self.root.winfo_rgb(bg_color_hex)
            bg_color = tuple(x >> 8 for x in bg_rgb) + (255,)
            bg_img = Image.new("RGBA", img_copy.size, bg_color)
            blended = Image.alpha_composite(bg_img, img_copy)
            self._fade_photo = ImageTk.PhotoImage(blended)
            if self._fade_label and self._fade_label.winfo_exists():
                self._fade_label.config(image=self._fade_photo)
                self._fade_label.lift()
            self._fade_job = self.root.after(40, lambda: self._fade_step(alpha - 20))
        except Exception as e:
            logger.error("Fade animation error: %s", e)
            self._cleanup_fade()

    def _cleanup_fade(self):
        if self._fade_label and self._fade_label.winfo_exists(): self._fade_label.destroy()
        self._fade_label = None
        self._fade_photo = None

    def _extract_btc_price(self, df):
        if not isinstance(df, pd.DataFrame) or "Symbol" not in df.columns: return None
        row = df[df["Symbol"] == "BTC"]
        return float(row.iloc[0]["Price"]) if not row.empty else None

    def get_latest_signals(self) -> List[Dict[str, Any]]:
        return self.latest_signals

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    root = tk.Tk()
    app = CryptoScannerApp(root)
    root.mainloop()