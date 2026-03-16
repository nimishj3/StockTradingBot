"""
scanner/universe_builder.py
Builds and manages the universe of tradable F&O stocks for scanning.
Filters out illiquid instruments and maintains a watchlist.
"""

import json
from pathlib import Path
from typing import Dict, List, Tuple, Optional
from datetime import datetime

from core.config import Config
from core.logger import get_logger
from data.zerodha_client import ZerodhaClient

logger = get_logger("scanner.universe_builder")


# Top F&O stocks by liquidity (NSE) - used as fallback if API fetch fails
DEFAULT_FNO_UNIVERSE = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "HINDUNILVR", "ITC", "KOTAKBANK", "LT", "SBIN",
    "BHARTIARTL", "AXISBANK", "ASIANPAINT", "MARUTI", "TITAN",
    "SUNPHARMA", "ULTRACEMCO", "NESTLEIND", "WIPRO", "HCLTECH",
    "BAJFINANCE", "BAJAJFINSV", "TECHM", "NTPC", "POWERGRID",
    "ONGC", "BPCL", "COALINDIA", "TATAMOTORS", "TATASTEEL",
    "HINDALCO", "GRASIM", "ADANIENT", "ADANIPORTS", "CIPLA",
    "DRREDDY", "DIVISLAB", "APOLLOHOSP", "DMART", "INDUSINDBK",
    "EICHERMOT", "HEROMOTOCO", "BAJAJ-AUTO", "TATACONSUM", "BRITANNIA",
    "JSWSTEEL", "SAIL", "NMDC", "VEDL", "HINDZINC",
]


class UniverseBuilder:
    """
    Manages the tradable universe for the scanner.

    Responsibilities:
    - Fetch NSE F&O instrument list from Zerodha
    - Map symbols to instrument tokens
    - Provide daily candle instruments (NSE equities)
    - Cache universe to disk for resilience
    """

    UNIVERSE_CACHE_FILE = Config.DATA_DIR / "universe_cache.json"

    def __init__(self):
        self.client = ZerodhaClient()
        self._universe: Dict[str, int] = {}   # symbol -> instrument_token (NSE equity)
        self._fno_symbols: List[str] = []

    # ──────────────────────────────────────────────────────────────────────────
    # Public Interface
    # ──────────────────────────────────────────────────────────────────────────

    def build(self, force_refresh: bool = False) -> Dict[str, int]:
        """
        Build the symbol -> token mapping for all F&O stocks.

        Args:
            force_refresh: Bypass disk cache and re-fetch from API

        Returns:
            Dict mapping symbol -> NSE equity instrument token
        """
        if not force_refresh:
            cached = self._load_cache()
            if cached:
                self._universe = cached
                logger.info(f"Loaded universe from cache: {len(self._universe)} symbols.")
                return self._universe

        try:
            self._universe = self._build_from_api()
        except Exception as e:
            logger.error(f"Failed to build universe from API: {e}. Using default list.")
            self._universe = self._build_from_default()

        if self._universe:
            self._save_cache(self._universe)

        logger.info(f"Universe built: {len(self._universe)} tradable symbols.")
        return self._universe

    def get_tokens(self) -> Dict[str, int]:
        """Return current universe dict."""
        return self._universe

    def get_symbols(self) -> List[str]:
        """Return list of all symbols."""
        return list(self._universe.keys())

    def get_token(self, symbol: str) -> Optional[int]:
        """Get instrument token for a symbol."""
        return self._universe.get(symbol)

    def get_instrument_pairs(self) -> List[Tuple[str, int]]:
        """Return list of (symbol, token) tuples."""
        return list(self._universe.items())

    def get_websocket_tokens(self) -> List[int]:
        """Return all instrument tokens for WebSocket subscription."""
        return list(self._universe.values())

    def get_token_to_symbol_map(self) -> Dict[int, str]:
        """Return reversed mapping: token -> symbol."""
        return {v: k for k, v in self._universe.items()}

    # ──────────────────────────────────────────────────────────────────────────
    # Private Helpers
    # ──────────────────────────────────────────────────────────────────────────

    def _build_from_api(self) -> Dict[str, int]:
        """
        Fetch NSE instruments and filter for F&O eligible stocks.
        Returns mapping of equity symbol -> equity instrument token.
        """
        logger.info("Fetching NSE instruments from Zerodha API...")
        nse_instruments = self.client.get_instruments("NSE")
        logger.info(f"Total NSE instruments: {len(nse_instruments)}")

        logger.info("Fetching NFO instruments to identify F&O eligible stocks...")
        nfo_instruments = self.client.get_instruments("NFO")

        # Get F&O eligible symbols from NFO (futures contracts)
        fno_symbols = set()
        for inst in nfo_instruments:
            if inst.get("instrument_type") == "FUT":
                symbol = inst.get("name", "")
                if symbol:
                    fno_symbols.add(symbol)

        logger.info(f"F&O eligible symbols: {len(fno_symbols)}")

        # Map F&O symbols to NSE equity tokens
        universe = {}
        for inst in nse_instruments:
            symbol = inst.get("tradingsymbol", "")
            inst_type = inst.get("instrument_type", "")
            segment = inst.get("segment", "")

            # Only NSE equity instruments
            if inst_type == "EQ" and segment == "NSE" and symbol in fno_symbols:
                universe[symbol] = inst["instrument_token"]

        return universe

    def _build_from_default(self) -> Dict[str, int]:
        """
        Build universe from default list with token lookup.
        Used as fallback when API is unavailable.
        """
        logger.warning("Building universe from hardcoded F&O list (no token data).")
        # Without tokens we can't fetch historical data, so return empty
        # This will cause scanner to use LTP-based analysis only
        return {symbol: 0 for symbol in DEFAULT_FNO_UNIVERSE}

    def _save_cache(self, universe: Dict[str, int]):
        """Persist universe to disk with timestamp."""
        try:
            cache_data = {
                "timestamp": datetime.now().isoformat(),
                "universe": universe,
            }
            with open(self.UNIVERSE_CACHE_FILE, "w") as f:
                json.dump(cache_data, f, indent=2)
            logger.debug(f"Universe cached to {self.UNIVERSE_CACHE_FILE}")
        except Exception as e:
            logger.warning(f"Failed to save universe cache: {e}")

    def _load_cache(self) -> Optional[Dict[str, int]]:
        """Load universe from disk cache if from today."""
        if not self.UNIVERSE_CACHE_FILE.exists():
            return None
        try:
            with open(self.UNIVERSE_CACHE_FILE, "r") as f:
                data = json.load(f)
            ts = datetime.fromisoformat(data["timestamp"])
            if ts.date() < datetime.now().date():
                logger.debug("Universe cache is from a previous day, refreshing.")
                return None
            return data["universe"]
        except Exception as e:
            logger.warning(f"Failed to load universe cache: {e}")
            return None
