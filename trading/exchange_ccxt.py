# ===== trading/exchange_ccxt.py =====
# Universal CCXT Client – robust symbol resolution, precision handling,
# retries with error classification, time sync fallback, and market-buy fix.

from __future__ import annotations

import logging
import math
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from .exchange_base import ExchangeBase

logger = logging.getLogger(__name__)

try:
    import ccxt  # type: ignore
except Exception:
    ccxt = None


class CCXTClient(ExchangeBase):
    """
    Exchange client using the ccxt unified library.

    Supports spot and futures markets with automatic symbol resolution,
    retry logic, time synchronisation, and safe handling of market buy orders.
    """

    EXCHANGE_ALIASES: Dict[str, str] = {
        "lbank": "lbank2",
        "lbank2": "lbank2",
    }

    DEFAULT_RECV_WINDOW = 300_000  # ms
    MAX_RETRIES = 3

    # Errors that should NOT be retried
    FATAL_ERRORS = (
        ccxt.AuthenticationError,
        ccxt.PermissionDenied,
        ccxt.BadRequest,
        ccxt.InvalidOrder,
        ccxt.InsufficientFunds,
    ) if ccxt else ()

    def __init__(
        self,
        exchange_id: str,
        api_key: str = "",
        api_secret: str = "",
        password: str = "",
        testnet: bool = False,
        futures: bool = False,
        options: Optional[Dict[str, Any]] = None,
        quote_currency: str = "USDT",
    ):
        super().__init__(api_key, api_secret, testnet)

        if ccxt is None:
            raise ImportError(
                "ccxt is not installed. Install it with: pip install -U ccxt"
            )

        self.quote_currency = (quote_currency or "USDT").upper()
        self.exchange_id = (exchange_id or "lbank2").lower()

        # Resolve alias (e.g. lbank -> lbank2)
        if self.exchange_id in self.EXCHANGE_ALIASES:
            mapped = self.EXCHANGE_ALIASES[self.exchange_id]
            if mapped != self.exchange_id:
                logger.info("Using mapped exchange ID: %s -> %s", self.exchange_id, mapped)
            self.exchange_id = mapped

        self.futures = bool(futures)
        self._time_difference: Optional[int] = None

        if not hasattr(ccxt, self.exchange_id):
            raise ValueError(f"Exchange '{exchange_id}' not supported by CCXT")

        exchange_class = getattr(ccxt, self.exchange_id)

        # Market type: spot -> "spot"; futures -> "swap" (best default)
        default_type = "swap" if self.futures else "spot"

        ccxt_options: Dict[str, Any] = {
            "apiKey": self.api_key or "",
            "secret": self.api_secret or "",
            "enableRateLimit": True,
            "options": {
                "defaultType": default_type,
                "adjustForTimeDifference": True,
                "recvWindow": self.DEFAULT_RECV_WINDOW,
            },
        }

        # Merge user‑supplied options
        if options:
            for k, v in options.items():
                if k == "options" and isinstance(v, dict):
                    ccxt_options["options"].update(v)
                else:
                    ccxt_options[k] = v

        # LBank specific defaults
        if self.exchange_id == "lbank2":
            ccxt_options["options"].setdefault("api", "v2")
            ccxt_options["options"].setdefault("recvWindow", self.DEFAULT_RECV_WINDOW)

        if password:
            ccxt_options["password"] = password

        # Never enable raw CCXT request logging: signed URLs and API-key
        # headers can appear in verbose output.
        ccxt_options["verbose"] = False

        # Instantiate the exchange
        try:
            self.exchange = exchange_class(ccxt_options)
        except Exception as e:
            logger.error(
                "Failed to instantiate ccxt exchange %s (%s); details redacted.",
                self.exchange_id, type(e).__name__,
            )
            raise

        # Sandbox/testnet must be positively enabled. Silently continuing after
        # a failed sandbox switch can send a test run to production endpoints.
        self._sandbox_enabled = False
        if testnet:
            self._enable_sandbox_mode()

        # Load markets
        self._ensure_markets_loaded()

        # Initial time synchronisation
        self._sync_time()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _enable_sandbox_mode(self) -> None:
        """Enable exchange sandbox mode or fail closed; never silently fall back."""
        setter = getattr(self.exchange, "set_sandbox_mode", None)
        if not callable(setter):
            raise RuntimeError(
                f"Testnet was requested but {self.exchange_id} does not expose "
                "CCXT set_sandbox_mode; refusing to connect."
            )
        try:
            setter(True)
        except Exception as exc:
            raise RuntimeError(
                f"Could not enable testnet mode for {self.exchange_id}; "
                "refusing to connect."
            ) from exc
        self._sandbox_enabled = True
        logger.info("Sandbox mode enabled for %s", self.exchange_id)

    def _ensure_markets_loaded(self, retries: int = 3, backoff: float = 2.0) -> None:
        """Load market data with retry logic."""
        for attempt in range(1, retries + 1):
            try:
                self.exchange.load_markets()
                count = len(getattr(self.exchange, "markets", {}) or {})
                logger.info("Loaded %d markets for %s", count, self.exchange_id)
                return
            except Exception as e:
                logger.warning(
                    "Failed to load markets (attempt %s/%s; %s); details redacted.",
                    attempt, retries, type(e).__name__,
                )
                time.sleep(backoff * attempt)
        raise RuntimeError(f"Could not load markets for {self.exchange_id}")

    def _sync_time(self) -> None:
        """
        Synchronise local time with the exchange server.
        Uses `load_time_difference` if available; otherwise `fetch_time`.
        """
        try:
            if hasattr(self.exchange, "load_time_difference"):
                self.exchange.load_time_difference()
                self._time_difference = getattr(self.exchange, "time_difference", None)
            else:
                server_time = self.exchange.fetch_time()
                local_time = int(time.time() * 1000)
                self._time_difference = server_time - local_time
            if self._time_difference is not None:
                self.exchange.options["timeDifference"] = self._time_difference
                logger.debug("Time difference synced: %d ms", self._time_difference)
        except Exception as e:
            logger.warning(
                "Initial time sync failed (%s); will retry on first request. Details redacted.",
                type(e).__name__,
            )

    def _call(
        self,
        fn: Callable,
        *args,
        retries: int = MAX_RETRIES,
        backoff: float = 1.0,
        **kwargs,
    ) -> Any:
        """
        Call an exchange method with retry logic.
        Skips retries for fatal (non-recoverable) errors.
        """
        last_exc: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                return fn(*args, **kwargs)
            except self.FATAL_ERRORS as e:
                logger.error(
                    "Fatal exchange call %s failed (%s); details redacted.",
                    getattr(fn, "__name__", str(fn)), type(e).__name__,
                )
                raise
            except Exception as e:
                last_exc = e
                logger.warning(
                    "Attempt %s/%s failed for %s (%s); details redacted.",
                    attempt, retries, getattr(fn, "__name__", str(fn)),
                    type(e).__name__,
                )
                time.sleep(backoff * attempt)
        # After all retries
        if last_exc:
            raise last_exc
        raise RuntimeError("Call failed unexpectedly")

    def _ensure_recv_window(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Ensure `recvWindow` is present in request parameters."""
        p = params.copy() if params else {}
        p.setdefault("recvWindow", self.DEFAULT_RECV_WINDOW)
        return p

    # ------------------------------------------------------------------
    # Abstract contract shims
    # ------------------------------------------------------------------
    def _request(self, method: str, endpoint: str,
                 params: Optional[Dict] = None, signed: bool = False) -> Any:
        """Low‑level request (used for debugging or custom calls)."""
        params = params or {}
        if hasattr(self.exchange, "request"):
            try:
                return self._call(self.exchange.request, endpoint, method.upper(), params)
            except Exception:
                return self._call(self.exchange.request, endpoint, "public", method.upper(), params)
        raise NotImplementedError(f"Low-level request not supported for {self.exchange_id}")

    def _sign_request(self, method: str, endpoint: str,
                      params: Optional[Dict] = None) -> Dict:
        return params.copy() if params else {}

    # ------------------------------------------------------------------
    # Time helpers
    # ------------------------------------------------------------------
    def get_server_time(self) -> int:
        """Return server time in milliseconds (fetched via API)."""
        return self._call(self.exchange.fetch_time)

    # ------------------------------------------------------------------
    # Symbol resolution (improved)
    # ------------------------------------------------------------------
    def resolve_symbol(self, symbol: str) -> str:
        """
        Convert a user‑friendly symbol to an exchange‑specific market symbol.

        Supports formats: BTC/USDT, BTCUSDT, BTC-USDT, BTCUSDT:USDT, etc.
        """
        if not symbol or not isinstance(symbol, str):
            raise ValueError("Empty symbol")

        if not getattr(self.exchange, "markets", None):
            self._ensure_markets_loaded()

        markets: Dict[str, Any] = getattr(self.exchange, "markets", None) or {}
        if not markets:
            raise ValueError("No markets loaded; cannot resolve symbol")

        s = symbol.strip().upper()

        # Direct match
        if s in markets:
            return s

        # Try to use CCXT's own market resolver (handles most edge cases)
        try:
            market = self.exchange.market(s)
            if market:
                return market["symbol"]
        except Exception:
            pass

        # Fallback: parse base/quote manually
        base: Optional[str] = None
        quote: Optional[str] = None

        if "/" in s:
            parts = s.replace(" ", "").split("/", 1)
            base = parts[0].upper()
            quote = parts[1].upper()
        else:
            candidate_quotes = [self.quote_currency, "USDT", "USDC", "USD", "BTC", "ETH"]
            for q in candidate_quotes:
                if s.endswith(q) and len(s) > len(q):
                    base = s[:-len(q)]
                    quote = q
                    break
            if base is None:
                base = s
                quote = self.quote_currency

        # Find by base and quote (with optional settlement currency for futures)
        for m in markets.values():
            if not m:
                continue
            if (m.get("base") or "").upper() != (base or ""):
                continue
            if (m.get("quote") or "").upper() != (quote or ""):
                continue

            # For futures, check settlement matches quote (or is empty)
            if self.futures:
                settle = (m.get("settle") or m.get("settlement") or "").upper()
                if settle and settle != (quote or ""):
                    continue

            ms = m.get("symbol")
            if ms:
                return str(ms)

        # Last resort: strip all separators and compare
        ss = s.replace("/", "").replace(":", "").replace("-", "")
        for k in markets.keys():
            kk = str(k).upper().replace("/", "").replace(":", "").replace("-", "")
            if kk == ss:
                return str(k)

        raise ValueError(
            f"Symbol {symbol} not supported by exchange {self.exchange_id}"
        )

    def is_symbol_supported(self, symbol: str) -> bool:
        try:
            self.resolve_symbol(symbol)
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Connection check
    # ------------------------------------------------------------------
    def is_connected(self) -> bool:
        """Return True if markets are loaded (basic connectivity check)."""
        return bool(getattr(self.exchange, "markets", None))

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------
    def get_ticker(self, symbol: str) -> Dict[str, Any]:
        formatted = self.resolve_symbol(symbol)
        t = self._call(self.exchange.fetch_ticker, formatted)
        return {
            "symbol": t.get("symbol"),
            "last": t.get("last"),
            "close": t.get("close"),
            "bid": t.get("bid"),
            "ask": t.get("ask"),
            "volume": t.get("baseVolume") or t.get("volume"),
            "quote_volume": t.get("quoteVolume"),
            "timestamp": t.get("timestamp"),
            "datetime": t.get("datetime"),
            "raw": t,
        }

    def get_klines(self, symbol: str, interval: str, limit: int = 500) -> List[Dict[str, Any]]:
        formatted = self.resolve_symbol(symbol)
        ohlcv = self._call(
            self.exchange.fetch_ohlcv, formatted, timeframe=interval, limit=limit
        )
        out: List[Dict[str, Any]] = []
        for c in ohlcv or []:
            out.append({
                "timestamp": int(c[0]),
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
                "volume": float(c[5]) if len(c) > 5 and c[5] is not None else 0.0,
            })
        return out

    def get_order_book(self, symbol: str, limit: int = 100) -> Dict[str, Any]:
        formatted = self.resolve_symbol(symbol)
        ob = self._call(self.exchange.fetch_order_book, formatted, limit)
        bids = [[float(b[0]), float(b[1])] for b in (ob.get("bids", []) or [])[:limit]]
        asks = [[float(a[0]), float(a[1])] for a in (ob.get("asks", []) or [])[:limit]]
        return {"bids": bids, "asks": asks}

    # ------------------------------------------------------------------
    # Balances (improved)
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_balance_map(values: Any) -> Dict[str, float]:
        normalized: Dict[str, float] = {}
        if not isinstance(values, dict):
            return normalized
        for asset, amount in values.items():
            if amount is None:
                continue
            try:
                value = float(amount)
                if value >= 0 and value == value and value not in (float("inf"), float("-inf")):
                    normalized[str(asset).upper()] = value
            except (TypeError, ValueError):
                continue
        return normalized

    def get_balance_snapshot(self) -> Dict[str, Dict[str, float]]:
        """Return free, used and total balances for safe read-only reconciliation."""
        try:
            raw = self._call(self.exchange.fetch_balance)
        except Exception:
            raw = self._call(self.exchange.fetch_balance, {})
        if not isinstance(raw, dict):
            raise RuntimeError("Exchange returned an invalid account-balance payload.")
        free = self._normalize_balance_map(raw.get("free"))
        used = self._normalize_balance_map(raw.get("used"))
        total = self._normalize_balance_map(raw.get("total"))
        if not total:
            # Some CCXT adapters omit total while providing free and used.
            assets = set(free) | set(used)
            total = {asset: free.get(asset, 0.0) + used.get(asset, 0.0) for asset in assets}
        if not free and not used and not total:
            raise RuntimeError("Exchange returned no usable account-balance fields.")
        return {"free": free, "used": used, "total": total}

    def get_balances(self) -> Dict[str, float]:
        """Return available free balances, preserving the ExchangeBase contract."""
        snapshot = self.get_balance_snapshot()
        return snapshot["free"] or snapshot["total"]

    def get_balance(self, currency: str) -> float:
        c = (currency or "").strip().upper()
        return self.get_balances().get(c, 0.0)

    # ------------------------------------------------------------------
    # Trading
    # ------------------------------------------------------------------
    def _validate_binance_spot_order_constraints(
        self, symbol: str, side: str, order_type: str, quantity: float,
        price: Optional[float],
    ) -> None:
        """Fail closed on Binance Spot amount and notional market filters."""
        if self.exchange_id != "binance" or self.futures:
            return
        market = self.exchange.market(symbol)
        if not isinstance(market, dict):
            raise ValueError("Binance market metadata is unavailable; order refused.")

        limits = market.get("limits") or {}
        amount_limits = limits.get("amount") or {}
        cost_limits = limits.get("cost") or {}
        min_amount = amount_limits.get("min")
        max_amount = amount_limits.get("max")
        min_cost = cost_limits.get("min")
        max_cost = cost_limits.get("max")
        step_sizes: List[float] = []

        info = market.get("info") or {}
        filters = info.get("filters") or []
        market_order = str(order_type).lower() == "market"
        for item in filters:
            if not isinstance(item, dict):
                continue
            filter_type = str(item.get("filterType") or "").upper()
            if filter_type in {"LOT_SIZE", "MARKET_LOT_SIZE"}:
                if filter_type == "MARKET_LOT_SIZE" and not market_order:
                    continue
                if item.get("minQty") not in (None, ""):
                    min_amount = max(float(min_amount or 0), float(item["minQty"]))
                if item.get("maxQty") not in (None, ""):
                    candidate = float(item["maxQty"])
                    max_amount = min(float(max_amount), candidate) if max_amount is not None else candidate
                if item.get("stepSize") not in (None, ""):
                    step_size = float(item["stepSize"])
                    if not math.isfinite(step_size) or step_size <= 0:
                        raise ValueError("Binance order step size is invalid; order refused.")
                    step_sizes.append(step_size)
            elif filter_type in {"MIN_NOTIONAL", "NOTIONAL"}:
                apply_min = (
                    item.get("applyToMarket", True)
                    if filter_type == "MIN_NOTIONAL"
                    else item.get("applyMinToMarket", True)
                )
                apply_max = (
                    True if filter_type == "MIN_NOTIONAL"
                    else item.get("applyMaxToMarket", True)
                )
                if item.get("minNotional") not in (None, "") and (
                    not market_order or apply_min is not False
                ):
                    min_cost = max(float(min_cost or 0), float(item["minNotional"]))
                if item.get("maxNotional") not in (None, "") and (
                    not market_order or apply_max is not False
                ):
                    candidate = float(item["maxNotional"])
                    max_cost = min(float(max_cost), candidate) if max_cost is not None else candidate

        if min_amount is not None and quantity < float(min_amount):
            raise ValueError(f"Order quantity {quantity} is below Binance minimum amount {min_amount}.")
        if max_amount is not None and quantity > float(max_amount):
            raise ValueError(f"Order quantity {quantity} exceeds Binance maximum amount {max_amount}.")
        for step_size in step_sizes:
            step_units = quantity / step_size
            if not math.isclose(step_units, round(step_units), rel_tol=0.0, abs_tol=1e-8):
                raise ValueError(
                    f"Order quantity {quantity} is not a multiple of Binance step size {step_size}."
                )

        if min_cost is None and max_cost is None:
            return
        reference_price = price
        if reference_price is None or not math.isfinite(float(reference_price)) or float(reference_price) <= 0:
            ticker = self._call(self.exchange.fetch_ticker, symbol)
            if not isinstance(ticker, dict):
                raise ValueError("Cannot verify Binance minimum notional without a valid ticker.")
            candidates = (
                (ticker.get("ask"), ticker.get("last"), ticker.get("close"))
                if side == "buy" else
                (ticker.get("bid"), ticker.get("last"), ticker.get("close"))
            )
            reference_price = next(
                (float(value) for value in candidates
                 if value not in (None, "") and math.isfinite(float(value)) and float(value) > 0),
                None,
            )
        if reference_price is None:
            raise ValueError("Cannot verify Binance minimum notional; order refused.")
        notional = float(quantity) * float(reference_price)
        if min_cost is not None and notional < float(min_cost):
            raise ValueError(
                f"Order notional {notional:.12g} is below Binance minimum notional {min_cost}."
            )
        if max_cost is not None and notional > float(max_cost):
            raise ValueError(
                f"Order notional {notional:.12g} exceeds Binance maximum notional {max_cost}."
            )

    def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        price: Optional[float] = None,
        stop_price: Optional[float] = None,
        time_in_force: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        if self.exchange_id == "binance" and not bool(
            getattr(self, "_sandbox_enabled", False)
        ):
            raise RuntimeError(
                "Direct Binance Production order submission is disabled; "
                "use the application safety gate and Binance Spot Testnet."
            )
        formatted = self.resolve_symbol(symbol)
        side_l = (side or "").lower().strip()
        type_l = (order_type or "").lower().strip()
        normalized_type = "".join(ch for ch in type_l if ch.isalnum())
        if "stop" in normalized_type or "takeprofit" in normalized_type:
            raise NotImplementedError(
                f"Native protective order type '{order_type}' is not enabled for "
                f"{self.exchange_id}. Use an exchange-specific, testnet-verified "
                "adapter; generic stopPrice/triggerPrice parameters are unsafe."
            )

        params: Dict[str, Any] = kwargs.copy()
        if stop_price is not None:
            params.setdefault("stopPrice", stop_price)
            params.setdefault("triggerPrice", stop_price)
        if time_in_force:
            params.setdefault("timeInForce", time_in_force)

        params = self._ensure_recv_window(params)

        # Precision failures must never fall through to an unrounded live order.
        try:
            requested_quantity = float(quantity)
            if not math.isfinite(requested_quantity) or requested_quantity <= 0:
                raise ValueError("Order quantity must be a positive finite number.")
            quantity = float(self.exchange.amount_to_precision(formatted, requested_quantity))
        except Exception as exc:
            raise ValueError("Could not safely apply exchange amount precision; order refused.") from exc
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("Rounded order quantity is not positive and finite; order refused.")

        if price is not None:
            try:
                requested_price = float(price)
                if not math.isfinite(requested_price) or requested_price <= 0:
                    raise ValueError("Order price must be a positive finite number.")
                price = float(self.exchange.price_to_precision(formatted, requested_price))
            except Exception as exc:
                raise ValueError("Could not safely apply exchange price precision; order refused.") from exc
            if not math.isfinite(price) or price <= 0:
                raise ValueError("Rounded order price is not positive and finite; order refused.")

        self._validate_binance_spot_order_constraints(
            formatted, side_l, type_l, quantity, price
        )

        # Market buy requires price on many exchanges
        if type_l == "market" and side_l == "buy":
            requires_price = getattr(
                self.exchange, "createMarketBuyOrderRequiresPrice", False
            )
            if requires_price and price is None:
                t = self._call(self.exchange.fetch_ticker, formatted)
                px = t.get("ask") or t.get("last") or t.get("close")
                if px is None:
                    raise ValueError("Could not determine price for market-buy order")
                try:
                    price = float(self.exchange.price_to_precision(formatted, float(px)))
                except Exception:
                    price = float(px)

        # Order creation is not idempotent: a timeout can happen after the
        # exchange accepted the order. Never retry this side effect blindly;
        # reconcile by clientOrderId before any resubmission.
        raw = self.exchange.create_order(
            formatted,
            type_l,
            side_l,
            float(quantity),
            price,
            params,
        )
        return self._enrich_order_fee_from_trades(self._parse_order(raw))

    def _require_binance_spot_testnet(self) -> None:
        """Require Binance Spot sandbox mode and the actual Testnet REST host."""
        if self.exchange_id != "binance" or self.futures:
            raise NotImplementedError("Protective OCO is implemented for Binance Spot only.")
        if not getattr(self, "_sandbox_enabled", False):
            raise RuntimeError(
                "Binance OCO endpoints are restricted to an explicitly enabled Testnet."
            )
        urls = getattr(getattr(self, "exchange", None), "urls", None)
        api_urls = urls.get("api") if isinstance(urls, dict) else None

        def hosts(value: Any):
            if isinstance(value, str):
                yield (urlparse(value).hostname or "").lower()
            elif isinstance(value, dict):
                for nested in value.values():
                    yield from hosts(nested)
            elif isinstance(value, (list, tuple)):
                for nested in value:
                    yield from hosts(nested)

        if "testnet.binance.vision" not in set(hosts(api_urls)):
            raise RuntimeError(
                "Binance OCO endpoints require the resolved REST host "
                "testnet.binance.vision; refusing an unverified endpoint."
            )

    def _require_binance_spot_production_readonly(self) -> None:
        """Require the exact Binance Spot Production REST host for read-only queries."""
        if self.exchange_id != "binance" or self.futures:
            raise NotImplementedError("Production recovery queries require Binance Spot.")
        if getattr(self, "_sandbox_enabled", False):
            raise RuntimeError("Production recovery queries refuse an enabled sandbox.")
        urls = getattr(getattr(self, "exchange", None), "urls", None)
        api_urls = urls.get("api") if isinstance(urls, dict) else None

        def hosts(value: Any):
            if isinstance(value, str):
                yield (urlparse(value).hostname or "").lower()
            elif isinstance(value, dict):
                for nested in value.values():
                    yield from hosts(nested)
            elif isinstance(value, (list, tuple)):
                for nested in value:
                    yield from hosts(nested)

        if "api.binance.com" not in set(hosts(api_urls)):
            raise RuntimeError(
                "Production recovery queries require the resolved REST host "
                "api.binance.com; refusing an unverified endpoint."
            )

    def place_protective_oco(
        self,
        symbol: str,
        quantity: float,
        stop_price: float,
        take_profit_price: float,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Place a Binance Spot OCO: LIMIT_MAKER take-profit + market STOP_LOSS.
        The request is deliberately sent once; an ambiguous network result must
        be reconciled, never retried as a second order list.
        """
        self._require_binance_spot_testnet()
        if not getattr(self, "_sandbox_enabled", False):
            raise RuntimeError(
                "Binance OCO submission is restricted to an explicitly enabled Testnet "
                "in this remediation branch."
            )

        formatted = self.resolve_symbol(symbol)
        market = self.exchange.market(formatted)
        market_id = str(market.get("id") or "")
        if not market_id:
            raise RuntimeError(f"Binance market ID is unavailable for {formatted}.")

        qty = float(self.exchange.amount_to_precision(formatted, float(quantity)))
        stop = float(self.exchange.price_to_precision(formatted, float(stop_price)))
        take = float(self.exchange.price_to_precision(formatted, float(take_profit_price)))
        ticker = self._call(self.exchange.fetch_ticker, formatted)
        last = float(ticker.get("last") or ticker.get("close") or 0)
        if qty <= 0 or stop <= 0 or take <= 0 or last <= 0:
            raise ValueError("OCO quantity and prices must be positive and ticker price available.")
        if not stop < last < take:
            raise ValueError(
                f"Invalid SELL OCO prices: require stop-loss < last price < take-profit "
                f"(got {stop} < {last} < {take})."
            )

        params: Dict[str, Any] = {
            "symbol": market_id,
            "side": "SELL",
            "quantity": self.exchange.amount_to_precision(formatted, qty),
            "aboveType": "LIMIT_MAKER",
            "abovePrice": self.exchange.price_to_precision(formatted, take),
            "belowType": "STOP_LOSS",
            "belowStopPrice": self.exchange.price_to_precision(formatted, stop),
            "newOrderRespType": "RESULT",
        }
        if client_order_id:
            params["listClientOrderId"] = str(client_order_id)[:36]

        # Do not route through _call(): its retry policy is unsafe for order submission.
        raw = self.exchange.request("orderList/oco", "private", "POST", params)
        if not isinstance(raw, dict) or raw.get("orderListId") is None:
            raise RuntimeError("Binance OCO response did not contain orderListId; reconciliation required.")
        return {
            "order_list_id": str(raw["orderListId"]),
            "client_order_id": raw.get("listClientOrderId"),
            "symbol": formatted,
            "status": raw.get("listOrderStatus") or raw.get("listStatusType") or "UNKNOWN",
            "orders": raw.get("orders") or [],
            "raw": raw,
        }

    def cancel_protective_oco(self, symbol: str, order_list_id: str) -> Dict[str, Any]:
        """Cancel a Binance Spot OCO list; never retry an ambiguous cancel."""
        self._require_binance_spot_testnet()
        formatted = self.resolve_symbol(symbol)
        market_id = str(self.exchange.market(formatted).get("id") or "")
        if not market_id or not str(order_list_id).strip():
            raise ValueError("A valid Binance market and order-list ID are required.")
        raw = self.exchange.request(
            "orderList", "private", "DELETE",
            {"symbol": market_id, "orderListId": int(order_list_id)},
        )
        return {"order_list_id": str(order_list_id), "raw": raw}

    def get_protective_oco_status(self, symbol: str, order_list_id: str) -> Dict[str, Any]:
        """Fetch one Binance OCO list by its durable exchange order-list ID."""
        self._require_binance_spot_testnet()
        formatted = self.resolve_symbol(symbol)
        market_id = str(self.exchange.market(formatted).get("id") or "")
        if not market_id or not str(order_list_id).strip():
            raise ValueError("A valid Binance market and order-list ID are required.")
        raw = self.exchange.request(
            "orderList", "private", "GET",
            {"symbol": market_id, "orderListId": int(order_list_id)},
        )
        if not isinstance(raw, dict):
            raise RuntimeError("Binance orderList returned an unexpected response.")

        # The list endpoint identifies child orders but does not reliably include
        # their latest execution states. Query each child by its exact exchange ID.
        children = raw.get("orders") or []
        child_statuses: List[Dict[str, Any]] = []
        seen_ids = set()
        for child in children:
            if not isinstance(child, dict):
                child_statuses.append({"status": "UNKNOWN", "query_error": "invalid child row"})
                continue
            child_id = child.get("orderId") or child.get("order_id")
            if child_id is None:
                child_statuses.append({
                    "client_order_id": child.get("clientOrderId") or child.get("client_order_id"),
                    "status": "UNKNOWN",
                    "query_error": "missing exchange child order ID",
                })
                continue
            normalized_id = str(child_id)
            if normalized_id in seen_ids:
                child_statuses.append({
                    "order_id": normalized_id,
                    "status": "UNKNOWN",
                    "query_error": "duplicate child order ID",
                })
                continue
            seen_ids.add(normalized_id)
            try:
                status = self.get_order_status(formatted, normalized_id)
                normalized_status = str(status.get("status") or "UNKNOWN").upper()
                executed_qty = status.get("executed_qty")
                try:
                    has_partial_fill = float(executed_qty or 0) > 0
                except (TypeError, ValueError):
                    has_partial_fill = False
                status_map = {
                    "CLOSED": "FILLED",
                    "OPEN": "PARTIALLY_FILLED" if has_partial_fill else "NEW",
                    "CANCELED": "CANCELED",
                    "CANCELLED": "CANCELED",
                    "EXPIRED": "EXPIRED",
                    "REJECTED": "REJECTED",
                }
                child_statuses.append({
                    "order_id": normalized_id,
                    "client_order_id": child.get("clientOrderId") or status.get("client_order_id"),
                    "symbol": status.get("symbol") or raw.get("symbol"),
                    "status": status_map.get(normalized_status, normalized_status),
                    "executed_qty": executed_qty,
                    "quantity": status.get("quantity"),
                })
            except Exception as exc:
                child_statuses.append({
                    "order_id": normalized_id,
                    "status": "UNKNOWN",
                    "query_error": type(exc).__name__,
                })

        raw["child_order_statuses"] = child_statuses
        return raw

    def get_open_protective_ocos(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Read Binance's open OCO lists for recovery; failures are not treated as empty."""
        self._require_binance_spot_testnet()
        params: Dict[str, Any] = {}
        if symbol:
            formatted = self.resolve_symbol(symbol)
            params["symbol"] = str(self.exchange.market(formatted).get("id") or "")
        raw = self.exchange.request("openOrderList", "private", "GET", params)
        if not isinstance(raw, list):
            raise RuntimeError("Binance openOrderList returned an unexpected response.")
        return raw

    def _require_binance_spot_production(self) -> None:
        """Require the exact Binance Spot Production REST host for OCO mutations."""
        self._require_binance_spot_production_readonly()

    def place_production_protective_oco(
        self,
        symbol: str,
        quantity: float,
        stop_price: float,
        take_profit_price: float,
        client_order_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Submit one native Binance Spot Production OCO list.

        This low-level adapter is deliberately separate from the Testnet method.
        The trader/configuration layer still blocks Production execution until
        end-to-end Testnet and independent safety gates have passed.
        """
        self._require_binance_spot_production()
        formatted = self.resolve_symbol(symbol)
        market = self.exchange.market(formatted)
        market_id = str(market.get("id") or "")
        if not market_id:
            raise RuntimeError(f"Binance market ID is unavailable for {formatted}.")

        qty = float(self.exchange.amount_to_precision(formatted, float(quantity)))
        stop = float(self.exchange.price_to_precision(formatted, float(stop_price)))
        take = float(self.exchange.price_to_precision(formatted, float(take_profit_price)))
        ticker = self._call(self.exchange.fetch_ticker, formatted)
        last = float(ticker.get("last") or ticker.get("close") or 0)
        if qty <= 0 or stop <= 0 or take <= 0 or last <= 0:
            raise ValueError("OCO quantity and prices must be positive and ticker price available.")
        if not stop < last < take:
            raise ValueError(
                f"Invalid SELL OCO prices: require stop-loss < last price < take-profit "
                f"(got {stop} < {last} < {take})."
            )

        params: Dict[str, Any] = {
            "symbol": market_id,
            "side": "SELL",
            "quantity": self.exchange.amount_to_precision(formatted, qty),
            "aboveType": "LIMIT_MAKER",
            "abovePrice": self.exchange.price_to_precision(formatted, take),
            "belowType": "STOP_LOSS",
            "belowStopPrice": self.exchange.price_to_precision(formatted, stop),
            "newOrderRespType": "RESULT",
        }
        if client_order_id:
            params["listClientOrderId"] = str(client_order_id)[:36]

        # A lost response is ambiguous. Never retry a Production order-list create.
        raw = self.exchange.request("orderList/oco", "private", "POST", params)
        if not isinstance(raw, dict) or raw.get("orderListId") is None:
            raise RuntimeError(
                "Binance Production OCO response did not contain orderListId; reconciliation required."
            )
        return {
            "order_list_id": str(raw["orderListId"]),
            "client_order_id": raw.get("listClientOrderId"),
            "symbol": formatted,
            "status": raw.get("listOrderStatus") or raw.get("listStatusType") or "UNKNOWN",
            "orders": raw.get("orders") or [],
            "raw": raw,
        }

    def cancel_production_protective_oco(
        self, symbol: str, order_list_id: str
    ) -> Dict[str, Any]:
        """Cancel one Production OCO list once; callers must verify terminal child states."""
        self._require_binance_spot_production()
        formatted = self.resolve_symbol(symbol)
        market_id = str(self.exchange.market(formatted).get("id") or "")
        if not market_id or not str(order_list_id).strip():
            raise ValueError("A valid Binance market and order-list ID are required.")
        try:
            numeric_list_id = int(order_list_id)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Binance order-list ID must be an integer.") from exc
        if numeric_list_id < 0:
            raise ValueError("Binance order-list ID must be non-negative.")
        # Do not retry an ambiguous cancellation request.
        raw = self.exchange.request(
            "orderList", "private", "DELETE",
            {"symbol": market_id, "orderListId": numeric_list_id},
        )
        if not isinstance(raw, dict):
            raise RuntimeError(
                "Binance Production OCO cancellation response is ambiguous; reconciliation required."
            )
        return {"order_list_id": str(numeric_list_id), "raw": raw}

    def get_production_protective_oco_status_readonly(
        self, symbol: str, order_list_id: str
    ) -> Dict[str, Any]:
        """Read a Production OCO list and both child orders; never mutates exchange state."""
        self._require_binance_spot_production_readonly()
        formatted = self.resolve_symbol(symbol)
        market_id = str(self.exchange.market(formatted).get("id") or "")
        if not market_id or not str(order_list_id).strip():
            raise ValueError("A valid Binance market and order-list ID are required.")
        raw = self.exchange.request(
            "orderList", "private", "GET",
            {"symbol": market_id, "orderListId": int(order_list_id)},
        )
        if not isinstance(raw, dict):
            raise RuntimeError("Binance Production orderList returned an unexpected response.")

        children = raw.get("orders") or []
        child_statuses: List[Dict[str, Any]] = []
        seen_ids = set()
        for child in children:
            if not isinstance(child, dict):
                child_statuses.append({"status": "UNKNOWN", "query_error": "invalid child row"})
                continue
            child_id = child.get("orderId") or child.get("order_id")
            if child_id is None:
                child_statuses.append({
                    "client_order_id": child.get("clientOrderId") or child.get("client_order_id"),
                    "status": "UNKNOWN",
                    "query_error": "missing exchange child order ID",
                })
                continue
            normalized_id = str(child_id)
            if normalized_id in seen_ids:
                child_statuses.append({
                    "order_id": normalized_id,
                    "status": "UNKNOWN",
                    "query_error": "duplicate child order ID",
                })
                continue
            seen_ids.add(normalized_id)
            try:
                status = self.get_order_status(formatted, normalized_id)
                normalized_status = str(status.get("status") or "UNKNOWN").upper()
                executed_qty = status.get("executed_qty")
                try:
                    has_partial_fill = float(executed_qty or 0) > 0
                except (TypeError, ValueError):
                    has_partial_fill = False
                status_map = {
                    "CLOSED": "FILLED",
                    "OPEN": "PARTIALLY_FILLED" if has_partial_fill else "NEW",
                    "CANCELED": "CANCELED",
                    "CANCELLED": "CANCELED",
                    "EXPIRED": "EXPIRED",
                    "REJECTED": "REJECTED",
                }
                child_statuses.append({
                    "order_id": normalized_id,
                    "client_order_id": child.get("clientOrderId") or status.get("client_order_id"),
                    "symbol": status.get("symbol") or raw.get("symbol"),
                    "status": status_map.get(normalized_status, normalized_status),
                    "executed_qty": executed_qty,
                    "quantity": status.get("quantity"),
                })
            except Exception as exc:
                child_statuses.append({
                    "order_id": normalized_id,
                    "status": "UNKNOWN",
                    "query_error": type(exc).__name__,
                })
        raw["child_order_statuses"] = child_statuses
        return raw

    def get_open_production_protective_ocos_readonly(
        self, symbol: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Read all open Production OCO lists; never cancels or changes them."""
        self._require_binance_spot_production_readonly()
        params: Dict[str, Any] = {}
        if symbol:
            formatted = self.resolve_symbol(symbol)
            params["symbol"] = str(self.exchange.market(formatted).get("id") or "")
        raw = self.exchange.request("openOrderList", "private", "GET", params)
        if not isinstance(raw, list):
            raise RuntimeError("Binance Production openOrderList returned an unexpected response.")
        return raw

    def cancel_order(self, symbol: str, order_id: str) -> Dict[str, Any]:
        """Request one cancellation; ambiguous outcomes must be reconciled, never retried."""
        if self.exchange_id == "binance" and not bool(
            getattr(self, "_sandbox_enabled", False)
        ):
            raise RuntimeError(
                "Direct Binance Production order cancellation is disabled; "
                "use the guarded Testnet workflow."
            )
        formatted = self.resolve_symbol(symbol)
        params = self._ensure_recv_window({})
        try:
            # Cancellation is a state-changing operation. A timeout or HTTP
            # 429/5xx can occur after acceptance; never retry or change the
            # request signature after an ambiguous response.
            raw = self.exchange.cancel_order(order_id, formatted, params)
        except Exception as exc:
            raise RuntimeError(
                f"Cancellation outcome for order {order_id} is unknown; "
                "reconcile exchange order status before taking further action."
            ) from exc
        if not isinstance(raw, dict):
            raise RuntimeError(
                f"Cancellation response for order {order_id} is ambiguous; "
                "reconcile exchange order status before taking further action."
            )
        status = str(raw.get("status") or "unknown").strip().lower()
        return {"order_id": order_id, "status": status, "raw": raw}

    def get_open_orders(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        params = self._ensure_recv_window({})
        target = None
        if symbol:
            try:
                target = self.resolve_symbol(symbol)
            except Exception:
                target = symbol

        try:
            orders = self._call(self.exchange.fetch_open_orders, target, params)
        except Exception:
            try:
                orders = self._call(self.exchange.fetch_open_orders, target)
            except Exception:
                orders = self._call(self.exchange.fetch_open_orders)

        parsed_orders = [self._parse_order(o) for o in (orders or [])]
        return self._enrich_orders_fees_from_trades(parsed_orders)

    def get_order_status(self, symbol: str, order_id: str) -> Dict[str, Any]:
        formatted = self.resolve_symbol(symbol)
        params = self._ensure_recv_window({})
        try:
            raw = self._call(self.exchange.fetch_order, order_id, formatted, params)
        except Exception:
            raw = self._call(self.exchange.fetch_order, order_id, formatted)
        return self._enrich_order_fee_from_trades(self._parse_order(raw))

    def get_order_history(
        self, symbol: Optional[str] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        params = self._ensure_recv_window({"limit": int(limit)})
        target = None
        if symbol:
            try:
                target = self.resolve_symbol(symbol)
            except Exception:
                target = symbol

        try:
            orders = self._call(self.exchange.fetch_closed_orders, target, params)
        except Exception:
            try:
                orders = self._call(self.exchange.fetch_closed_orders, target, limit)
            except Exception as exc:
                # An unavailable history endpoint is not equivalent to an empty
                # history. Recovery must fail closed rather than hide uncertainty.
                raise RuntimeError(
                    f"Closed-order history is unavailable for {self.exchange_id} ({type(exc).__name__}); details redacted."
                ) from exc

        parsed_orders = [self._parse_order(o) for o in (orders or [])]
        return self._enrich_orders_fees_from_trades(parsed_orders)

    def get_positions(self) -> List[Dict[str, Any]]:
        if not self.futures:
            raise NotImplementedError("Positions only available for futures markets")

        params = self._ensure_recv_window({})
        try:
            positions = self._call(self.exchange.fetch_positions, params)
        except Exception:
            positions = self._call(self.exchange.fetch_positions)

        active: List[Dict[str, Any]] = []
        for pos in positions or []:
            contracts = (
                pos.get("contracts")
                or pos.get("size")
                or pos.get("amount")
                or 0
            )
            try:
                contracts = float(contracts)
            except Exception:
                contracts = 0.0
            if not contracts:
                continue

            active.append({
                "symbol": pos.get("symbol"),
                "position_amt": contracts,
                "entry_price": pos.get("entryPrice")
                or pos.get("entry_price")
                or pos.get("averageEntryPrice"),
                "mark_price": pos.get("markPrice")
                or pos.get("mark_price")
                or pos.get("lastPrice"),
                "pnl": pos.get("unrealizedPnl")
                or pos.get("unrealised_pnl")
                or pos.get("unrealized_profit"),
                "percentage": pos.get("percentage") or pos.get("percentageProfit"),
                "raw": pos,
            })
        return active

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------
    def _enrich_order_fee_from_trades(self, order: Dict[str, Any]) -> Dict[str, Any]:
        """Recover commissions from exchange trade fills when order payload omits them."""
        if order.get("fee") is not None or order.get("fees") is not None:
            return order
        fetch_trades = getattr(self.exchange, "fetch_my_trades", None)
        symbol = order.get("symbol")
        order_id = str(order.get("order_id") or "")
        if not callable(fetch_trades) or not symbol or not order_id:
            return order
        try:
            trades = self._call(fetch_trades, symbol, None, 1000)
        except Exception:
            return order
        totals: Dict[str, float] = {}
        for trade in trades or []:
            if str(trade.get("order") or "") != order_id:
                continue
            raw_fees = trade.get("fees")
            if raw_fees is None:
                raw_fee = trade.get("fee")
                raw_fees = [raw_fee] if isinstance(raw_fee, dict) else []
            for fee in raw_fees or []:
                if not isinstance(fee, dict) or fee.get("cost") is None:
                    continue
                currency = str(fee.get("currency") or "").upper()
                try:
                    cost = float(fee["cost"])
                except (TypeError, ValueError):
                    continue
                if currency and cost >= 0:
                    totals[currency] = totals.get(currency, 0.0) + cost
        if totals:
            normalized = [
                {"cost": cost, "currency": currency}
                for currency, cost in totals.items()
            ]
            order["fee"] = normalized[0] if len(normalized) == 1 else normalized
        return order

    def _enrich_orders_fees_from_trades(self, orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Enrich a batch of orders with actual fees using one trade-history read per symbol."""
        missing_by_symbol: Dict[str, List[Dict[str, Any]]] = {}
        for order in orders:
            if order.get("fee") is None and order.get("fees") is None:
                symbol = order.get("symbol")
                if symbol and order.get("order_id"):
                    missing_by_symbol.setdefault(symbol, []).append(order)
        fetch_trades = getattr(self.exchange, "fetch_my_trades", None)
        if not callable(fetch_trades):
            return orders
        for symbol, pending in missing_by_symbol.items():
            try:
                trades = self._call(fetch_trades, symbol, None, 1000)
            except Exception:
                continue
            order_ids = {str(item.get("order_id")) for item in pending}
            totals: Dict[str, Dict[str, float]] = {}
            for trade in trades or []:
                order_id = str(trade.get("order") or "")
                if order_id not in order_ids:
                    continue
                raw_fees = trade.get("fees")
                if raw_fees is None:
                    raw_fee = trade.get("fee")
                    raw_fees = [raw_fee] if isinstance(raw_fee, dict) else []
                for fee in raw_fees or []:
                    if not isinstance(fee, dict) or fee.get("cost") is None:
                        continue
                    currency = str(fee.get("currency") or "").upper()
                    try:
                        cost = float(fee["cost"])
                    except (TypeError, ValueError):
                        continue
                    if currency and cost >= 0:
                        totals.setdefault(order_id, {})[currency] = (
                            totals.setdefault(order_id, {}).get(currency, 0.0) + cost
                        )
            for order in pending:
                fees = totals.get(str(order.get("order_id")), {})
                if fees:
                    normalized = [
                        {"cost": cost, "currency": currency}
                        for currency, cost in fees.items()
                    ]
                    order["fee"] = normalized[0] if len(normalized) == 1 else normalized
        return orders

    def _parse_order(self, raw_order: Dict[str, Any]) -> Dict[str, Any]:
        if not raw_order:
            return {}

        filled = raw_order.get("filled", 0) or raw_order.get("executedQty", 0) or 0
        average = raw_order.get("average") or raw_order.get("avgPrice")
        executed_price = None
        try:
            candidate_average = float(average) if average is not None else 0.0
            if candidate_average > 0:
                executed_price = candidate_average
        except (TypeError, ValueError):
            pass

        # An order's limit/request price (or the ticker's last price) is not
        # evidence of its actual fill price. If CCXT omits average, derive a
        # weighted average only from exchange-reported quote cost or fills.
        if executed_price is None:
            info = raw_order.get("info") or {}
            quote_cost = raw_order.get("cost")
            if quote_cost is None:
                quote_cost = (
                    info.get("cummulativeQuoteQty")
                    or info.get("cumulativeQuoteQty")
                )
            try:
                filled_value = float(filled or 0.0)
                quote_cost_value = float(quote_cost) if quote_cost is not None else 0.0
            except (TypeError, ValueError):
                filled_value = quote_cost_value = 0.0
            if filled_value > 0 and quote_cost_value > 0:
                executed_price = quote_cost_value / filled_value
            elif filled_value > 0:
                raw_fills = info.get("fills") or []
                fill_cost = 0.0
                fill_qty = 0.0
                for fill in raw_fills:
                    try:
                        price = float(fill.get("price") or 0.0)
                        quantity = float(fill.get("qty") or fill.get("quantity") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if price > 0 and quantity > 0:
                        fill_cost += price * quantity
                        fill_qty += quantity
                if fill_qty > 0:
                    executed_price = fill_cost / fill_qty

        # CCXT may expose commissions as fee/fees, while Binance's raw
        # create/fetch order payload can expose them in info.fills.
        fee = raw_order.get("fee")
        fees = raw_order.get("fees")
        if fee is None and fees:
            fee = fees
        if fee is None:
            info = raw_order.get("info") or {}
            fills = info.get("fills") or []
            aggregated: Dict[str, float] = {}
            for fill in fills:
                currency = str(fill.get("commissionAsset") or "").upper()
                try:
                    cost = float(fill.get("commission") or 0.0)
                except (TypeError, ValueError):
                    continue
                if currency and cost >= 0:
                    aggregated[currency] = aggregated.get(currency, 0.0) + cost
            if aggregated:
                parsed_fees = [
                    {"cost": cost, "currency": currency}
                    for currency, cost in aggregated.items()
                ]
                fee = parsed_fees[0] if len(parsed_fees) == 1 else parsed_fees

        return {
            "order_id": raw_order.get("id")
            or raw_order.get("orderId")
            or raw_order.get("clientOrderId"),
            "client_order_id": raw_order.get("clientOrderId")
            or raw_order.get("clientOrderID")
            or (raw_order.get("info") or {}).get("clientOrderId")
            or (raw_order.get("info") or {}).get("clientOrderID"),
            "symbol": raw_order.get("symbol"),
            "side": raw_order.get("side"),
            "type": raw_order.get("type"),
            "price": raw_order.get("price"),
            "quantity": raw_order.get("amount") or raw_order.get("quantity"),
            "executed_qty": filled,
            "executed_quantity": filled,
            "executed_price": executed_price,
            "status": raw_order.get("status"),
            "time": raw_order.get("timestamp"),
            "update_time": raw_order.get("lastTradeTimestamp") or raw_order.get("updateTime"),
            "cost": raw_order.get("cost"),
            "fee": fee,
            "raw": raw_order,
        }

    # ------------------------------------------------------------------
    # Resource cleanup
    # ------------------------------------------------------------------
    def close(self) -> None:
        """Close the underlying exchange session."""
        try:
            if hasattr(self.exchange, "close"):
                self.exchange.close()
        except Exception:
            pass
        self._logger.info("Exchange client closed.")