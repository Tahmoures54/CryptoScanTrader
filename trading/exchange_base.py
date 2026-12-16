# ===== trading/exchange_base.py =====
# Base class for cryptocurrency exchange clients.
# Provides a consistent interface for all exchange integrations.

import time
import hmac
import hashlib
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class ExchangeBase(ABC):
    """
    Abstract base class for exchange clients.

    Subclasses must implement all abstract methods to provide
    exchange-specific functionality (REST/WebSocket, authentication,
    market data, order management, etc.).
    """

    def __init__(self, api_key: str = "", api_secret: str = "", testnet: bool = True):
        """
        Initialize the exchange client.

        Args:
            api_key: API key for authenticated requests.
            api_secret: API secret for signing requests.
            testnet: If True, use the exchange's testnet/sandbox environment.
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self._testnet = testnet
        self.session = None  # Optional HTTP session (set by subclasses)
        self._logger = logging.getLogger(self.__class__.__name__)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def testnet(self) -> bool:
        """Return whether the client is configured for testnet."""
        return self._testnet

    @testnet.setter
    def testnet(self, value: bool) -> None:
        """Toggle testnet mode."""
        self._testnet = value

    # ------------------------------------------------------------------
    # Low-level helpers (subclasses must implement these)
    # ------------------------------------------------------------------
    @abstractmethod
    def _sign_request(
        self, method: str, endpoint: str, params: Optional[Dict] = None
    ) -> Dict:
        """
        Generate signed headers/params for authenticated requests.

        Args:
            method: HTTP method (GET, POST, DELETE).
            endpoint: API endpoint path.
            params: Request parameters to be included in the signature.

        Returns:
            A dictionary of headers (and optionally params) to attach
            to the request.
        """
        raise NotImplementedError

    @abstractmethod
    def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict] = None,
        signed: bool = False,
    ) -> Any:
        """
        Perform an HTTP request to the exchange API.

        Args:
            method: HTTP method.
            endpoint: API endpoint (relative path).
            params: Query/body parameters.
            signed: Whether the request requires authentication.

        Returns:
            Parsed response data (usually dict or list).
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Symbol utilities
    # ------------------------------------------------------------------
    @abstractmethod
    def resolve_symbol(self, symbol: str) -> str:
        """
        Convert a user-facing symbol to an exchange-supported market symbol.

        Args:
            symbol: User symbol (e.g., 'BTCUSDT').

        Returns:
            Exchange-specific symbol (e.g., 'BTC/USDT' or 'BTCUSDT').
        """
        raise NotImplementedError

    @abstractmethod
    def is_symbol_supported(self, symbol: str) -> bool:
        """
        Check if a symbol is tradable on this exchange.

        Args:
            symbol: Symbol to check (e.g., 'BTCUSDT').

        Returns:
            True if the symbol is supported, False otherwise.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------
    @abstractmethod
    def get_ticker(self, symbol: str) -> Dict:
        """
        Retrieve current ticker data for a symbol.

        Returns a dictionary with at least keys:
            'symbol', 'last', 'bid', 'ask', 'volume', 'timestamp'.
        """
        raise NotImplementedError

    @abstractmethod
    def get_klines(
        self, symbol: str, interval: str, limit: int = 500
    ) -> List[Dict]:
        """
        Fetch historical kline/candlestick data.

        Args:
            symbol: Trading pair.
            interval: Kline interval (e.g., '1m', '1h', '1d').
            limit: Number of candles to retrieve.

        Returns:
            List of kline dictionaries (each with 'open', 'high', 'low',
            'close', 'volume', 'timestamp').
        """
        raise NotImplementedError

    @abstractmethod
    def get_order_book(self, symbol: str, limit: int = 100) -> Dict:
        """
        Get current order book depth.

        Returns a dictionary with keys 'bids' and 'asks', each a list
        of [price, quantity] pairs.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Balances
    # ------------------------------------------------------------------
    @abstractmethod
    def get_balances(self) -> Dict[str, float]:
        """
        Retrieve all account balances.

        Returns:
            Dictionary mapping asset symbols (uppercase) to available balance.
        """
        raise NotImplementedError

    def get_balance(self, asset: str) -> float:
        """
        Get the balance of a specific asset.

        Args:
            asset: Asset symbol (e.g., 'BTC').

        Returns:
            Available balance as float (0.0 if not found).
        """
        balances = self.get_balances()
        return float(balances.get((asset or "").upper(), 0.0))

    # ------------------------------------------------------------------
    # Trading
    # ------------------------------------------------------------------
    @abstractmethod
    def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        price: float = None,
        stop_price: float = None,
        time_in_force: str = "GTC",
        **kwargs,
    ) -> Dict:
        """
        Place a new order.

        Args:
            symbol: Trading pair.
            side: 'buy' or 'sell'.
            order_type: 'market', 'limit', 'stop_loss', 'take_profit', etc.
            quantity: Order quantity.
            price: Limit price (required for limit orders).
            stop_price: Stop price (for stop orders).
            time_in_force: Time in force (GTC, IOC, FOK).
            **kwargs: Additional exchange-specific parameters.

        Returns:
            Dictionary containing order details (at least 'order_id').
        """
        raise NotImplementedError

    @abstractmethod
    def cancel_order(self, symbol: str, order_id: str) -> Dict:
        """
        Cancel an existing order.

        Returns a dictionary with the cancellation result.
        """
        raise NotImplementedError

    @abstractmethod
    def get_open_orders(self, symbol: Optional[str] = None) -> List[Dict]:
        """
        Retrieve all currently open orders.

        Args:
            symbol: If provided, filter orders by symbol.

        Returns:
            List of order dictionaries.
        """
        raise NotImplementedError

    @abstractmethod
    def get_order_status(self, symbol: str, order_id: str) -> Dict:
        """
        Get the status of a specific order.

        Returns a dictionary with order details and current status.
        """
        raise NotImplementedError

    @abstractmethod
    def get_order_history(
        self, symbol: Optional[str] = None, limit: int = 100
    ) -> List[Dict]:
        """
        Retrieve historical orders (closed/canceled).

        Args:
            symbol: Optional filter.
            limit: Maximum number of orders.

        Returns:
            List of order dictionaries.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Positions (for futures/margin)
    # ------------------------------------------------------------------
    @abstractmethod
    def get_positions(self) -> List[Dict]:
        """
        Get current open positions (for derivatives exchanges).

        Returns a list of position dictionaries.
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Shared utilities
    # ------------------------------------------------------------------
    def _timestamp(self) -> int:
        """Current Unix timestamp in milliseconds."""
        return int(time.time() * 1000)

    def _generate_signature(self, query_string: str) -> str:
        """
        Generate an HMAC-SHA256 signature for a query string.

        Args:
            query_string: The string to sign.

        Returns:
            Hexadecimal signature string.
        """
        return hmac.new(
            (self.api_secret or "").encode("utf-8"),
            (query_string or "").encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _format_symbol(self, symbol: str) -> str:
        """Convert symbol to uppercase."""
        return (symbol or "").upper()

    def _parse_order(self, raw_order: Dict) -> Dict:
        """
        Parse a raw order dictionary into a standardized format.

        Subclasses may override this to transform exchange-specific fields
        into a common structure. The default implementation returns the
        original dictionary unchanged.

        Args:
            raw_order: Raw order data from the exchange.

        Returns:
            Parsed order dictionary.
        """
        return raw_order

    def close(self) -> None:
        """
        Close any open connections (e.g., HTTP sessions, WebSocket).
        Subclasses should override this if they hold persistent resources.
        """
        if self.session is not None:
            try:
                self.session.close()
            except Exception as e:
                self._logger.debug(f"Error closing session: {e}")
        self._logger.info("Exchange client closed.")

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"api_key={'***' if self.api_key else ''}, "
            f"testnet={self.testnet})"
        )