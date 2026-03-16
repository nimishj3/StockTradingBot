"""
data/zerodha_client.py
Singleton Zerodha KiteConnect client with connection management,
rate limiting, and automatic retry logic.
"""

import time
import threading
from typing import Optional, List, Dict, Any
from datetime import datetime

from kiteconnect import KiteConnect
from kiteconnect.exceptions import (
    TokenException,
    NetworkException,
    GeneralException,
)

from core.config import Config
from core.logger import get_logger

logger = get_logger("data.zerodha_client")


class ZerodhaClient:
    """
    Thread-safe singleton wrapper around KiteConnect.
    Handles:
      - Client initialization and token injection
      - Automatic retry with exponential backoff
      - Rate limiting (Zerodha: ~3 req/sec historical)
      - Connection health checks
    """

    _instance: Optional["ZerodhaClient"] = None
    _lock: threading.Lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._kite: Optional[KiteConnect] = None
        self._api_lock = threading.Lock()
        self._last_call_time: float = 0.0
        self._min_call_interval: float = 0.35   # ~3 req/sec safety margin
        self._connect()

    # ──────────────────────────────────────────────────────────────────────────
    # Connection
    # ──────────────────────────────────────────────────────────────────────────

    def _connect(self):
        """Initialize KiteConnect with stored access token."""
        try:
            self._kite = KiteConnect(api_key=Config.ZERODHA_API_KEY)
            if Config.ZERODHA_ACCESS_TOKEN:
                self._kite.set_access_token(Config.ZERODHA_ACCESS_TOKEN)
                logger.info("Zerodha client initialized with existing access token.")
            else:
                logger.warning("No access token found. Run token_generator.py first.")
        except Exception as e:
            logger.error(f"Failed to initialize Zerodha client: {e}")
            raise

    def set_access_token(self, token: str):
        """Inject a new access token (called after daily token generation)."""
        Config.update_access_token(token)
        self._kite.set_access_token(token)
        logger.info("Access token updated successfully.")

    @property
    def kite(self) -> KiteConnect:
        """Direct access to underlying KiteConnect instance."""
        return self._kite

    def is_connected(self) -> bool:
        """Check connectivity by calling a lightweight API endpoint."""
        try:
            self._kite.profile()
            return True
        except TokenException:
            logger.error("Invalid or expired access token.")
            return False
        except Exception:
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Rate Limiting
    # ──────────────────────────────────────────────────────────────────────────

    def _rate_limit(self):
        """Enforce minimum interval between API calls."""
        with self._api_lock:
            elapsed = time.time() - self._last_call_time
            if elapsed < self._min_call_interval:
                time.sleep(self._min_call_interval - elapsed)
            self._last_call_time = time.time()

    # ──────────────────────────────────────────────────────────────────────────
    # API Wrappers with Retry
    # ──────────────────────────────────────────────────────────────────────────

    def _call_with_retry(self, func, *args, max_retries: int = 3, **kwargs) -> Any:
        """
        Execute an API function with exponential backoff retry.

        Args:
            func:        KiteConnect method to call
            max_retries: Maximum number of retry attempts
            *args/**kwargs: Arguments forwarded to func

        Returns:
            API response data

        Raises:
            Exception on final failure
        """
        self._rate_limit()
        for attempt in range(max_retries):
            try:
                result = func(*args, **kwargs)
                return result
            except TokenException as e:
                logger.error(f"Token error (attempt {attempt + 1}): {e}")
                raise  # Token errors are not retryable
            except NetworkException as e:
                wait = 2 ** attempt
                logger.warning(f"Network error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {wait}s")
                time.sleep(wait)
            except GeneralException as e:
                wait = 2 ** attempt
                logger.warning(f"API error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {wait}s")
                time.sleep(wait)
            except Exception as e:
                logger.error(f"Unexpected error calling {func.__name__}: {e}")
                raise
        raise Exception(f"API call {func.__name__} failed after {max_retries} attempts")

    # ──────────────────────────────────────────────────────────────────────────
    # Public API Methods
    # ──────────────────────────────────────────────────────────────────────────

    def get_instruments(self, exchange: str = "NFO") -> List[Dict]:
        """Fetch all tradable instruments for given exchange."""
        logger.info(f"Fetching instruments for {exchange}...")
        return self._call_with_retry(self._kite.instruments, exchange)

    def get_historical_data(
        self,
        instrument_token: int,
        from_date: datetime,
        to_date: datetime,
        interval: str = "5minute",
        continuous: bool = False,
    ) -> List[Dict]:
        """
        Fetch OHLCV historical candle data.

        Args:
            instrument_token: Zerodha instrument token
            from_date:        Start datetime
            to_date:          End datetime
            interval:         Candle interval (minute, 5minute, 15minute, day, etc.)
            continuous:       For futures continuous data

        Returns:
            List of candle dicts with keys: date, open, high, low, close, volume
        """
        return self._call_with_retry(
            self._kite.historical_data,
            instrument_token,
            from_date,
            to_date,
            interval,
            continuous=continuous,
        )

    def get_ltp(self, instruments: List[str]) -> Dict[str, Dict]:
        """
        Get Last Traded Price for a list of instruments.

        Args:
            instruments: List of "EXCHANGE:SYMBOL" strings e.g. ["NSE:RELIANCE"]

        Returns:
            Dict keyed by instrument string
        """
        return self._call_with_retry(self._kite.ltp, instruments)

    def get_quote(self, instruments: List[str]) -> Dict[str, Dict]:
        """Get full market quote including OHLC, volume, OI."""
        return self._call_with_retry(self._kite.quote, instruments)

    def place_order(
        self,
        tradingsymbol: str,
        exchange: str,
        transaction_type: str,   # kite.TRANSACTION_TYPE_BUY / SELL
        quantity: int,
        order_type: str,          # kite.ORDER_TYPE_MARKET / LIMIT
        product: str,             # kite.PRODUCT_MIS / CNC
        price: float = 0.0,
        trigger_price: float = 0.0,
        stoploss: float = 0.0,
        squareoff: float = 0.0,
        tag: str = "millionaire_bot",
    ) -> str:
        """
        Place an order via Zerodha.

        Returns:
            order_id string on success

        Raises:
            Exception on failure
        """
        if Config.TRADING_MODE == "PAPER":
            fake_id = f"PAPER_{int(time.time())}"
            logger.info(
                f"[PAPER TRADE] {transaction_type} {quantity}x {tradingsymbol} "
                f"@ {'MARKET' if price == 0 else price} | Order ID: {fake_id}"
            )
            return fake_id

        order_id = self._call_with_retry(
            self._kite.place_order,
            variety=self._kite.VARIETY_REGULAR,
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            transaction_type=transaction_type,
            quantity=quantity,
            product=product,
            order_type=order_type,
            price=price if price > 0 else None,
            trigger_price=trigger_price if trigger_price > 0 else None,
            stoploss=stoploss if stoploss > 0 else None,
            squareoff=squareoff if squareoff > 0 else None,
            tag=tag,
        )
        logger.info(f"Order placed: {order_id} | {transaction_type} {quantity}x {tradingsymbol}")
        return str(order_id)

    def get_orders(self) -> List[Dict]:
        """Fetch all orders for today."""
        return self._call_with_retry(self._kite.orders)

    def get_positions(self) -> Dict:
        """Fetch current positions."""
        return self._call_with_retry(self._kite.positions)

    def cancel_order(self, order_id: str) -> bool:
        """Cancel a pending order."""
        try:
            self._call_with_retry(
                self._kite.cancel_order,
                variety=self._kite.VARIETY_REGULAR,
                order_id=order_id,
            )
            logger.info(f"Order {order_id} cancelled.")
            return True
        except Exception as e:
            logger.error(f"Failed to cancel order {order_id}: {e}")
            return False

    def get_profile(self) -> Dict:
        """Fetch user profile."""
        return self._call_with_retry(self._kite.profile)
