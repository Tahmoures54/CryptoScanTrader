> **Historical note:** This file records a past patch and its test snapshot. It is not a current performance report, release note, or statement of current test counts. See [Release readiness](../RELEASE_READINESS.md).

# Crypto Scanner — Profit/Robustness Patch v1

این Patch سه اصلاح کم‌ریسک و قابل‌ردیابی دارد:

1. `analysis/indicators.py`
   - رفع خطای `EMA_Cross` در دیتاست‌های کوتاه‌تر از EMA200.
   - warm-up rows به‌جای NaN→int با مقدار 0 مدیریت می‌شوند.

2. `signal_tracker.py`
   - اصلاح snapshot ورودی Learner.
   - `volume_ratio` دیگر از `Volume Change 24h (%)` گرفته نمی‌شود؛ ابتدا Relative Volume استفاده می‌شود.
   - Trend متنی علاوه بر trend_encoded ذخیره می‌شود.
   - BB Width برای Learner به نسبت 0..1 نرمال می‌شود، چون شرط Learner با 0.02 کار می‌کند.
   - aliasهای RSI/ADX/MACD/Quality نیز ذخیره می‌شوند.

3. `backtesting/backtest.py`
   - پیش‌فرض Backtest با تنظیمات فعلی Paper/Live هماهنگ‌تر شده: 15m، TP=12%، confirmation=0.5%، max_open_trades=10، trade_size=$100.

## چرا این اصلاحات مهم‌اند؟

در دیتابیس فعلی Learner، 60 معامله بسته‌شده ثبت شده: 12 برد، 38 باخت و 10 سر‌به‌سر. علاوه بر زیان خالص نمونه، تحلیل قبلی نشان می‌داد Learner تقریباً همه باخت‌ها را با `low_volume` و `low_volatility_squeeze` برچسب می‌زند و Trend/Volume snapshot دارای mismatch واحد/معناست. بنابراین قبل از سخت‌تر کردن فیلترهای ورود، ابتدا باید داده‌ای که Learner از آن یاد می‌گیرد درست شود.

این Patch **سود را تضمین نمی‌کند**؛ هدفش حذف خطاهای قطعی و جلوگیری از یادگیری اشتباه است. بعد از اجرای Paper Trading با این Patch باید حداقل 50–100 معامله بسته‌شده جدید جمع شود و سپس Threshold/SL/TP بر اساس Expectancy و Profit Factor بهینه شود.

## تست

در محیط فعلی، تست‌های `tests/test_indicators.py`, `tests/test_signals.py`, `tests/test_integration.py` پس از اصلاحات: **85 passed**.

تست‌های قدیمی `signal_tracker` در خود پروژه با API/رفتار نسخه‌های قبلی ناسازگاری دارند؛ آن‌ها را عمداً در این Patch دستکاری نکرده‌ایم.
