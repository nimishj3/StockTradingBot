"""
main.py
Entry point for the Millionaire Trading Bot.

Usage:
    python main.py              # Start the trading bot
    python token_generator.py   # Generate daily Zerodha access token

Before first run:
    1. Copy .env.example to .env
    2. Fill in your Zerodha API key, secret, Telegram bot token, and chat ID
    3. Run: python token_generator.py
    4. Run: python main.py
"""

import sys
import os
import resource
from pathlib import Path

# Ensure project root is in Python path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# ── Raise file descriptor limit ───────────────────────────────────────────────
# macOS default is 256 — too low for 206 WebSocket subs + Excel + log files.
# Raising to 4096 prevents "Too many open files" (Errno 24) mid-session.
try:
    _soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    _target = min(4096, _hard)
    if _soft < _target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (_target, _hard))
        print(f"[INFO] File descriptor limit raised: {_soft} → {_target}")
except Exception:
    pass  # Non-fatal — continue even if limit can't be raised

from core.config import Config
from core.logger import get_logger
from engine.trading_engine import TradingEngine

logger = get_logger("main")


def check_prerequisites():
    """Verify all prerequisites before starting."""
    errors = []

    # Check .env exists
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        errors.append(
            "'.env' file not found. Copy '.env.example' to '.env' and fill in your credentials."
        )

    # Check access token
    if not Config.ZERODHA_ACCESS_TOKEN:
        errors.append(
            "Zerodha access token not found. Run 'python token_generator.py' first."
        )

    # Check Telegram
    if not Config.TELEGRAM_BOT_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN not set in .env")
    if not Config.TELEGRAM_CHAT_ID:
        errors.append("TELEGRAM_CHAT_ID not set in .env")

    return errors


def print_banner():
    """Print startup banner."""
    print("\n" + "=" * 60)
    print("  ╔╦╗╦╦  ╦  ╦╔═╗╔╗╔╔═╗╦╦═╗╔═╗")
    print("  ║║║║║  ║  ║║ ║║║║╠═╣║╠╦╝║╣ ")
    print("  ╩ ╩╩╩═╝╩═╝╩╚═╝╝╚╝╩ ╩╩╩╚═╚═╝")
    print("  TRADING BOT  |  ZERODHA + TELEGRAM")
    print("=" * 60)
    print(f"  Mode:           {Config.TRADING_MODE}")
    print(f"  Max Capital:    ₹{Config.MAX_CAPITAL_PER_TRADE:,.0f} per trade")
    print(f"  Confidence Min: {Config.MIN_CONFIDENCE_SCORE}%")
    print(f"  Max Open Trades:{Config.MAX_OPEN_TRADES}")
    print(f"  Timeframe:      {Config.CANDLE_TIMEFRAME}")
    strategies = []
    if Config.ENABLE_INTRADAY: strategies.append("EMA")
    if Config.ENABLE_MOMENTUM: strategies.append("Momentum")
    if Config.ENABLE_SWING: strategies.append("Swing")
    print(f"  Strategies:     {', '.join(strategies)}")
    print("=" * 60 + "\n")


def main():
    """Main entry point."""
    print_banner()

    # Check prerequisites
    errors = check_prerequisites()
    if errors:
        print("❌ Prerequisites not met:\n")
        for err in errors:
            print(f"   • {err}")
        print("\n📖 Quick Start:")
        print("   1. cp .env.example .env")
        print("   2. Edit .env with your credentials")
        print("   3. python token_generator.py")
        print("   4. python main.py")
        sys.exit(1)

    logger.info("Starting Millionaire Trading Bot...")

    # Initialize and start the engine
    engine = TradingEngine()

    try:
        engine.initialize()
        engine.start()
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
    except Exception as e:
        logger.critical(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)
    finally:
        logger.info("Bot stopped.")


if __name__ == "__main__":
    main()