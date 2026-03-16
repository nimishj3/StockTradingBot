"""
engine/trading_engine.py
Central orchestrator for the entire trading bot.
"""

import sys
import time
import threading
from datetime import datetime

import pytz
import schedule

from core.config import Config
from core.logger import get_logger
from data.websocket_feed import WebSocketFeed
from scanner.market_scanner import MarketScanner
from execution.telegram_bot import TelegramNotifier
from execution.trade_executor import TradeExecutor
from reports.trade_logger import TradeLogger
from reports.performance_report import PerformanceReport
from ai.confidence_engine import TradeSignal

logger = get_logger("engine.trading_engine")
IST = pytz.timezone("Asia/Kolkata")


class TradingEngine:

    def __init__(self):
        logger.info("=" * 60)
        logger.info("  MILLIONAIRE TRADING BOT")
        logger.info(f"  Mode: {Config.TRADING_MODE}")
        logger.info(f"  Min Confidence: {Config.MIN_CONFIDENCE_SCORE}%")
        logger.info("=" * 60)

        if not Config.validate():
            logger.error("Configuration validation failed. Check .env file.")
            sys.exit(1)

        self.ws_feed = WebSocketFeed()
        self.executor = TradeExecutor(on_trade_closed=self._on_trade_closed)
        self.telegram = TelegramNotifier(
            on_execute=self._on_execute_command,
            on_skip=self._on_skip_command,
        )
        self.scanner = MarketScanner(
            websocket_feed=self.ws_feed,
            signal_callback=self._on_signal,
            outcome_callback=self._on_signal_outcome,
        )
        self.trade_logger = TradeLogger()
        self.performance = PerformanceReport()
        self._running = False
        self._shutdown_event = threading.Event()

    # ──────────────────────────────────────────────────────────────────────────
    # Lifecycle
    # ──────────────────────────────────────────────────────────────────────────

    def initialize(self):
        logger.info("Initializing trading engine...")
        try:
            self.scanner.initialize()
            logger.info("Trading engine initialized successfully.")
            self.telegram.send_message(
                f"🤖 *Millionaire Trading Bot Initialized*\n\n"
                f"Universe: `{self.scanner.get_universe_size()} symbols`\n"
                f"Mode: `{Config.TRADING_MODE}`\n"
                f"Strategies: `{self._get_active_strategies()}`\n"
                f"Min Confidence: `{Config.MIN_CONFIDENCE_SCORE}%`"
            )
        except Exception as e:
            logger.error(f"Initialization failed: {e}")
            self.telegram.send_error("Initialization", str(e))
            raise

    def start(self):
        logger.info("Starting trading engine...")
        self._running = True
        self.telegram.start()
        self.scanner.start_scanning()
        self._schedule_daily_tasks()
        logger.info("Trading engine running. Waiting for signals...")
        try:
            while self._running and not self._shutdown_event.is_set():
                schedule.run_pending()
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def shutdown(self):
        logger.info("Shutting down trading engine...")
        self._running = False
        self.scanner.stop()
        self.executor.stop_monitoring()
        self.telegram.stop()
        try:
            report = self.performance.generate_daily_report()
            self.telegram.send_message(f"📊 *End of Day Report*\n\n{report}")
        except Exception:
            pass
        logger.info("Trading engine shutdown complete.")
        self._shutdown_event.set()

    # ──────────────────────────────────────────────────────────────────────────
    # Signal Processing
    # ──────────────────────────────────────────────────────────────────────────

    def _on_signal(self, signal: TradeSignal):
        logger.info(
            f"NEW SIGNAL | {signal.symbol} | {signal.direction} | "
            f"Confidence: {signal.confidence:.1f}% | Strategy: {signal.strategy}"
        )
        # Log to Excel "All Signals" sheet immediately
        self.trade_logger.log_signal(signal)
        self.executor.register_signal(signal)
        self.telegram.send_signal(signal)

    def _on_signal_outcome(self, message: str, symbol: str, outcome: str,
                           exit_price: float, total_pnl: float):
        """
        Called when any signal's target or SL is hit (executed or not).
        1. Sends Telegram notification
        2. Updates the Excel All Signals sheet with outcome
        """
        self.telegram.send_message(message)
        self.trade_logger.update_signal_outcome(symbol, outcome, exit_price, total_pnl)

    def _on_execute_command(self, symbol: str):
        logger.info(f"Execution confirmed by user for: {symbol}")
        try:
            order_id = self.executor.execute(symbol)
            if order_id:
                signal = self._find_executed_signal(symbol)
                self.telegram.send_trade_confirmation(symbol, order_id, signal)
                logger.info(f"Trade executed: {symbol} | Order ID: {order_id}")
            else:
                self.telegram.send_message(
                    f"⚠️ Could not execute trade for `{symbol}`. "
                    f"Max trades reached or signal expired."
                )
        except Exception as e:
            logger.error(f"Execution failed for {symbol}: {e}")
            self.telegram.send_error(f"Trade Execution ({symbol})", str(e))

    def _on_skip_command(self, symbol: str):
        logger.info(f"Signal skipped by user: {symbol}")
        self.executor.skip(symbol)

    def _on_trade_closed(self, trade):
        pnl_emoji = "✅" if trade.pnl >= 0 else "❌"
        logger.info(f"Trade closed: {trade.symbol} | P&L: ₹{trade.pnl:+,.2f} | {trade.status}")
        # Log to Excel "Executed Trades" sheet
        self.trade_logger.log_executed_trade(trade)
        msg = (
            f"{pnl_emoji} *Trade Closed: {trade.symbol}*\n\n"
            f"Direction: `{trade.direction}`\n"
            f"Entry: `₹{trade.entry_price:.2f}`\n"
            f"Exit: `₹{trade.exit_price:.2f}`\n"
            f"P&L: `₹{trade.pnl:+,.2f}`\n"
            f"Status: `{trade.status}`"
        )
        self.telegram.send_message(msg)

    # ──────────────────────────────────────────────────────────────────────────
    # Scheduled Tasks
    # ──────────────────────────────────────────────────────────────────────────

    def _schedule_daily_tasks(self):
        schedule.every().day.at("09:00").do(self._pre_market_refresh)
        schedule.every().day.at("15:35").do(self._end_of_day_routine)
        schedule.every().monday.at("08:00").do(self._weekly_report)
        logger.info("Daily tasks scheduled.")

    def _pre_market_refresh(self):
        logger.info("Pre-market data refresh started...")
        try:
            self.scanner.initialize()
            self.telegram.send_message("🌅 Pre-market refresh complete. Ready for trading.")
        except Exception as e:
            logger.error(f"Pre-market refresh failed: {e}")
            self.telegram.send_error("Pre-market Refresh", str(e))

    def _end_of_day_routine(self):
        logger.info("Running end-of-day routine...")
        self.telegram.send_message(self.performance.generate_daily_report())
        self.telegram.send_message(self.performance.generate_strategy_breakdown())

    def _weekly_report(self):
        self.telegram.send_message(
            f"📅 Weekly Report\n\n{self.performance.generate_monthly_report()}"
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────────────

    def _get_active_strategies(self) -> str:
        strategies = []
        if Config.ENABLE_INTRADAY: strategies.append("EMA Pullback")
        if Config.ENABLE_MOMENTUM: strategies.append("Momentum")
        if Config.ENABLE_SWING: strategies.append("Swing")
        return ", ".join(strategies) if strategies else "None"

    def _find_executed_signal(self, symbol: str):
        trade = self.executor._active_trades.get(symbol)
        if trade and trade.signal:
            return trade.signal

        class StubSignal:
            direction = "BUY"
            entry = 0.0
            stop_loss = 0.0
            target = 0.0
            quantity = 0
            strategy = "Unknown"

        return StubSignal()