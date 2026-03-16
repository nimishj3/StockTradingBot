"""
core/config.py
Centralized configuration management for the Millionaire Trading Bot.
Loads all settings from environment variables with sensible defaults.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file from project root
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Config:
    """
    Singleton configuration class. All modules import this instance.
    """

    # ─── Zerodha ───────────────────────────────────────────────────────────────
    ZERODHA_API_KEY: str = os.getenv("ZERODHA_API_KEY", "")
    ZERODHA_API_SECRET: str = os.getenv("ZERODHA_API_SECRET", "")
    ZERODHA_ACCESS_TOKEN: str = os.getenv("ZERODHA_ACCESS_TOKEN", "")

    # ─── Telegram ──────────────────────────────────────────────────────────────
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # ─── Trading Parameters ────────────────────────────────────────────────────
    TRADING_MODE: str = os.getenv("TRADING_MODE", "PAPER")          # PAPER | LIVE
    MAX_CAPITAL_PER_TRADE: float = float(os.getenv("MAX_CAPITAL_PER_TRADE", 100000))
    MIN_CONFIDENCE_SCORE: float = float(os.getenv("MIN_CONFIDENCE_SCORE", 75))
    MAX_OPEN_TRADES: int = int(os.getenv("MAX_OPEN_TRADES", 5))
    RISK_REWARD_RATIO: float = float(os.getenv("RISK_REWARD_RATIO", 2.0))

    # ─── Strategy Toggles ──────────────────────────────────────────────────────
    ENABLE_INTRADAY: bool = os.getenv("ENABLE_INTRADAY", "true").lower() == "true"
    ENABLE_MOMENTUM: bool = os.getenv("ENABLE_MOMENTUM", "true").lower() == "true"
    ENABLE_SWING: bool = os.getenv("ENABLE_SWING", "true").lower() == "true"

    # ─── Scanner Configuration ─────────────────────────────────────────────────
    SCAN_INTERVAL_SECONDS: int = int(os.getenv("SCAN_INTERVAL_SECONDS", 60))
    HISTORICAL_DAYS: int = int(os.getenv("HISTORICAL_DAYS", 60))
    CANDLE_TIMEFRAME: str = os.getenv("CANDLE_TIMEFRAME", "5minute")

    # ─── EMA Periods ───────────────────────────────────────────────────────────
    EMA_SHORT: int = 9
    EMA_MID: int = 21
    EMA_TREND: int = 50
    EMA_LONG: int = 200

    # ─── Paths ─────────────────────────────────────────────────────────────────
    BASE_DIR: Path = BASE_DIR
    LOG_DIR: Path = BASE_DIR / "logs"
    DATA_DIR: Path = BASE_DIR / "data_cache"
    REPORTS_DIR: Path = BASE_DIR / "reports_output"
    TOKEN_FILE: Path = BASE_DIR / ".zerodha_token"

    # ─── Market Hours (IST) ────────────────────────────────────────────────────
    MARKET_OPEN_HOUR: int = 9
    MARKET_OPEN_MINUTE: int = 15
    MARKET_CLOSE_HOUR: int = 15
    MARKET_CLOSE_MINUTE: int = 30

    # ─── Exchange ──────────────────────────────────────────────────────────────
    EXCHANGE_NSE: str = "NSE"
    EXCHANGE_NFO: str = "NFO"
    PRODUCT_MIS: str = "MIS"   # Intraday
    PRODUCT_CNC: str = "CNC"   # Delivery

    @classmethod
    def validate(cls) -> bool:
        """Validate that critical configuration values are set."""
        errors = []
        if not cls.ZERODHA_API_KEY:
            errors.append("ZERODHA_API_KEY is not set")
        if not cls.ZERODHA_API_SECRET:
            errors.append("ZERODHA_API_SECRET is not set")
        if not cls.TELEGRAM_BOT_TOKEN:
            errors.append("TELEGRAM_BOT_TOKEN is not set")
        if not cls.TELEGRAM_CHAT_ID:
            errors.append("TELEGRAM_CHAT_ID is not set")
        if errors:
            for e in errors:
                print(f"[CONFIG ERROR] {e}")
            return False
        return True

    @classmethod
    def update_access_token(cls, token: str):
        """Update access token in memory and persist to .env file."""
        cls.ZERODHA_ACCESS_TOKEN = token
        env_path = cls.BASE_DIR / ".env"
        lines = []
        token_set = False
        if env_path.exists():
            with open(env_path, "r") as f:
                for line in f:
                    if line.startswith("ZERODHA_ACCESS_TOKEN="):
                        lines.append(f"ZERODHA_ACCESS_TOKEN={token}\n")
                        token_set = True
                    else:
                        lines.append(line)
        if not token_set:
            lines.append(f"ZERODHA_ACCESS_TOKEN={token}\n")
        with open(env_path, "w") as f:
            f.writelines(lines)


# ─── Ensure required directories exist ────────────────────────────────────────
for _dir in [Config.LOG_DIR, Config.DATA_DIR, Config.REPORTS_DIR]:
    _dir.mkdir(parents=True, exist_ok=True)
