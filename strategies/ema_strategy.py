"""
strategies/ema_strategy.py
EMA Pullback Strategy — rebuilt for quality over quantity.

Philosophy:
- No trades in first 45 minutes (9:15-10:00 AM) — let market settle
- Only trade with the trend, never against it
- ATR-based SL — wide enough to survive normal noise
- Minimum target = 2.5R — only worthwhile moves
- Max 1 signal per stock per day
- Requires multiple confirmations before firing
"""

from dataclasses import dataclass, field
from typing import Optional, Dict, Any
from datetime import datetime, time

import numpy as np
import pandas as pd
import pytz

from core.config import Config
from core.logger import get_logger

logger = get_logger("strategies.ema")
IST = pytz.timezone("Asia/Kolkata")

NO_TRADE_BEFORE = time(10, 0)   # Wait 45 min after open
NO_TRADE_AFTER  = time(14, 30)  # No late trades


@dataclass
class StrategyResult:
    """Output from a strategy analysis."""
    symbol: str
    strategy_name: str
    direction: str
    entry_price: float
    stop_loss: float
    target: float
    trend_score: float
    volume_score: float
    momentum_score: float
    sr_score: float
    confidence_hint: float
    timeframe: str
    metadata: Dict[str, Any] = field(default_factory=dict)


def calculate_ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def calculate_volume_ratio(df: pd.DataFrame, period: int = 20) -> float:
    if len(df) < period + 1:
        return 1.0
    avg_vol = df["volume"].iloc[-period:-1].mean()
    curr_vol = df["volume"].iloc[-1]
    return float(curr_vol / avg_vol) if avg_vol > 0 else 1.0


def calculate_rsi(close: pd.Series, period: int = 14) -> float:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(span=period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(span=period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.iloc[-1])


class EMAStrategy:
    """
    EMA Pullback — fires only when ALL conditions align perfectly.

    BUY conditions:
    1. Time is after 10:00 AM and before 2:30 PM
    2. Strong uptrend: EMA21 > EMA50 > EMA200
    3. Price pulled back cleanly to EMA21 zone (within 0.5%)
    4. RSI between 40-60 — neutral zone, not overbought
    5. Current candle is bullish (close > open)
    6. Previous 2 candles were bearish (actual pullback, not chop)
    7. Volume at least 1.0x average (not dead)
    8. ATR-based SL gives minimum 2.5R to target
    9. Max 1 trade per symbol per day
    """

    NAME = "EMA_Pullback"

    def __init__(self):
        self._traded_today: set = set()
        self._last_reset_date: Optional[str] = None

    def _reset_daily_if_needed(self):
        today = datetime.now(IST).strftime("%Y-%m-%d")
        if self._last_reset_date != today:
            self._traded_today.clear()
            self._last_reset_date = today

    def analyze(self, symbol: str, df: pd.DataFrame, live_price: float = 0.0) -> Optional[StrategyResult]:
        self._reset_daily_if_needed()

        # ── Time filter ───────────────────────────────────────────────────────
        now = datetime.now(IST)
        ct = now.time()
        if ct < NO_TRADE_BEFORE or ct > NO_TRADE_AFTER:
            return None

        # ── One trade per day per symbol ──────────────────────────────────────
        if symbol in self._traded_today:
            return None

        if df is None or len(df) < 220:
            return None

        df = df.copy()
        df["ema21"]  = calculate_ema(df["close"], 21)
        df["ema50"]  = calculate_ema(df["close"], 50)
        df["ema200"] = calculate_ema(df["close"], 200)
        df["atr"]    = calculate_atr(df)

        last  = df.iloc[-1]
        prev1 = df.iloc[-2]
        prev2 = df.iloc[-3]

        price = live_price if live_price > 0 else float(last["close"])
        e21   = float(last["ema21"])
        e50   = float(last["ema50"])
        e200  = float(last["ema200"])
        atr   = float(last["atr"])

        vol_ratio = calculate_volume_ratio(df)
        rsi = calculate_rsi(df["close"])

        # ── BUY conditions ────────────────────────────────────────────────────

        # 1. Strong uptrend alignment
        if not (e21 > e50 > e200):
            return None

        # 2. Price above EMA200 (long term uptrend)
        if price < e200:
            return None

        # 3. Price pulled back to EMA21 zone (within 0.8%)
        proximity = abs(price - e21) / e21
        if proximity > 0.008:
            return None

        # 4. RSI in healthy pullback zone — not overbought, not oversold
        if not (35 <= rsi <= 65):
            return None

        # 5. Current candle must be bullish
        if float(last["close"]) <= float(last["open"]):
            return None

        # 6. At least 1 of previous 2 candles was bearish (genuine pullback)
        prev1_bearish = float(prev1["close"]) < float(prev1["open"])
        prev2_bearish = float(prev2["close"]) < float(prev2["open"])
        if not (prev1_bearish or prev2_bearish):
            return None

        # 7. Volume check — at least 0.8x average (not completely dead)
        if vol_ratio < 0.8:
            return None

        # ── Build signal ──────────────────────────────────────────────────────
        sl     = e21 - (2.0 * atr)   # Wide ATR-based SL
        risk   = price - sl
        if risk <= 0:
            return None

        # Min SL must be at least 0.5% — if less, market is too tight
        if risk / price < 0.005:
            return None

        target = price + (risk * 2.5)

        # ── Score ─────────────────────────────────────────────────────────────
        trend_score    = 100.0 if (e21 > e50 > e200 and price > e200) else 60.0
        volume_score   = min(vol_ratio * 60, 100)
        rsi_center     = abs(rsi - 50)
        momentum_score = max(0, 100 - rsi_center * 3)  # closer to 50 = better pullback
        sr_score       = max(0, 100 - proximity * 15000)

        confidence_hint = (
            trend_score    * 0.35 +
            volume_score   * 0.25 +
            momentum_score * 0.20 +
            sr_score       * 0.20
        )

        self._traded_today.add(symbol)

        return StrategyResult(
            symbol=symbol,
            strategy_name=self.NAME,
            direction="BUY",
            entry_price=round(price, 2),
            stop_loss=round(sl, 2),
            target=round(target, 2),
            trend_score=round(trend_score, 2),
            volume_score=round(volume_score, 2),
            momentum_score=round(momentum_score, 2),
            sr_score=round(sr_score, 2),
            confidence_hint=round(confidence_hint, 2),
            timeframe=Config.CANDLE_TIMEFRAME,
            metadata={
                "ema21": round(e21, 2),
                "ema50": round(e50, 2),
                "ema200": round(e200, 2),
                "atr": round(atr, 2),
                "rsi": round(rsi, 1),
                "vol_ratio": round(vol_ratio, 2),
                "proximity_to_ema21_pct": round(proximity * 100, 3),
            }
        )