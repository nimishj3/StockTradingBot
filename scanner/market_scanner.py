"""
scanner/market_scanner.py
Core market scanner that coordinates all strategies and generates signals.
Runs continuously during market hours and dispatches signals to the engine.
"""

import time
import threading
import pandas as pd
from typing import Callable, Dict, List, Optional
from datetime import datetime

import pytz

from core.config import Config
from core.logger import get_logger
from data.historical_loader import HistoricalLoader
from data.websocket_feed import WebSocketFeed
from scanner.universe_builder import UniverseBuilder
from strategies.ema_strategy import EMAStrategy
from strategies.momentum_strategy import MomentumStrategy
from strategies.swing_strategy import SwingStrategy
from ai.confidence_engine import ConfidenceEngine, TradeSignal

logger = get_logger("scanner.market_scanner")
IST = pytz.timezone("Asia/Kolkata")


class MarketScanner:
    """
    Orchestrates all scanning activities:
    1. Loads universe and historical data
    2. Runs all enabled strategies on each symbol
    3. Passes results to the confidence engine
    4. Emits high-confidence signals via callback
    5. Tracks all live signals and notifies when target/SL is hit
       even if the user never executed the trade
    """

    # Cooldown: don't re-send the SAME signal for same symbol within 60 min
    SIGNAL_COOLDOWN_MINUTES = 120

    def __init__(
        self,
        websocket_feed: WebSocketFeed,
        signal_callback: Callable[[TradeSignal], None],
        outcome_callback: Callable[[str], None] = None,
    ):
        self.ws_feed = websocket_feed
        self.signal_callback = signal_callback
        self.outcome_callback = outcome_callback  # called with formatted outcome message

        self.universe_builder = UniverseBuilder()
        self.historical_loader = HistoricalLoader()
        self.confidence_engine = ConfidenceEngine()

        # Strategies
        self.strategies = []
        if Config.ENABLE_INTRADAY:
            self.strategies.append(EMAStrategy())
        if Config.ENABLE_MOMENTUM:
            self.strategies.append(MomentumStrategy())
        if Config.ENABLE_SWING:
            self.strategies.append(SwingStrategy())

        self._universe: Dict[str, int] = {}
        self._running = False
        self._scan_thread: Optional[threading.Thread] = None

        # Track last successful scan time — detect if scanner went quiet
        self._last_scan_time: Optional[datetime] = None

        # Signal cooldown: symbol -> last emitted datetime
        self._emitted_signals: Dict[str, datetime] = {}
        self._signal_lock = threading.Lock()

        # Live signal tracking for outcome notifications
        # symbol -> TradeSignal (all signals sent, executed or not)
        self._live_signals: Dict[str, TradeSignal] = {}
        self._live_signal_lock = threading.Lock()
        # symbol -> outcome already notified ("TARGET" or "SL")
        self._notified_outcomes: Dict[str, str] = {}

    # ──────────────────────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────────────────────

    def initialize(self):
        logger.info("=" * 60)
        logger.info("Initializing Market Scanner...")
        logger.info("=" * 60)

        self._universe = self.universe_builder.build()
        logger.info(f"Universe: {len(self._universe)} symbols loaded.")

        instruments = self.universe_builder.get_instrument_pairs()
        logger.info(f"Loading {len(instruments)} historical datasets...")
        self.historical_loader.load_batch(instruments)
        logger.info("Historical data loading complete.")

        token_symbol_map = self.universe_builder.get_token_to_symbol_map()
        self.ws_feed.start(token_symbol_map)
        logger.info("WebSocket feed started.")

    def start_scanning(self):
        if self._running:
            logger.warning("Scanner already running.")
            return
        self._running = True
        self._scan_thread = threading.Thread(
            target=self._scan_loop,
            daemon=True,
            name="MarketScannerThread"
        )
        self._scan_thread.start()
        logger.info(f"Market scanner started. Interval: {Config.SCAN_INTERVAL_SECONDS}s")

    def stop(self):
        self._running = False
        self.ws_feed.stop()
        logger.info("Market scanner stopped.")

    # ──────────────────────────────────────────────────────────────────────────
    # Scan Loop
    # ──────────────────────────────────────────────────────────────────────────

    def _scan_loop(self):
        """Main scanning loop. Runs every SCAN_INTERVAL_SECONDS."""
        while self._running:
            start = time.time()

            if self._is_market_open():
                # If last scan was >15 min ago (WebSocket gap), refresh candle data
                now = datetime.now(IST)
                if self._last_scan_time is not None:
                    gap_minutes = (now - self._last_scan_time).total_seconds() / 60
                    if gap_minutes > 15:
                        logger.warning(
                            f"Scan gap of {gap_minutes:.0f}min detected. "
                            f"Refreshing historical data..."
                        )
                        self._refresh_historical_data()

                self._check_live_signal_outcomes()
                self._run_full_scan()
                self._last_scan_time = datetime.now(IST)
            else:
                logger.debug("Market closed. Scanner idle.")
                time.sleep(60)
                continue

            elapsed = time.time() - start
            sleep_time = max(0, Config.SCAN_INTERVAL_SECONDS - elapsed)
            logger.debug(f"Scan cycle completed in {elapsed:.1f}s. Next in {sleep_time:.0f}s.")
            time.sleep(sleep_time)

    def _refresh_historical_data(self):
        """Refresh all historical candle data. Called after reconnect gaps."""
        try:
            instruments = self.universe_builder.get_instrument_pairs()
            self.historical_loader.load_batch(instruments)
            logger.info(f"Historical data refreshed for {len(instruments)} symbols.")
        except Exception as e:
            logger.error(f"Historical refresh failed: {e}")

    def _run_full_scan(self):
        """Execute one full scan cycle across the universe."""
        now = datetime.now(IST)
        logger.info(f"Running scan at {now.strftime('%H:%M:%S')} | {len(self._universe)} symbols")

        # Append today's latest OHLC candle to every symbol's cached data.
        # Uses ONE bulk quote API call for all 206 symbols — not 206 separate calls.
        self._append_latest_candles()

        signals_generated = 0
        for symbol, token in list(self._universe.items()):
            if not self._running:
                break
            try:
                signal = self._scan_symbol(symbol, token)
                if signal:
                    signals_generated += 1
                    self._dispatch_signal(signal)
            except Exception as e:
                logger.error(f"Error scanning {symbol}: {e}")

        if signals_generated:
            logger.info(f"Scan complete. {signals_generated} signal(s) generated.")
        else:
            logger.debug("Scan complete. No signals.")

    def _append_latest_candles(self):
        """
        Fetch today's OHLC for all symbols in ONE bulk quote API call,
        then append as the latest candle to each symbol's cached dataframe.
        This keeps candle data current without hammering the historical API.
        Zerodha quote() handles 200+ instruments in a single request.
        """
        try:
            # Build instrument strings like "NSE:RELIANCE"
            instruments = [f"NSE:{sym}" for sym in self._universe.keys()]

            # Zerodha quote() accepts max 500 per call — we have 206, fine
            quotes = self.historical_loader.client.get_quote(instruments)

            now = datetime.now(IST)
            updated = 0

            for symbol in self._universe:
                key = f"NSE:{symbol}"
                q = quotes.get(key)
                if not q:
                    continue

                df = self.historical_loader.get_cached(symbol)
                if df is None or df.empty:
                    continue

                ohlc = q.get("ohlc", {})
                volume = q.get("volume", 0)
                last_price = q.get("last_price", 0)

                if not ohlc or last_price <= 0:
                    continue

                # Build a candle row for right now
                # Use last_price as close (most up-to-date)
                new_row = pd.DataFrame([{
                    "open":   ohlc.get("open", last_price),
                    "high":   ohlc.get("high", last_price),
                    "low":    ohlc.get("low", last_price),
                    "close":  last_price,
                    "volume": int(volume),
                }], index=[now])

                # Round timestamp down to 5-min candle boundary
                # Round down to nearest 5-min candle boundary
                candle_time = pd.Timestamp(now).floor("5min")
                new_row.index = [candle_time]

                # Replace or append the latest candle
                cache_key = f"{symbol}_{self.historical_loader.client._kite.CANDLE_TIMEFRAME if hasattr(self.historical_loader.client._kite, 'CANDLE_TIMEFRAME') else '5minute'}_{60}"

                from core.config import Config as _Config
                interval = _Config.CANDLE_TIMEFRAME
                days = _Config.HISTORICAL_DAYS
                ck = f"{symbol}_{interval}_{days}"

                with self.historical_loader._cache_lock:
                    existing = self.historical_loader._memory_cache.get(ck)
                    if existing is not None:
                        # Remove old row at same timestamp if exists, append new
                        existing = existing[existing.index != candle_time]
                        updated_df = pd.concat([existing, new_row]).sort_index()
                        self.historical_loader._memory_cache[ck] = updated_df
                        updated += 1

            logger.debug(f"Candle append complete: {updated}/{len(self._universe)} symbols updated.")

        except Exception as e:
            logger.warning(f"Bulk quote refresh failed (will use cached data): {e}")

    def _scan_symbol(self, symbol: str, token: int) -> Optional[TradeSignal]:
        """Scan a single symbol across all enabled strategies."""
        df = self.historical_loader.get_cached(symbol)
        if df is None or len(df) < Config.EMA_LONG + 10:
            return None

        live_price = self.ws_feed.get_ltp(token) if token else 0.0

        strategy_results = []
        for strategy in self.strategies:
            try:
                result = strategy.analyze(symbol, df, live_price)
                if result:
                    strategy_results.append(result)
            except Exception as e:
                logger.debug(f"Strategy {strategy.__class__.__name__} error on {symbol}: {e}")

        if not strategy_results:
            return None

        return self.confidence_engine.evaluate(symbol, strategy_results, df, live_price)

    def _dispatch_signal(self, signal: TradeSignal):
        """
        Dispatch signal to callback with cooldown to avoid spamming.
        Also registers the signal for live outcome tracking.
        """
        with self._signal_lock:
            now = datetime.now(IST)
            last_signal_time = self._emitted_signals.get(signal.symbol)

            if last_signal_time:
                age_minutes = (now - last_signal_time).total_seconds() / 60
                if age_minutes < self.SIGNAL_COOLDOWN_MINUTES:
                    logger.debug(
                        f"Signal cooldown active for {signal.symbol} "
                        f"({age_minutes:.0f}m ago)"
                    )
                    return

            self._emitted_signals[signal.symbol] = now
            logger.info(
                f"SIGNAL | {signal.symbol} | {signal.strategy} | "
                f"Entry:{signal.entry:.2f} SL:{signal.stop_loss:.2f} "
                f"T:{signal.target:.2f} Conf:{signal.confidence:.1f}%"
            )

        # Register for outcome tracking (target/SL monitoring)
        with self._live_signal_lock:
            self._live_signals[signal.symbol] = signal
            # Clear any previous outcome notification for this symbol
            self._notified_outcomes.pop(signal.symbol, None)

        try:
            self.signal_callback(signal)
        except Exception as e:
            logger.error(f"Signal dispatch error: {e}")

    # ──────────────────────────────────────────────────────────────────────────
    # Live Signal Outcome Tracking
    # ──────────────────────────────────────────────────────────────────────────

    def _check_live_signal_outcomes(self):
        """
        For every live signal sent (executed or not), check if the current
        price has hit the target or stop loss and notify via outcome_callback.
        """
        if not self.outcome_callback:
            return

        with self._live_signal_lock:
            signals = dict(self._live_signals)

        for symbol, signal in signals.items():
            # Skip if already notified for this signal
            if self._notified_outcomes.get(symbol):
                continue

            token = self._universe.get(symbol, 0)
            if not token:
                continue

            ltp = self.ws_feed.get_ltp(token)
            if ltp <= 0:
                continue

            outcome = None

            if signal.direction == "BUY":
                if ltp >= signal.target:
                    outcome = "TARGET"
                elif ltp <= signal.stop_loss:
                    outcome = "SL"
            else:  # SELL
                if ltp <= signal.target:
                    outcome = "TARGET"
                elif ltp >= signal.stop_loss:
                    outcome = "SL"

            if outcome:
                self._notified_outcomes[symbol] = outcome
                pnl_per_share = abs(signal.target - signal.entry) if outcome == "TARGET" \
                    else -abs(signal.entry - signal.stop_loss)
                total_pnl = pnl_per_share * signal.quantity

                if outcome == "TARGET":
                    emoji = "🎯✅"
                    result_text = "TARGET ACHIEVED"
                else:
                    emoji = "🛑❌"
                    result_text = "STOP LOSS HIT"

                msg = (
                    f"{emoji} *{result_text}*\n\n"
                    f"Symbol: `{symbol}`\n"
                    f"Direction: `{signal.direction}`\n"
                    f"Strategy: `{signal.strategy}`\n\n"
                    f"Entry was: `₹{signal.entry:.2f}`\n"
                    f"{'Target' if outcome == 'TARGET' else 'SL'}: "
                    f"`₹{signal.target if outcome == 'TARGET' else signal.stop_loss:.2f}`\n"
                    f"Current Price: `₹{ltp:.2f}`\n\n"
                    f"P&L per share: `₹{pnl_per_share:+.2f}`\n"
                    f"Total P&L ({signal.quantity} qty): `₹{total_pnl:+,.0f}`\n\n"
                    f"_{'Profit booked! 💰' if outcome == 'TARGET' else 'Loss contained. Next setup coming...'}_"
                )

                logger.info(f"Outcome: {symbol} | {result_text} @ ₹{ltp:.2f}")
                try:
                    self.outcome_callback(msg)
                except Exception as e:
                    logger.error(f"Outcome callback error: {e}")

                # Remove from live tracking after outcome
                with self._live_signal_lock:
                    self._live_signals.pop(symbol, None)

    # ──────────────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────────────

    def _is_market_open(self) -> bool:
        now = datetime.now(IST)
        if now.weekday() >= 5:
            return False
        market_open = now.replace(
            hour=Config.MARKET_OPEN_HOUR,
            minute=Config.MARKET_OPEN_MINUTE,
            second=0, microsecond=0
        )
        market_close = now.replace(
            hour=Config.MARKET_CLOSE_HOUR,
            minute=Config.MARKET_CLOSE_MINUTE,
            second=0, microsecond=0
        )
        return market_open <= now <= market_close

    def get_universe_size(self) -> int:
        return len(self._universe)