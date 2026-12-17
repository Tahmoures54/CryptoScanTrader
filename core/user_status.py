# source/core/user_status.py
"""
Lightweight and robust user status manager.
Version: 2.1 — Thread-Safe Edition

Changes vs 2.0:
  - Module-level RLock for all file I/O
  - Unique temp file name per thread (prevents WinError 32/5)
  - Retry logic for os.replace on Windows
  - consume_refresh is now atomic (read-modify-write under lock)
  - load_user_status no longer saves on every read (reduces write pressure)
  - _save_raw cleans up orphaned .tmp files on startup
"""
from __future__ import annotations

import calendar
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen

from core.config import (
    AMOUNT_TOLERANCE,
    BOT_TRIAL_DAYS,
    DAILY_FREE_REFRESH_LIMIT,
    MONTHLY_PLAN_USDT,
    QUARTERLY_PLAN_USDT,
    TRIAL_DAYS,
    USDT_TOKEN_ID,
    USER_STATUS_FILE,
    WALLET_ADDRESS,
    YEARLY_PLAN_USDT,
)
from core.encryption import decrypt_user_status, encrypt_user_status, get_device_id

logger = logging.getLogger(__name__)


class StatusIntegrityError(RuntimeError):
    """Existing user-status data is unreadable or belongs to another device."""


# ══════════════════════════════════════════════════════════════
# Module-level lock — تمام عملیات I/O از اینجا رد می‌شود
# ══════════════════════════════════════════════════════════════

_STATUS_LOCK = threading.RLock()


@contextmanager
def _cross_process_status_lock():
    """Serialize status read/modify/write operations across app processes."""
    lock_path = USER_STATUS_FILE + ".lock"
    lock_dir = os.path.dirname(lock_path)
    if lock_dir:
        os.makedirs(lock_dir, exist_ok=True)

    with open(lock_path, "a+b") as lock_file:
        # Windows byte-range locks require the target byte to exist.
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\\0")
            lock_file.flush()
        lock_file.seek(0)

        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

# ══════════════════════════════════════════════════════════════
# Constants
# ══════════════════════════════════════════════════════════════

VALID_PLAN_MONTHS: Tuple[int, ...] = (1, 3, 12)
MAX_TX_AGE_HOURS: int = 48
CLOCK_ROLLBACK_TOLERANCE_SEC: int = 3600
_REPLACE_RETRY_COUNT: int = 5
_REPLACE_RETRY_DELAY: float = 0.05  # ثانیه

_PLAN_PRICE_MAP: Dict[int, float] = {
    1:  float(MONTHLY_PLAN_USDT),
    3:  float(QUARTERLY_PLAN_USDT),
    12: float(YEARLY_PLAN_USDT),
}

# ══════════════════════════════════════════════════════════════
# Date / Time Helpers
# ══════════════════════════════════════════════════════════════

def _utc_today() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)

def _today_str() -> str:
    return _utc_today().strftime("%Y-%m-%d")

def _parse_date(d_str: Optional[str]) -> Optional[datetime]:
    if not d_str:
        return None
    try:
        return datetime.strptime(d_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None

def _days_since(date_str: Optional[str], today: datetime) -> Optional[int]:
    dt = _parse_date(date_str)
    if dt is None:
        return None
    return (today - dt).days

# ══════════════════════════════════════════════════════════════
# Status Normalization
# ══════════════════════════════════════════════════════════════

def _detect_rollback(status: Dict[str, Any]) -> bool:
    now = time.time()
    last = status.get("last_system_time", 0)
    rolled = last > now + CLOCK_ROLLBACK_TOLERANCE_SEC
    if rolled:
        logger.warning(
            "Clock rollback detected: last=%.0f now=%.0f diff=%.0fs",
            last, now, last - now,
        )
    return rolled

def _normalize(
    s: Dict[str, Any],
    did: str,
    *,
    _now: Optional[float] = None,
) -> Dict[str, Any]:
    now_sys = _now if _now is not None else time.time()
    today = _utc_today()
    today_str = today.strftime("%Y-%m-%d")
    rolled_back = _detect_rollback(s)

    s.setdefault("device_id", did)
    s.setdefault("plan", "free")

    if "trial_active" not in s:
        s["trial_active"] = True
        s["trial_start"] = today_str
    else:
        s.setdefault("trial_start", None)

    if "bot_trial_active" not in s:
        s["bot_trial_active"] = True
        s["bot_trial_start"] = s.get("trial_start", today_str)
    else:
        s.setdefault("bot_trial_start", None)

    s.setdefault("refresh_count", DAILY_FREE_REFRESH_LIMIT)
    s.setdefault("last_refresh_date", today_str)
    s.setdefault("used_tx_hashes", [])
    # Reading status must not mutate the persisted clock on every UI refresh.
    s.setdefault("last_system_time", now_sys)

    if s.get("trial_active"):
        days = _days_since(s.get("trial_start"), today)
        if rolled_back or days is None or days >= TRIAL_DAYS:
            s["trial_active"] = False
            s["trial_start"] = None

    if s.get("bot_trial_active"):
        days = _days_since(s.get("bot_trial_start"), today)
        if rolled_back or days is None or days >= BOT_TRIAL_DAYS:
            s["bot_trial_active"] = False
            s["bot_trial_start"] = None

    if s.get("plan", "free") != "free":
        exp_dt = _parse_date(s.get("plan_expiry"))
        if rolled_back or exp_dt is None or today > exp_dt:
            s["plan"] = "free"
            s["plan_expiry"] = None

    if (
        s.get("plan") == "free"
        and not s.get("trial_active")
        and s.get("last_refresh_date") != today_str
    ):
        s["refresh_count"] = DAILY_FREE_REFRESH_LIMIT
        s["last_refresh_date"] = today_str

    # Payment transaction IDs are replay-protection records. Never prune this
    # list: an old payment must not become reusable after an arbitrary count.

    return s

# ══════════════════════════════════════════════════════════════
# File I/O — همه زیر _STATUS_LOCK
# ══════════════════════════════════════════════════════════════

def _make_tmp_path() -> str:
    """
    نام فایل موقت یکتا برای هر Thread.
    جلوگیری از WinError 32 (file in use by another process).
    """
    tid = threading.get_ident()
    uid = uuid.uuid4().hex[:8]
    return f"{USER_STATUS_FILE}.{tid}.{uid}.tmp"

def _safe_replace(src: str, dst: str) -> None:
    """
    os.replace با Retry برای Windows.
    ویندوز گاهی فایل را هنوز باز نگه می‌دارد؛
    چند بار تلاش می‌کنیم قبل از اینکه خطا بدهیم.
    """
    last_exc: Optional[Exception] = None
    for attempt in range(_REPLACE_RETRY_COUNT):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if attempt < _REPLACE_RETRY_COUNT - 1:
                time.sleep(_REPLACE_RETRY_DELAY * (attempt + 1))
    raise last_exc  # type: ignore[misc]

def _cleanup_orphan_tmps() -> None:
    """فایل‌های .tmp باقی‌مانده از Crash قبلی را پاک می‌کند."""
    dir_path = os.path.dirname(USER_STATUS_FILE) or "."
    base = os.path.basename(USER_STATUS_FILE)
    try:
        for name in os.listdir(dir_path):
            if name.startswith(base) and name.endswith(".tmp"):
                try:
                    os.remove(os.path.join(dir_path, name))
                    logger.debug("Cleaned orphan tmp: %s", name)
                except OSError:
                    pass
    except OSError:
        pass

def _read_raw(did: str) -> Dict[str, Any]:
    """
    فایل رمزنگاری‌شده را می‌خواند.
    باید داخل _STATUS_LOCK فراخوانده شود.
    """
    if not os.path.exists(USER_STATUS_FILE):
        return {}
    try:
        with open(USER_STATUS_FILE, "rb") as f:
            raw = f.read()
        decrypted = decrypt_user_status(raw, did)
        # An empty result is the decryption API's failure sentinel. A valid
        # account status is never an empty object, so fail closed rather than
        # silently manufacturing a fresh trial.
        if isinstance(decrypted, dict) and decrypted:
            return decrypted
        raise StatusIntegrityError("User status could not be authenticated or decoded.")
    except StatusIntegrityError:
        raise
    except Exception as exc:
        logger.warning("Failed to read user status: %s", exc)
        raise StatusIntegrityError("User status file is unreadable.") from exc

def _write_raw(st: Dict[str, Any], did: str) -> None:
    """
    فایل رمزنگاری‌شده را می‌نویسد.
    باید داخل _STATUS_LOCK فراخوانده شود.
    از فایل موقت یکتا و Retry استفاده می‌کند.
    """
    dir_path = os.path.dirname(USER_STATUS_FILE)
    if dir_path:
        os.makedirs(dir_path, exist_ok=True)

    tmp_path = _make_tmp_path()
    try:
        with open(tmp_path, "wb") as f:
            f.write(encrypt_user_status(st, did))
            f.flush()
            os.fsync(f.fileno())
        _safe_replace(tmp_path, USER_STATUS_FILE)
    except Exception as exc:
        logger.error("Failed to save user status: %s", exc)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise

# ══════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════

def load_user_status(device_id: Optional[str] = None) -> Dict[str, Any]:
    """
    وضعیت کاربر را بارگذاری و Normalize می‌کند.
    فقط اگر Normalize تغییری ایجاد کرد می‌نویسد.
    """
    did = device_id or get_device_id()

    with _STATUS_LOCK, _cross_process_status_lock():
        _cleanup_orphan_tmps()
        try:
            st = _read_raw(did)
        except StatusIntegrityError:
            logger.error("User status integrity check failed; access is disabled until recovery.")
            return {
                "device_id": did, "plan": "free", "trial_active": False,
                "bot_trial_active": False, "refresh_count": 0,
                "status_integrity_error": True,
            }

        if st and st.get("device_id") != did:
            logger.error("User status belongs to a different device; refusing reset.")
            return {
                "device_id": did, "plan": "free", "trial_active": False,
                "bot_trial_active": False, "refresh_count": 0,
                "status_integrity_error": True,
            }

        before = str(st)
        st = _normalize(st, did)
        after = str(st)

        # فقط اگر چیزی تغییر کرد بنویس — کاهش فشار I/O
        if before != after:
            try:
                _write_raw(st, did)
            except Exception:
                pass  # لاگ در _write_raw انجام شده

    return st

def save_user_status(
    status: Dict[str, Any],
    device_id: Optional[str] = None,
) -> None:
    did = device_id or get_device_id()
    with _STATUS_LOCK, _cross_process_status_lock():
        # Never let a stale in-memory copy overwrite an existing damaged file.
        existing = _read_raw(did)
        if existing and existing.get("device_id") != did:
            raise StatusIntegrityError("Existing user status belongs to another device.")
        # Preserve the local replay ledger when callers save an older in-memory
        # snapshot; otherwise an unrelated settings update could erase used hashes.
        incoming = dict(status)
        old_hashes = existing.get("used_tx_hashes", []) if isinstance(existing, dict) else []
        new_hashes = incoming.get("used_tx_hashes", [])
        if not isinstance(old_hashes, list):
            old_hashes = []
        if not isinstance(new_hashes, list):
            new_hashes = []
        merged = {str(item).lower() for item in old_hashes}
        incoming["used_tx_hashes"] = list(old_hashes) + [
            item for item in new_hashes if str(item).lower() not in merged
        ]
        st = _normalize(incoming, did)
        st["last_system_time"] = time.time()
        _write_raw(st, did)

def _save_raw(st: Dict[str, Any], did: str) -> None:
    """
    Backward-compatible wrapper.
    کدهای قدیمی که مستقیم _save_raw صدا می‌زدند را پشتیبانی می‌کند.
    """
    with _STATUS_LOCK, _cross_process_status_lock():
        _write_raw(st, did)

# ══════════════════════════════════════════════════════════════
# Status Query API
# ══════════════════════════════════════════════════════════════

def is_premium_active(
    device_id: Optional[str] = None,
    status: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return whether the locally stored, device-bound Premium period is active.

    This is intentionally a convenience gate, not a tamper-proof entitlement.
    """
    st = status if status is not None else load_user_status(device_id)
    if st.get("status_integrity_error"):
        return False
    if st.get("plan") == "free":
        return False
    expiry = _parse_date(st.get("plan_expiry"))
    return bool(expiry and _utc_today().date() <= expiry.date())

def has_bot_access(
    device_id: Optional[str] = None,
    status: Optional[Dict[str, Any]] = None,
) -> bool:
    st = status if status is not None else load_user_status(device_id)
    return is_premium_active(status=st) or bool(st.get("bot_trial_active"))

def can_refresh(
    device_id: Optional[str] = None,
    status: Optional[Dict[str, Any]] = None,
) -> bool:
    st = status if status is not None else load_user_status(device_id)
    return (
        bool(st.get("trial_active"))
        or is_premium_active(status=st)
        or st.get("refresh_count", 0) > 0
    )

def consume_refresh(device_id: Optional[str] = None) -> bool:
    """
    FIX — عملیات Read-Modify-Write اتمیک زیر Lock.
    قبلاً load و save جداگانه بودند و Race Condition داشتند.
    """
    did = device_id or get_device_id()
    with _STATUS_LOCK, _cross_process_status_lock():
        try:
            st = _read_raw(did)
        except StatusIntegrityError:
            logger.error("Refresh denied because user status failed integrity validation.")
            return False
        if st and st.get("device_id") != did:
            logger.error("Refresh denied because user status belongs to another device.")
            return False
        st = _normalize(st, did)

        if st.get("trial_active") or is_premium_active(status=st):
            return True

        if st.get("refresh_count", 0) > 0:
            st["refresh_count"] -= 1
            st["last_system_time"] = time.time()
            try:
                _write_raw(st, did)
            except Exception:
                logger.error("Refresh denied because updated credit could not be persisted.")
                return False
            return True

        return False

def get_status_summary(
    device_id: Optional[str] = None,
    status: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    st = status if status is not None else load_user_status(device_id)
    today = _utc_today()

    trial_days_left = None
    if st.get("trial_active"):
        days = _days_since(st.get("trial_start"), today)
        if days is not None:
            trial_days_left = max(0, TRIAL_DAYS - days)

    bot_trial_days_left = None
    if st.get("bot_trial_active"):
        days = _days_since(st.get("bot_trial_start"), today)
        if days is not None:
            bot_trial_days_left = max(0, BOT_TRIAL_DAYS - days)

    plan_days_left = None
    plan_expiry = st.get("plan_expiry")
    if plan_expiry and st.get("plan", "free") != "free":
        exp_dt = _parse_date(plan_expiry)
        if exp_dt:
            plan_days_left = max(0, (exp_dt - today).days)

    return {
        "plan":               st.get("plan", "free"),
        "trial_active":       bool(st.get("trial_active")),
        "trial_days_left":    trial_days_left,
        "bot_trial_active":   bool(st.get("bot_trial_active")),
        "bot_trial_days_left": bot_trial_days_left,
        "refresh_count":      st.get("refresh_count", 0),
        "plan_expiry":        plan_expiry,
        "plan_days_left":     plan_days_left,
        "can_refresh":        can_refresh(status=st),
        "has_bot_access":     has_bot_access(status=st),
        "is_premium":         is_premium_active(status=st),
    }

# ══════════════════════════════════════════════════════════════
# Plan Activation
# ══════════════════════════════════════════════════════════════

def activate_premium_plan(
    months: int,
    device_id: Optional[str] = None,
    *,
    tx_hash: Optional[str] = None,
) -> None:
    """Compatibility entry point; a raw local call is never proof of payment."""
    if months not in VALID_PLAN_MONTHS:
        raise ValueError(
            f"Invalid plan duration: {months}. Must be one of {VALID_PLAN_MONTHS}."
        )
    raise PermissionError(
        "Use verify_usdt_transaction so the blockchain transfer is checked first."
    )


def _grant_verified_local_entitlement(
    months: int,
    tx_hash: str,
    device_id: Optional[str] = None,
) -> None:
    """Persist a locally verified payment and entitlement as one locked operation.

    This is a best-effort offline desktop ledger, not tamper-proof licensing:
    a user controlling the machine can patch the client or its local state.
    """
    did = device_id or get_device_id()
    normalized_hash = tx_hash.lower()
    with _STATUS_LOCK, _cross_process_status_lock():
        st = _read_raw(did)
        if st and st.get("device_id") != did:
            raise StatusIntegrityError("Existing user status belongs to another device.")
        st = _normalize(st, did)
        used = st.get("used_tx_hashes", [])
        if not isinstance(used, list):
            used = []
        if normalized_hash in {str(item).lower() for item in used}:
            raise ValueError("This transaction hash has already been used.")

        today = _utc_today().date()
        current_expiry = _parse_date(st.get("plan_expiry"))
        base_date = current_expiry.date() if (
            st.get("plan", "free") != "free"
            and current_expiry is not None
            and current_expiry.date() > today
        ) else today
        month_index = base_date.month - 1 + months
        year = base_date.year + month_index // 12
        month = month_index % 12 + 1
        day = min(base_date.day, calendar.monthrange(year, month)[1])
        expiry = datetime(year, month, day, tzinfo=timezone.utc)

        used.append(normalized_hash)
        st["used_tx_hashes"] = used
        st["plan"] = f"{months}months"
        st["plan_expiry"] = expiry.strftime("%Y-%m-%d")
        st["last_system_time"] = time.time()
        _write_raw(st, did)


# ══════════════════════════════════════════════════════════════
# Payment Verification
# ══════════════════════════════════════════════════════════════

def _validate_tx_response(
    resp: Dict[str, Any],
    expected_amount: float,
    tx_hash: str,
) -> Tuple[bool, str]:
    """
    Validate the documented TronScan /api/transaction-info response.

    IMPORTANT: trigger_info.parameter describes the contract call and is not
    proof that a TRC20 Transfer event actually executed. Only a successful
    event entry (status=0) from trc20TransferInfo is accepted.
    """
    if not isinstance(resp, dict) or not resp:
        return False, "TronScan returned no transaction data."

    returned_hash = resp.get("hash")
    if not isinstance(returned_hash, str) or returned_hash.lower() != tx_hash.lower():
        return False, "Transaction hash is missing or does not match the requested hash."

    if resp.get("confirmed") is not True:
        return False, "Transaction is not confirmed on the TRON blockchain."

    if resp.get("revert") is not False:
        return False, "Transaction execution status is missing or indicates a revert."

    if resp.get("contractRet") != "SUCCESS":
        return False, f"Transaction failed: {resp.get('contractRet', 'UNKNOWN')}"

    confirmations = resp.get("confirmations")
    if isinstance(confirmations, bool) or not isinstance(confirmations, int) or confirmations < 1:
        return False, "Transaction confirmation count is missing or invalid."

    # TronScan documents the sender at the top level using camelCase.
    if not isinstance(resp.get("ownerAddress"), str) or not resp["ownerAddress"]:
        return False, "Transaction sender (ownerAddress) is missing."

    ts = resp.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts <= 0:
        return False, "Transaction timestamp is missing or invalid."

    try:
        tx_time = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return False, "Transaction timestamp is invalid."

    now = datetime.now(timezone.utc)
    age = now - tx_time
    if age < timedelta(seconds=-60):
        return False, "Transaction timestamp is in the future."
    if age > timedelta(hours=MAX_TX_AGE_HOURS):
        return False, (
            f"Transaction too old ({age.days}d {age.seconds // 3600}h). "
            f"Must be within {MAX_TX_AGE_HOURS}h."
        )

    events = resp.get("trc20TransferInfo")
    if not isinstance(events, list) or not events:
        return False, "No TRC20 transfer event was found in the transaction."

    # Accept only a successful parsed Transfer event. Decoded trigger_info
    # parameters are deliberately never used as payment evidence.
    matching_events = []
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("status") not in (0, "0"):
            continue
        if event.get("contract_address") != USDT_TOKEN_ID:
            continue
        if event.get("symbol") != "USDT":
            continue
        if event.get("type") != "Transfer":
            continue
        if event.get("tokenType") not in (None, "trc20"):
            continue
        if event.get("to_address") != WALLET_ADDRESS:
            continue
        matching_events.append(event)

    if not matching_events:
        return False, "No successful USDT transfer event to the configured wallet was found."

    try:
        expected = Decimal(str(expected_amount))
    except InvalidOperation:
        return False, "Configured plan amount is invalid."

    for event in matching_events:
        try:
            decimals = int(event.get("decimals"))
            raw_amount = event.get("amount_str")
            if decimals != 6 or not isinstance(raw_amount, (str, int)):
                continue
            if isinstance(raw_amount, bool) or not re.fullmatch(r"[0-9]+", str(raw_amount)):
                continue
            actual = Decimal(int(raw_amount)) / (Decimal(10) ** decimals)
        except (TypeError, ValueError, InvalidOperation, OverflowError):
            continue

        # The sender pays network fees separately; the received TRC20 amount
        # must match the advertised plan price exactly.
        if actual == expected:
            return True, ""

    return False, (
        f"No matching successful USDT transfer amount. Expected exactly "
        f"{expected_amount:.2f} USDT."
    )

def _fetch_tronscan_transaction(tx_hash: str) -> Dict[str, Any]:
    """Fetch one transaction from the public TronScan API (read-only)."""
    url = f"https://apilist.tronscanapi.com/api/transaction-info?hash={tx_hash}"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "CryptoScanTrader/1.0"})
    with urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("TronScan returned an unexpected response.")
    return payload


def verify_usdt_transaction(
    tx_hash: str,
    months: int,
    fetch_func: Optional[Callable] = None,
    device_id: Optional[str] = None,
) -> Tuple[bool, str]:
    """Verify a confirmed USDT TRC20 transfer and grant a local best-effort plan.

    The local replay list prevents accidental reuse on this installation only.
    It cannot stop a determined user from modifying the desktop application or
    copying/rewriting local files. There is deliberately no paid server dependency.
    """
    tx_hash = (tx_hash or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", tx_hash):
        return False, "Transaction hash must contain exactly 64 hexadecimal characters."
    if months not in VALID_PLAN_MONTHS:
        return False, f"Invalid months: {months}."

    did = device_id or get_device_id()
    try:
        # Check local replay before making a network request.
        current = load_user_status(did)
        if current.get("status_integrity_error"):
            return False, "Local account data failed its integrity check; payment was not activated."
        used = current.get("used_tx_hashes", [])
        if isinstance(used, list) and tx_hash.lower() in {str(item).lower() for item in used}:
            return False, "This transaction hash has already been used on this device."

        if fetch_func is None:
            response = _fetch_tronscan_transaction(tx_hash)
        else:
            response = fetch_func(tx_hash)
        expected_amount = _PLAN_PRICE_MAP[months]
        valid, reason = _validate_tx_response(response, expected_amount, tx_hash)
        if not valid:
            return False, reason

        # The grant helper checks the replay list again while holding the
        # cross-process lock, preventing two app instances racing on one device.
        _grant_verified_local_entitlement(months, tx_hash, did)
        return True, "Payment verified. Premium is now active on this device."
    except (OSError, TimeoutError, ValueError, StatusIntegrityError) as exc:
        logger.warning("Local Premium verification failed: %s", exc)
        return False, str(exc) or "Payment verification failed."
    except Exception as exc:
        logger.exception("Unexpected local Premium verification error.")
        return False, f"Could not verify the transaction: {exc}"

def verify_usdt_transaction_gui(
    tx_hash: str,
    months: int,
    parent_widget=None,
    fetch_func: Optional[Callable] = None,
    device_id: Optional[str] = None,
) -> Tuple[bool, str]:
    return verify_usdt_transaction(tx_hash, months, fetch_func, device_id)