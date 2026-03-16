"""
data/websocket_feed.py
Real-time WebSocket market data feed using Zerodha KiteTicker.
Provides live tick data to the strategy engine with auto-reconnect.
"""

import threading
import time
from typing import Callable, Dict, List, Optional, Set
from datetime import datetime

from kiteconnect import KiteTicker

from core.config import Config
from core.logger import get_logger

logger = get_logger("data.websocket_feed")


class TickData:
    """Structured representation of a single market tick."""

    __slots__ = [
        "instrument_token", "last_price", "volume", "oi",
        "buy_quantity", "sell_quantity", "ohlc",
        "change", "timestamp",
    ]

    def __init__(self, raw: Dict):
        self.instrument_token: int = raw.get("instrument_token", 0)
        self.last_price: float = raw.get("last_price", 0.0)
        self.volume: int = raw.get("volume", 0)
        self.oi: int = raw.get("oi", 0)
        self.buy_quantity: int = raw.get("total_buy_quantity", 0)
        self.sell_quantity: int = raw.get("total_sell_quantity", 0)
        self.ohlc: Dict = raw.get("ohlc", {})
        self.change: float = raw.get("change", 0.0)
        self.timestamp: datetime = raw.get("last_trade_time", datetime.now())


class WebSocketFeed:
    """
    Real-time market data feed via Zerodha KiteTicker WebSocket.

    Features:
    - Auto-reconnect with exponential backoff
    - Thread-safe tick storage
    - Subscriber callback system
    - Batch subscription management
    """

    MAX_TOKENS_PER_CONNECTION = 3000

    def __init__(self):
        self._ticker: Optional[KiteTicker] = None
        self._subscribed_tokens: Set[int] = set()
        self._token_symbol_map: Dict[int, str] = {}
        self._tick_store: Dict[int, TickData] = {}
        self._tick_lock = threading.Lock()
        self._callbacks: List[Callable[[List[TickData]], None]] = []
        self._running = False
        self._reconnect_attempts = 0
        self._max_reconnect_attempts = 10
        self._reconnect_delay = 5  # seconds

    # ──────────────────────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────────────────────

    def start(self, token_symbol_map: Dict[int, str]):
        """
        Initialize and start the WebSocket connection.

        Args:
            token_symbol_map: Dict mapping instrument_token -> symbol
        """
        self._token_symbol_map = token_symbol_map
        self._subscribed_tokens = set(token_symbol_map.keys())

        if not Config.ZERODHA_ACCESS_TOKEN:
            logger.error("No access token. Cannot start WebSocket feed.")
            return

        self._running = True
        self._init_ticker()

        # Start ticker in background thread
        ticker_thread = threading.Thread(
            target=self._run_ticker,
            daemon=True,
            name="WebSocketFeedThread"
        )
        ticker_thread.start()
        logger.info(f"WebSocket feed started. Subscribing to {len(self._subscribed_tokens)} tokens.")

    def stop(self):
        """Gracefully stop the WebSocket connection."""
        self._running = False
        if self._ticker:
            try:
                self._ticker.stop()
            except Exception:
                pass
        logger.info("WebSocket feed stopped.")

    def add_callback(self, callback: Callable[[List[TickData]], None]):
        """Register a callback to receive tick updates."""
        self._callbacks.append(callback)

    def subscribe(self, tokens: List[int]):
        """Subscribe to additional instruments."""
        new_tokens = set(tokens) - self._subscribed_tokens
        if new_tokens and self._ticker:
            self._subscribed_tokens.update(new_tokens)
            self._ticker.subscribe(list(new_tokens))
            self._ticker.set_mode(self._ticker.MODE_FULL, list(new_tokens))
            logger.info(f"Subscribed to {len(new_tokens)} new tokens.")

    def unsubscribe(self, tokens: List[int]):
        """Unsubscribe from instruments."""
        if self._ticker:
            self._ticker.unsubscribe(tokens)
            self._subscribed_tokens -= set(tokens)

    # ──────────────────────────────────────────────────────────────────────────
    # Tick Access
    # ──────────────────────────────────────────────────────────────────────────

    def get_tick(self, instrument_token: int) -> Optional[TickData]:
        """Get the latest tick for an instrument."""
        with self._tick_lock:
            return self._tick_store.get(instrument_token)

    def get_ltp(self, instrument_token: int) -> float:
        """Get last traded price for an instrument. Returns 0.0 if unavailable."""
        tick = self.get_tick(instrument_token)
        return tick.last_price if tick else 0.0

    def get_all_ticks(self) -> Dict[int, TickData]:
        """Return a snapshot copy of all latest ticks."""
        with self._tick_lock:
            return dict(self._tick_store)

    def is_running(self) -> bool:
        """Check if WebSocket is currently connected."""
        return self._running

    # ──────────────────────────────────────────────────────────────────────────
    # Internal WebSocket Setup
    # ──────────────────────────────────────────────────────────────────────────

    def _init_ticker(self):
        """Create and configure a new KiteTicker instance."""
        self._ticker = KiteTicker(
            api_key=Config.ZERODHA_API_KEY,
            access_token=Config.ZERODHA_ACCESS_TOKEN,
        )
        self._ticker.on_ticks = self._on_ticks
        self._ticker.on_connect = self._on_connect
        self._ticker.on_close = self._on_close
        self._ticker.on_error = self._on_error
        self._ticker.on_reconnect = self._on_reconnect
        self._ticker.on_noreconnect = self._on_noreconnect
        self._ticker.on_order_update = self._on_order_update

    def _run_ticker(self):
        """Run the ticker with reconnect loop."""
        while self._running:
            try:
                logger.info("Connecting to Zerodha WebSocket...")
                self._ticker.connect(threaded=False, disable_ssl_verification=False)
            except Exception as e:
                if not self._running:
                    break
                self._reconnect_attempts += 1
                delay = min(self._reconnect_delay * self._reconnect_attempts, 60)
                logger.error(f"WebSocket error: {e}. Reconnecting in {delay}s (attempt {self._reconnect_attempts})")
                time.sleep(delay)

                if self._reconnect_attempts >= self._max_reconnect_attempts:
                    logger.critical("Max WebSocket reconnect attempts reached. Stopping feed.")
                    self._running = False
                    break

                self._init_ticker()

    # ──────────────────────────────────────────────────────────────────────────
    # KiteTicker Callbacks
    # ──────────────────────────────────────────────────────────────────────────

    def _on_connect(self, ws, response):
        """Called on successful WebSocket connection."""
        self._reconnect_attempts = 0
        logger.info("WebSocket connected successfully.")
        tokens = list(self._subscribed_tokens)
        if tokens:
            ws.subscribe(tokens)
            ws.set_mode(ws.MODE_FULL, tokens)
            logger.info(f"Subscribed {len(tokens)} instruments in MODE_FULL.")

    def _on_ticks(self, ws, ticks: List[Dict]):
        """Process incoming tick data."""
        tick_objects = [TickData(t) for t in ticks]

        with self._tick_lock:
            for tick in tick_objects:
                self._tick_store[tick.instrument_token] = tick

        # Dispatch to all registered callbacks
        for callback in self._callbacks:
            try:
                callback(tick_objects)
            except Exception as e:
                logger.error(f"Tick callback error: {e}")

    def _on_close(self, ws, code, reason):
        """Called when WebSocket closes."""
        logger.warning(f"WebSocket closed: {code} - {reason}")

    def _on_error(self, ws, code, reason):
        """Called on WebSocket error."""
        logger.error(f"WebSocket error: {code} - {reason}")

    def _on_reconnect(self, ws, attempts_count):
        """Called on reconnect attempt."""
        logger.info(f"WebSocket reconnecting... attempt {attempts_count}")

    def _on_noreconnect(self, ws):
        """Called when WebSocket gives up reconnecting."""
        logger.critical("WebSocket reconnect failed. Manual intervention required.")
        self._running = False

    def _on_order_update(self, ws, data):
        """Called on order status updates via WebSocket."""
        logger.info(f"Order update received: {data.get('order_id')} - {data.get('status')}")
