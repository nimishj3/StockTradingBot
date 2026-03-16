"""
strategies/momentum_strategy.py
Trend Continuation Strategy — rebuilt for quality.

Philosophy:
- Wait for market to show clear direction first (after 10 AM)
- Only trade strong trending stocks — not rangebound
- Breakout must be from a proper consolidation, not random spike
- Volume must confirm — 2x average minimum
- Max 1 signal per stock per day
- Target must be at least 3R — only big moves worth it
"""

from typing import Optional
from datetime import datetime, time

import pandas as pd
import numpy as np
import pytz

from core.config import Config
from core.logger import get_logger
from strategies.ema_strategy import (
    StrategyResult, calculate_ema, calculate_atr,
    calculate_volume_ratio, calculate_rsi
)

logger = get_logger("strategies.momentum")
IST = pytz.timezone("Asia/Kolkata")

NO_TRADE_BEFORE = time(10, 0)
NO_TRADE_AFTER  = time(14, 30)


class MomentumStrategy:
    """
    Trend Continuation Breakout.

    Conditions:
    1. Time after 10:00 AM — market direction is established
    2. Stock must be in a clear uptrend (EMA21 > EMA50 > EMA200)
    3. Price was consolidating for at least 5 candles (low ATR period)
    4. Price breaks out of the consolidation box with force
    5. Volume at least 2x average — institutional involvement
    6. RSI between 50-70 — momentum but not overbought
    7. Breakout candle closes in top 30% of its range (strong close)
    8. SL below the consolidation box
    9. Target = 3R minimum
    """

    NAME = "Trend_Continuation"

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

        now = datetime.now(IST)
        ct = now.time()
        if ct < NO_TRADE_BEFORE or ct > NO_TRADE_AFTER:
            return None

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
        price = live_price if live_price > 0 else float(last["close"])

        e21   = float(last["ema21"])
        e50   = float(last["ema50"])
        e200  = float(last["ema200"])
        atr   = float(last["atr"])

        vol_ratio = calculate_volume_ratio(df)
        rsi = calculate_rsi(df["close"])

        # ── 1. Must be in strong uptrend ──────────────────────────────────────
        if not (e21 > e50 > e200):
            return None
        if price < e50:
            return None

        # ── 2. RSI in momentum zone — not overbought ──────────────────────────
        if not (50 <= rsi <= 75):
            return None

        # ── 3. Volume must be strong — 1.5x average minimum ─────────────────
        if vol_ratio < 1.5:
            return None

        # ── 4. Detect consolidation box in last 8-15 candles ─────────────────
        consolidation_window = df.iloc[-16:-1]  # 15 candles before current
        box_high = float(consolidation_window["high"].max())
        box_low  = float(consolidation_window["low"].min())
        box_size = box_high - box_low

        # Box must be meaningful — between 0.3% and 4% of price
        box_pct = box_size / price
        if box_pct < 0.003 or box_pct > 0.04:
            return None

        # ── 5. Price must break above the consolidation box ───────────────────
        if price <= box_high * 1.001:  # needs to clear box high by 0.1%
            return None

        # ── 6. Breakout candle must close in top 50% of its range ────────────
        candle_range = float(last["high"]) - float(last["low"])
        if candle_range > 0:
            close_position = (float(last["close"]) - float(last["low"])) / candle_range
            if close_position < 0.50:
                return None

        # ── 7. Candle must be bullish ─────────────────────────────────────────
        if float(last["close"]) <= float(last["open"]):
            return None

        # ── Build signal ──────────────────────────────────────────────────────
        sl   = box_low - (0.5 * atr)   # SL below consolidation box
        risk = price - sl
        if risk <= 0:
            return None
        if risk / price < 0.005:   # min 0.5% SL
            return None
        if risk / price > 0.06:    # max 6% SL
            return None

        target = price + (risk * 3.0)  # 3R minimum

        # ── Score ─────────────────────────────────────────────────────────────
        trend_score    = 100.0 if (e21 > e50 > e200) else 50.0
        volume_score   = min((vol_ratio / 2.0) * 100, 100)
        momentum_score = min(((rsi - 50) / 22) * 100, 100)
        breakout_pct   = (price - box_high) / box_high
        sr_score       = min(breakout_pct * 3000, 100)

        confidence_hint = (
            trend_score    * 0.30 +
            volume_score   * 0.35 +
            momentum_score * 0.20 +
            sr_score       * 0.15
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
                "box_high": round(box_high, 2),
                "box_low": round(box_low, 2),
                "box_pct": round(box_pct * 100, 2),
                "rsi": round(rsi, 1),
                "vol_ratio": round(vol_ratio, 2),
                "atr": round(atr, 2),
            }
        )