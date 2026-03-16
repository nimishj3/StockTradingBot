"""
data/historical_loader.py
Fetches and caches historical OHLCV data for all tracked instruments.
Uses disk cache to minimize API calls and respect rate limits.
"""

import json
import pickle
import time
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytz

from core.config import Config
from core.logger import get_logger
from data.zerodha_client import ZerodhaClient

logger = get_logger("data.historical_loader")

IST = pytz.timezone("Asia/Kolkata")


class HistoricalLoader:
    """
    Loads and caches historical OHLCV candle data.

    Features:
    - Disk-based cache with date-based invalidation
    - Batch loading with rate limit compliance
    - Returns pandas DataFrames with proper indexing
    """

    def __init__(self):
        self.client = ZerodhaClient()
        self.cache_dir = Config.DATA_DIR / "historical"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: Dict[str, pd.DataFrame] = {}
        self._cache_lock = threading.Lock()

    # ──────────────────────────────────────────────────────────────────────────
    # Public Interface
    # ──────────────────────────────────────────────────────────────────────────

    def load(
        self,
        symbol: str,
        instrument_token: int,
        interval: str = None,
        days: int = None,
        force_refresh: bool = False,
    ) -> Optional[pd.DataFrame]:
        """
        Load historical data for a single instrument.

        Args:
            symbol:           Trading symbol e.g. "RELIANCE"
            instrument_token: Zerodha instrument token
            interval:         Candle interval (defaults to config value)
            days:             Number of historical days (defaults to config value)
            force_refresh:    Bypass cache and re-fetch from API

        Returns:
            DataFrame with columns: open, high, low, close, volume
            Index: datetime (IST, timezone-aware)
            Returns None on failure.
        """
        interval = interval or Config.CANDLE_TIMEFRAME
        days = days or Config.HISTORICAL_DAYS

        cache_key = f"{symbol}_{interval}_{days}"

        if not force_refresh:
            # Check memory cache first
            with self._cache_lock:
                if cache_key in self._memory_cache:
                    df = self._memory_cache[cache_key]
                    if self._is_fresh(df):
                        logger.debug(f"Memory cache hit for {symbol}")
                        return df

            # Check disk cache
            cached = self._load_disk_cache(cache_key)
            if cached is not None:
                with self._cache_lock:
                    self._memory_cache[cache_key] = cached
                logger.debug(f"Disk cache hit for {symbol}")
                return cached

        # Fetch from API
        df = self._fetch_from_api(symbol, instrument_token, interval, days)
        if df is not None and not df.empty:
            self._save_disk_cache(cache_key, df)
            with self._cache_lock:
                self._memory_cache[cache_key] = df
        return df

    def load_batch(
        self,
        instruments: List[Tuple[str, int]],
        interval: str = None,
        days: int = None,
        delay_seconds: float = 0.4,
    ) -> Dict[str, pd.DataFrame]:
        """
        Load historical data for multiple instruments with rate limit compliance.

        Args:
            instruments:    List of (symbol, instrument_token) tuples
            interval:       Candle interval
            days:           Historical days
            delay_seconds:  Delay between API calls

        Returns:
            Dict mapping symbol -> DataFrame
        """
        results: Dict[str, pd.DataFrame] = {}
        total = len(instruments)

        for i, (symbol, token) in enumerate(instruments):
            logger.info(f"Loading history {i + 1}/{total}: {symbol}")
            df = self.load(symbol, token, interval, days)
            if df is not None:
                results[symbol] = df
            time.sleep(delay_seconds)

        logger.info(f"Loaded historical data for {len(results)}/{total} instruments.")
        return results

    def get_cached(self, symbol: str, interval: str = None, days: int = None) -> Optional[pd.DataFrame]:
        """Return cached DataFrame without triggering a fetch."""
        interval = interval or Config.CANDLE_TIMEFRAME
        days = days or Config.HISTORICAL_DAYS
        cache_key = f"{symbol}_{interval}_{days}"
        with self._cache_lock:
            return self._memory_cache.get(cache_key)

    def update_with_latest(self, symbol: str, instrument_token: int) -> Optional[pd.DataFrame]:
        """
        Append the latest candle data to existing cache.
        Used during intraday scanning to keep data fresh.
        """
        interval = Config.CANDLE_TIMEFRAME
        days = Config.HISTORICAL_DAYS
        cache_key = f"{symbol}_{interval}_{days}"

        existing = self.get_cached(symbol)
        if existing is None or existing.empty:
            return self.load(symbol, instrument_token, force_refresh=True)

        # Fetch last 2 days to ensure we have latest candles
        df_new = self._fetch_from_api(symbol, instrument_token, interval, days=2)
        if df_new is None or df_new.empty:
            return existing

        # Merge and deduplicate
        df_combined = pd.concat([existing, df_new])
        df_combined = df_combined[~df_combined.index.duplicated(keep="last")]
        df_combined.sort_index(inplace=True)

        with self._cache_lock:
            self._memory_cache[cache_key] = df_combined

        return df_combined

    # ──────────────────────────────────────────────────────────────────────────
    # Private Helpers
    # ──────────────────────────────────────────────────────────────────────────

    def _fetch_from_api(
        self,
        symbol: str,
        instrument_token: int,
        interval: str,
        days: int,
    ) -> Optional[pd.DataFrame]:
        """Fetch OHLCV data from Zerodha API and return as DataFrame."""
        try:
            to_date = datetime.now(IST)
            from_date = to_date - timedelta(days=days)

            raw = self.client.get_historical_data(
                instrument_token=instrument_token,
                from_date=from_date,
                to_date=to_date,
                interval=interval,
            )

            if not raw:
                logger.warning(f"No data returned for {symbol}")
                return None

            df = pd.DataFrame(raw)
            df.rename(columns={"date": "datetime"}, inplace=True)
            df["datetime"] = pd.to_datetime(df["datetime"])

            if df["datetime"].dt.tz is None:
                df["datetime"] = df["datetime"].dt.tz_localize(IST)
            else:
                df["datetime"] = df["datetime"].dt.tz_convert(IST)

            df.set_index("datetime", inplace=True)
            df = df[["open", "high", "low", "close", "volume"]].copy()
            df = df.astype({"open": float, "high": float, "low": float, "close": float, "volume": int})
            df.sort_index(inplace=True)

            logger.debug(f"Fetched {len(df)} candles for {symbol} ({interval}, {days}d)")
            return df

        except Exception as e:
            logger.error(f"Failed to fetch historical data for {symbol}: {e}")
            return None

    def _is_fresh(self, df: pd.DataFrame, max_age_minutes: int = 8) -> bool:
        """Check if cached data is recent enough."""
        if df is None or df.empty:
            return False
        last_candle = df.index[-1]
        now = datetime.now(IST)
        age = (now - last_candle).total_seconds() / 60
        return age <= max_age_minutes

    def _cache_path(self, cache_key: str) -> Path:
        return self.cache_dir / f"{cache_key}.pkl"

    def _load_disk_cache(self, cache_key: str) -> Optional[pd.DataFrame]:
        """Load DataFrame from disk cache if it exists and is from today."""
        path = self._cache_path(cache_key)
        if not path.exists():
            return None
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            if mtime.date() < datetime.now().date():
                logger.debug(f"Disk cache expired for {cache_key}")
                return None
            with open(path, "rb") as f:
                df = pickle.load(f)
            return df
        except Exception as e:
            logger.warning(f"Failed to load disk cache {cache_key}: {e}")
            return None

    def _save_disk_cache(self, cache_key: str, df: pd.DataFrame):
        """Persist DataFrame to disk cache."""
        path = self._cache_path(cache_key)
        try:
            with open(path, "wb") as f:
                pickle.dump(df, f)
        except Exception as e:
            logger.warning(f"Failed to save disk cache {cache_key}: {e}")

    def clear_cache(self):
        """Clear all caches (useful for testing)."""
        with self._cache_lock:
            self._memory_cache.clear()
        for f in self.cache_dir.glob("*.pkl"):
            f.unlink()
        logger.info("Historical cache cleared.")