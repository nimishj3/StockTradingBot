"""
execution/telegram_bot.py
Telegram notification and command interface.
Compatible with python-telegram-bot 21.x and Python 3.13.
Runs in a dedicated thread with its own asyncio event loop.
"""

import asyncio
import threading
from typing import Callable, Dict, Optional
from datetime import datetime

from telegram import Bot, Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)
from telegram.constants import ParseMode

from core.config import Config
from core.logger import get_logger
from ai.confidence_engine import TradeSignal

logger = get_logger("execution.telegram_bot")


class TelegramNotifier:
    """
    Handles all Telegram communication.
    Runs the bot in a background thread with its own asyncio event loop.
    """

    def __init__(self, on_execute: Callable[[str], None], on_skip: Callable[[str], None]):
        self._on_execute = on_execute
        self._on_skip = on_skip
        self._pending_signals: Dict[str, TradeSignal] = {}
        self._app: Optional[Application] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()

    def start(self):
        """Start the Telegram bot in a background thread."""
        if not Config.TELEGRAM_BOT_TOKEN:
            logger.error("TELEGRAM_BOT_TOKEN not configured. Telegram disabled.")
            return

        self._thread = threading.Thread(
            target=self._run_bot,
            daemon=True,
            name="TelegramBotThread"
        )
        self._thread.start()
        self._ready.wait(timeout=15)
        logger.info("Telegram bot started.")

    def stop(self):
        """Stop the Telegram bot gracefully."""
        if self._loop and self._app:
            asyncio.run_coroutine_threadsafe(
                self._shutdown_app(), self._loop
            )
        logger.info("Telegram bot stopped.")

    def send_signal(self, signal: TradeSignal):
        self._pending_signals[signal.symbol] = signal
        self._send_async(signal.to_telegram_message(), parse_mode=ParseMode.MARKDOWN)

    def send_message(self, text: str, parse_mode: str = None):
        self._send_async(text, parse_mode=parse_mode)

    def send_trade_confirmation(self, symbol: str, order_id: str, signal):
        msg = (
            f"✅ *Trade Executed*\n\n"
            f"Symbol: `{symbol}`\n"
            f"Order ID: `{order_id}`\n"
            f"Direction: `{signal.direction}`\n"
            f"Entry: `₹{signal.entry:.2f}`\n"
            f"Qty: `{signal.quantity}`\n"
            f"SL: `₹{signal.stop_loss:.2f}`\n"
            f"Target: `₹{signal.target:.2f}`\n"
            f"Mode: `{Config.TRADING_MODE}`"
        )
        self._send_async(msg, parse_mode=ParseMode.MARKDOWN)

    def send_error(self, context: str, error: str):
        msg = f"⚠️ *Error in {context}*\n\n`{error[:300]}`"
        self._send_async(msg, parse_mode=ParseMode.MARKDOWN)

    def send_status(self, status_text: str):
        self._send_async(f"📊 *Status*\n\n{status_text}", parse_mode=ParseMode.MARKDOWN)

    def _run_bot(self):
        """Entry point for the bot thread — owns its own event loop."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start_app())
        except Exception as e:
            logger.error(f"Telegram bot thread error: {e}")
        finally:
            self._loop.close()

    async def _start_app(self):
        """Build and run the Application inside the thread's event loop."""
        self._app = (
            Application.builder()
            .token(Config.TELEGRAM_BOT_TOKEN)
            .build()
        )

        self._app.add_handler(CommandHandler("start", self._cmd_start))
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(CommandHandler("pending", self._cmd_pending))
        self._app.add_handler(CommandHandler("help", self._cmd_help))
        self._app.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self._handle_message)
        )

        await self._app.initialize()
        await self._app.start()
        self._ready.set()

        logger.info("Telegram bot polling started.")
        await self._app.updater.start_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )

        await asyncio.Event().wait()

    async def _shutdown_app(self):
        try:
            if self._app.updater.running:
                await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
        except Exception as e:
            logger.debug(f"Shutdown (safe to ignore): {e}")

    def _send_async(self, text: str, parse_mode: str = None):
        if not Config.TELEGRAM_CHAT_ID:
            logger.info(f"[TELEGRAM] {text[:200]}")
            return
        if self._loop and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(
                self._do_send(text, parse_mode), self._loop
            )
        else:
            logger.info(f"[TELEGRAM - loop not ready] {text[:150]}")

    async def _do_send(self, text: str, parse_mode: str = None):
        """Send message with retry on network errors."""
        max_retries = 3
        for attempt in range(max_retries):
            try:
                bot = self._app.bot if self._app else Bot(token=Config.TELEGRAM_BOT_TOKEN)
                await bot.send_message(
                    chat_id=Config.TELEGRAM_CHAT_ID,
                    text=text,
                    parse_mode=parse_mode,
                )
                return  # success
            except Exception as e:
                error_str = str(e)
                if any(x in error_str for x in ["ConnectError", "NetworkError", "nodename", "timeout"]):
                    if attempt < max_retries - 1:
                        wait = 5 * (attempt + 1)  # 5s, 10s, 15s
                        logger.warning(
                            f"Telegram network error, retrying in {wait}s "
                            f"(attempt {attempt + 1}/{max_retries})"
                        )
                        await asyncio.sleep(wait)
                    else:
                        logger.error(f"Telegram send failed after {max_retries} attempts: {e}")
                else:
                    logger.error(f"Telegram send failed: {e}")
                    return  # non-network error, don't retry

    async def _cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            "🤖 *Millionaire Trading Bot Active*\n\n"
            "Reply with:\n"
            "• `EXECUTE <SYMBOL>` — confirm trade\n"
            "• `SKIP <SYMBOL>` — dismiss signal\n\n"
            "/status | /pending | /help",
            parse_mode=ParseMode.MARKDOWN
        )

    async def _cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = (
            f"🟢 Bot *RUNNING*\n\n"
            f"Mode: `{Config.TRADING_MODE}`\n"
            f"Pending Signals: `{len(self._pending_signals)}`\n"
            f"Min Confidence: `{Config.MIN_CONFIDENCE_SCORE}%`\n"
            f"Time: `{datetime.now().strftime('%H:%M:%S')}`"
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

    async def _cmd_pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._pending_signals:
            await update.message.reply_text("No pending signals.")
            return
        lines = ["*Pending Signals:*\n"]
        for symbol, sig in self._pending_signals.items():
            lines.append(
                f"• `{symbol}` | {sig.direction} | "
                f"Entry: ₹{sig.entry:.2f} | Conf: {sig.confidence:.0f}%"
            )
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    async def _cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            "*Commands:*\n\n"
            "`EXECUTE <SYMBOL>` — Execute trade\n"
            "`SKIP <SYMBOL>` — Skip signal\n"
            "/status /pending /help",
            parse_mode=ParseMode.MARKDOWN
        )

    async def _handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.message or not update.message.text:
            return

        parts = update.message.text.strip().upper().split()
        if len(parts) < 2:
            await update.message.reply_text(
                "❓ Use `EXECUTE SYMBOL` or `SKIP SYMBOL`",
                parse_mode=ParseMode.MARKDOWN
            )
            return

        command, symbol = parts[0], parts[1]

        if command == "EXECUTE":
            if symbol not in self._pending_signals:
                await update.message.reply_text(
                    f"⚠️ No pending signal for `{symbol}`", parse_mode=ParseMode.MARKDOWN
                )
                return
            await update.message.reply_text(
                f"⏳ Executing `{symbol}`...", parse_mode=ParseMode.MARKDOWN
            )
            self._pending_signals.pop(symbol, None)
            threading.Thread(target=self._on_execute, args=(symbol,), daemon=True).start()

        elif command == "SKIP":
            if symbol in self._pending_signals:
                self._pending_signals.pop(symbol)
                await update.message.reply_text(
                    f"⏭ `{symbol}` skipped.", parse_mode=ParseMode.MARKDOWN
                )
                threading.Thread(target=self._on_skip, args=(symbol,), daemon=True).start()
            else:
                await update.message.reply_text(
                    f"ℹ️ No pending signal for `{symbol}`.", parse_mode=ParseMode.MARKDOWN
                )
        else:
            await update.message.reply_text(
                "❓ Use `EXECUTE SYMBOL` or `SKIP SYMBOL`", parse_mode=ParseMode.MARKDOWN
            )