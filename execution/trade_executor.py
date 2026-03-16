"""
execution/trade_executor.py
Handles trade execution, order management, and position tracking.
Acts as the bridge between user confirmation and Zerodha order APIs.
"""

import threading
from typing import Dict, List, Optional
from datetime import datetime
import pytz

from kiteconnect import KiteConnect

from core.config import Config
from core.logger import get_logger
from data.zerodha_client import ZerodhaClient
from ai.confidence_engine import TradeSignal

logger = get_logger("execution.trade_executor")
IST = pytz.timezone("Asia/Kolkata")


class ActiveTrade:
    """Represents an active/open trade position."""

    def __init__(self, signal: TradeSignal, order_id: str):
        self.signal = signal
        self.order_id = order_id
        self.symbol = signal.symbol
        self.direction = signal.direction
        self.entry_price = signal.entry
        self.stop_loss = signal.stop_loss
        self.target = signal.target
        self.quantity = signal.quantity
        self.open_time = datetime.now(IST)
        self.status = "OPEN"
        self.exit_price: Optional[float] = None
        self.exit_time: Optional[datetime] = None
        self.pnl: float = 0.0

    def close(self, exit_price: float):
        """Mark trade as closed."""
        self.exit_price = exit_price
        self.exit_time = datetime.now(IST)
        if self.direction == "BUY":
            self.pnl = (exit_price - self.entry_price) * self.quantity
        else:
            self.pnl = (self.entry_price - exit_price) * self.quantity
        self.status = "CLOSED"

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "order_id": self.order_id,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "stop_loss": self.stop_loss,
            "target": self.target,
            "quantity": self.quantity,
            "pnl": round(self.pnl, 2),
            "status": self.status,
            "open_time": self.open_time.isoformat(),
            "exit_time": self.exit_time.isoformat() if self.exit_time else None,
            "strategy": self.signal.strategy,
            "confidence": self.signal.confidence,
        }


class TradeExecutor:
    """
    Executes confirmed trades and manages open positions.

    Features:
    - Thread-safe order placement
    - Active trade tracking
    - Automatic SL/target management (via separate monitor thread)
    - Maximum concurrent trade limiting
    - Paper trading mode
    """

    def __init__(self, on_trade_closed=None):
        self.client = ZerodhaClient()
        self._active_trades: Dict[str, ActiveTrade] = {}
        self._trade_lock = threading.Lock()
        self._pending_signals: Dict[str, TradeSignal] = {}
        self._on_trade_closed = on_trade_closed

        # Start position monitor thread
        self._monitor_running = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_positions,
            daemon=True,
            name="PositionMonitorThread"
        )
        self._monitor_thread.start()

    # ──────────────────────────────────────────────────────────────────────────
    # Public Interface
    # ──────────────────────────────────────────────────────────────────────────

    def register_signal(self, signal: TradeSignal):
        """Register a pending signal waiting for user confirmation."""
        self._pending_signals[signal.symbol] = signal
        logger.info(f"Signal registered for {signal.symbol} (awaiting confirmation)")

    def execute(self, symbol: str) -> Optional[str]:
        """
        Execute a confirmed trade for a symbol.

        Args:
            symbol: Trading symbol (must have a pending signal)

        Returns:
            order_id string on success, None on failure
        """
        signal = self._pending_signals.pop(symbol, None)
        if not signal:
            logger.error(f"No pending signal found for {symbol}")
            return None

        # Check concurrent trade limit
        with self._trade_lock:
            if len(self._active_trades) >= Config.MAX_OPEN_TRADES:
                logger.warning(
                    f"Max open trades reached ({Config.MAX_OPEN_TRADES}). "
                    f"Cannot execute {symbol}."
                )
                return None

            if symbol in self._active_trades:
                logger.warning(f"Trade already open for {symbol}. Skipping.")
                return None

        logger.info(
            f"Executing {signal.direction} | {symbol} | "
            f"Entry: ₹{signal.entry:.2f} | Qty: {signal.quantity} | "
            f"Mode: {Config.TRADING_MODE}"
        )

        try:
            order_id = self._place_order(signal)

            if order_id:
                trade = ActiveTrade(signal, order_id)
                with self._trade_lock:
                    self._active_trades[symbol] = trade
                logger.info(f"Trade opened: {symbol} | Order ID: {order_id}")
                return order_id

        except Exception as e:
            logger.error(f"Order placement failed for {symbol}: {e}")
            raise

        return None

    def skip(self, symbol: str):
        """Remove a pending signal without executing."""
        removed = self._pending_signals.pop(symbol, None)
        if removed:
            logger.info(f"Signal skipped for {symbol}.")

    def get_active_trades(self) -> List[ActiveTrade]:
        """Return list of all active trades."""
        with self._trade_lock:
            return list(self._active_trades.values())

    def get_active_count(self) -> int:
        """Return number of currently open trades."""
        with self._trade_lock:
            return len(self._active_trades)

    def close_trade(self, symbol: str, exit_price: float = 0.0) -> Optional[ActiveTrade]:
        """Manually close an open trade position."""
        with self._trade_lock:
            trade = self._active_trades.get(symbol)
            if not trade:
                logger.warning(f"No active trade found for {symbol}")
                return None

        # Place exit order
        try:
            exit_type = "SELL" if trade.direction == "BUY" else "BUY"
            exit_order_id = self.client.place_order(
                tradingsymbol=symbol,
                exchange=Config.EXCHANGE_NSE,
                transaction_type=exit_type,
                quantity=trade.quantity,
                order_type="MARKET",
                product=Config.PRODUCT_MIS,
            )
            logger.info(f"Exit order placed for {symbol}: {exit_order_id}")
        except Exception as e:
            logger.error(f"Failed to place exit order for {symbol}: {e}")

        # Close trade record
        actual_exit = exit_price if exit_price > 0 else trade.entry_price  # Fallback
        trade.close(actual_exit)
        with self._trade_lock:
            del self._active_trades[symbol]

        if self._on_trade_closed:
            self._on_trade_closed(trade)

        return trade

    def stop_monitoring(self):
        """Stop the position monitor thread."""
        self._monitor_running = False

    # ──────────────────────────────────────────────────────────────────────────
    # Order Placement
    # ──────────────────────────────────────────────────────────────────────────

    def _place_order(self, signal: TradeSignal) -> Optional[str]:
        """Place the primary entry order with bracket order if supported."""
        transaction_type = (
            KiteConnect.TRANSACTION_TYPE_BUY
            if signal.direction == "BUY"
            else KiteConnect.TRANSACTION_TYPE_SELL
        )

        order_id = self.client.place_order(
            tradingsymbol=signal.symbol,
            exchange=Config.EXCHANGE_NSE,
            transaction_type=transaction_type,
            quantity=signal.quantity,
            order_type="MARKET",
            product=Config.PRODUCT_MIS,   # Intraday by default
            tag="millionaire_bot",
        )

        return order_id

    # ──────────────────────────────────────────────────────────────────────────
    # Position Monitor
    # ──────────────────────────────────────────────────────────────────────────

    def _monitor_positions(self):
        """
        Monitor active trades for stop loss / target hits.
        Runs every 10 seconds in a background thread.
        """
        import time

        while self._monitor_running:
            time.sleep(10)

            with self._trade_lock:
                symbols_to_close = []
                for symbol, trade in self._active_trades.items():
                    if trade.status != "OPEN":
                        symbols_to_close.append(symbol)
                        continue

                    try:
                        ltp_data = self.client.get_ltp([f"NSE:{symbol}"])
                        if not ltp_data:
                            continue

                        ltp_key = f"NSE:{symbol}"
                        ltp = ltp_data.get(ltp_key, {}).get("last_price", 0)
                        if ltp <= 0:
                            continue

                        triggered = False
                        reason = ""

                        if trade.direction == "BUY":
                            if ltp <= trade.stop_loss:
                                triggered = True
                                reason = f"STOP LOSS hit at ₹{ltp:.2f}"
                            elif ltp >= trade.target:
                                triggered = True
                                reason = f"TARGET hit at ₹{ltp:.2f}"
                        else:
                            if ltp >= trade.stop_loss:
                                triggered = True
                                reason = f"STOP LOSS hit at ₹{ltp:.2f}"
                            elif ltp <= trade.target:
                                triggered = True
                                reason = f"TARGET hit at ₹{ltp:.2f}"

                        if triggered:
                            logger.info(f"Auto-closing {symbol}: {reason}")
                            symbols_to_close.append((symbol, ltp, reason))

                    except Exception as e:
                        logger.debug(f"Monitor error for {symbol}: {e}")

            # Close triggered trades outside the lock
            for item in symbols_to_close:
                if isinstance(item, tuple):
                    symbol, ltp, reason = item
                    self.close_trade(symbol, ltp)
