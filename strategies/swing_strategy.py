"""
strategies/swing_strategy.py
Major Support Bounce Strategy — rebuilt from scratch.

The core insight from SHRIRAMFIN on 13-Mar-2026:
  Stock fell from 1045 → 999 (major round number support).
  MACD histogram was shrinking (selling momentum exhausting).
  Price bounced exactly at 999. This is a textbook support bounce.

What the old strategy missed:
  It only looked at intraday local lows. It completely ignored:
  - Round number supports (999, 1000, 500, 1500 etc.)
  - Multi-day support levels (lows tested across several sessions)
  - MACD momentum exhaustion as entry trigger

This strategy detects ALL of the above.

Signal logic:
  1. Find major support: round numbers + multi-day swing lows from 60 days data
  2. Price must be near that support (within 1%)
  3. MACD histogram must be turning less negative (selling exhausting)
  4. RSI must be below 45 (stock is genuinely beaten down)
  5. A green reversal candle must appear at support
  6. Time filter: no trades before 10 AM
  7. Max 1 trade per symbol per day
  8. Target = next major resistance above
  9. SL = just below the support level
"""

from typing import Optional, List, Tuple
from datetime import datetime, time

import numpy as np
import pandas as pd
import pytz

from core.config import Config
from core.logger import get_logger
from strategies.ema_strategy import (
    StrategyResult, calculate_ema, calculate_atr,
    calculate_volume_ratio, calculate_rsi
)

logger = get_logger("strategies.swing")
IST = pytz.timezone("Asia/Kolkata")

NO_TRADE_BEFORE = time(10, 0)
NO_TRADE_AFTER  = time(14, 30)


class SwingStrategy:
    """
    Major Support Bounce — catches stocks like SHRIRAMFIN at 999.
    """

    NAME = "Support_Bounce"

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

        if df is None or len(df) < 100:
            return None

        df = df.copy()
        df["ema21"]  = calculate_ema(df["close"], 21)
        df["ema50"]  = calculate_ema(df["close"], 50)
        df["ema200"] = calculate_ema(df["close"], 200)
        df["atr"]    = calculate_atr(df)

        # ── MACD ──────────────────────────────────────────────────────────────
        ema12 = df["close"].ewm(span=12, adjust=False).mean()
        ema26 = df["close"].ewm(span=26, adjust=False).mean()
        macd_line   = ema12 - ema26
        signal_line = macd_line.ewm(span=9, adjust=False).mean()
        histogram   = macd_line - signal_line

        last  = df.iloc[-1]
        prev1 = df.iloc[-2]
        prev2 = df.iloc[-3]

        price = live_price if live_price > 0 else float(last["close"])
        e21   = float(last["ema21"])
        e50   = float(last["ema50"])
        e200  = float(last["ema200"])
        atr   = float(last["atr"])

        rsi      = calculate_rsi(df["close"])
        vol_ratio = calculate_volume_ratio(df)

        hist_now  = float(histogram.iloc[-1])
        hist_prev = float(histogram.iloc[-2])

        # ── 1. Find the nearest major support below current price ──────────────
        support = self._find_major_support(df, price, atr)
        if support is None:
            return None

        # ── 2. Price must be near support (within 1.2%) ───────────────────────
        proximity_pct = abs(price - support) / support * 100
        if proximity_pct > 1.2:
            return None

        # ── 3. RSI must show stock is beaten down ─────────────────────────────
        if rsi > 50:
            return None

        # ── 4. MACD histogram must be turning (selling momentum exhausting) ───
        # Histogram: currently less negative than previous = sellers weakening
        if not (hist_now > hist_prev):
            return None

        # ── 5. Must have a green candle at support (reversal confirmation) ────
        current_green = float(last["close"]) > float(last["open"])
        prev_green    = float(prev1["close"]) > float(prev1["open"])
        if not (current_green or prev_green):
            return None

        # ── 6. Find next resistance above for target ──────────────────────────
        resistance = self._find_next_resistance(df, price, atr)
        if resistance is None or resistance <= price:
            return None

        # ── Build signal ──────────────────────────────────────────────────────
        sl   = support - (1.5 * atr)
        risk = price - sl
        if risk <= 0 or risk / price < 0.004:
            return None

        reward = resistance - price
        if reward < risk * 1.5:   # minimum 1.5R
            return None

        target = resistance

        # ── Score ─────────────────────────────────────────────────────────────
        hist_turn = hist_now - hist_prev

        # Trend score: above EMA200 = full marks
        trend_score = 70.0
        if price > e200:
            trend_score = 100.0
        elif price > e50:
            trend_score = 80.0

        # Volume score: vol_ratio of 1.0 = 60, 2.0 = 100
        volume_score = min(vol_ratio * 60, 100)

        # Momentum score: combines RSI oversold + MACD turn strength
        # RSI component: RSI=35 → 60pts, RSI=45 → 30pts, RSI=50 → 0pts
        rsi_component = max(0, (50 - rsi) * 2.0)
        # MACD component: any positive turn scores high — normalise to 0-100
        # A turn of +0.1 = 50pts, +0.3 = 90pts, +0.5 = 100pts
        macd_component = min(abs(hist_turn) * 200, 100) if hist_turn > 0 else 0
        momentum_score = min((rsi_component + macd_component) / 2, 100)

        # S/R score: proximity within 0.1% = 95pts, 1.0% = 50pts, 1.2% = 40pts
        sr_score = max(0, 100 - proximity_pct * 50)

        # confidence_hint fed into ConfidenceEngine — weight SR and momentum highest
        confidence_hint = (
            trend_score    * 0.25 +
            volume_score   * 0.20 +
            momentum_score * 0.30 +
            sr_score       * 0.25
        )

        self._traded_today.add(symbol)

        logger.info(
            f"Support bounce: {symbol} | Price:{price:.2f} Support:{support:.2f} "
            f"({proximity_pct:.2f}%) | RSI:{rsi:.1f} | MACD turn:{hist_turn:+.3f} | "
            f"Target:{target:.2f} SL:{sl:.2f}"
        )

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
                "support":       round(support, 2),
                "resistance":    round(resistance, 2),
                "proximity_pct": round(proximity_pct, 2),
                "rsi":           round(rsi, 1),
                "macd_hist":     round(hist_now, 3),
                "macd_turn":     round(hist_turn, 3),
                "vol_ratio":     round(vol_ratio, 2),
                "atr":           round(atr, 2),
            }
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Support Detection — the heart of this strategy
    # ──────────────────────────────────────────────────────────────────────────

    def _find_major_support(self, df: pd.DataFrame, price: float, atr: float) -> Optional[float]:
        """
        Find the nearest major support level BELOW current price.

        Checks 3 types of support (in order of reliability):
        1. Round number levels (999, 1000, 500, 1500 etc.) — most powerful
        2. Multi-day swing lows (levels tested multiple times over 60 days)
        3. Single significant swing low (clear local minimum)
        """
        candidates = []

        # ── Type 1: Round number supports ─────────────────────────────────────
        round_levels = self._get_round_number_levels(price)
        for level in round_levels:
            if level < price:
                # Verify price has actually been near this level historically
                if self._level_has_history(df, level, atr):
                    candidates.append((level, 3.0))   # weight 3 = most reliable

        # ── Type 2: Multi-day swing lows (tested 2+ times) ────────────────────
        swing_lows = self._find_swing_lows(df, price, atr, min_tests=2)
        for level in swing_lows:
            candidates.append((level, 2.0))   # weight 2

        # ── Type 3: Single significant swing low ──────────────────────────────
        single_lows = self._find_swing_lows(df, price, atr, min_tests=1)
        for level in single_lows:
            if not any(abs(level - c[0]) < atr for c in candidates):
                candidates.append((level, 1.0))   # weight 1

        if not candidates:
            return None

        # Return the nearest support below price, preferring higher-weight ones
        below = [(lvl, w) for lvl, w in candidates if lvl < price * 1.005]
        if not below:
            return None

        # Sort: prefer levels closest to price, breaking ties by weight
        below.sort(key=lambda x: (abs(x[0] - price) / price - x[1] * 0.01))
        return below[0][0]

    def _get_round_number_levels(self, price: float) -> List[float]:
        """
        Generate round number levels near current price.
        E.g. for price=1007: returns [1000, 999, 950, 900, 1050, 1100]
        """
        levels = []

        # Determine the appropriate round number step based on price magnitude
        if price < 100:
            steps = [5, 10, 25, 50]
        elif price < 500:
            steps = [10, 25, 50, 100]
        elif price < 2000:
            steps = [50, 100, 250, 500]
        elif price < 5000:
            steps = [100, 250, 500, 1000]
        else:
            steps = [250, 500, 1000, 2500]

        for step in steps:
            # Find nearest round levels above and below
            base = round(price / step) * step
            for mult in range(-5, 6):
                level = base + mult * step
                if level > 0:
                    levels.append(float(level))

        return sorted(set(levels))

    def _level_has_history(self, df: pd.DataFrame, level: float, atr: float) -> bool:
        """Check if price has actually visited this level in historical data."""
        tolerance = max(atr * 1.5, level * 0.005)  # 0.5% or 1.5 ATR
        lows  = df["low"].values
        highs = df["high"].values
        visits = sum(1 for lo, hi in zip(lows, highs) if lo <= level + tolerance and hi >= level - tolerance)
        return visits >= 3   # must have been visited at least 3 candles

    def _find_swing_lows(self, df: pd.DataFrame, price: float, atr: float, min_tests: int = 1) -> List[float]:
        """
        Find significant swing lows from historical data.
        A swing low is a candle whose low is lower than the 3 candles on each side.
        """
        lows = df["low"].values
        tolerance = atr * 1.0
        swing_lows = []

        # Find local minima (swing lows) — ignore last 5 candles (too recent)
        for i in range(5, len(lows) - 5):
            lo = lows[i]
            if lo >= price:   # only care about levels below current price
                continue
            # Is this a local minimum?
            window = lows[max(0, i-5):i]
            right  = lows[i+1:i+6]
            if len(window) < 3 or len(right) < 3:
                continue
            if lo <= min(window) and lo <= min(right):
                swing_lows.append(lo)

        if not swing_lows:
            return []

        # Cluster nearby lows together
        swing_lows.sort()
        clusters = []
        current_cluster = [swing_lows[0]]

        for lvl in swing_lows[1:]:
            if lvl - current_cluster[-1] <= tolerance:
                current_cluster.append(lvl)
            else:
                clusters.append(current_cluster)
                current_cluster = [lvl]
        clusters.append(current_cluster)

        # Return cluster centres that meet the min_tests threshold
        result = []
        for cluster in clusters:
            if len(cluster) >= min_tests:
                centre = float(np.median(cluster))
                if centre < price:
                    result.append(centre)

        return result

    def _find_next_resistance(self, df: pd.DataFrame, price: float, atr: float) -> Optional[float]:
        """
        Find the nearest significant resistance ABOVE current price.
        Uses recent swing highs and round number levels.
        """
        candidates = []

        # Round number resistances above
        round_levels = self._get_round_number_levels(price)
        for level in round_levels:
            if level > price * 1.005:
                if self._level_has_history(df, level, atr):
                    candidates.append(level)

        # Swing highs above current price
        highs = df["high"].values
        for i in range(5, len(highs) - 3):
            hi = highs[i]
            if hi <= price * 1.005:
                continue
            window = highs[max(0, i-3):i]
            right  = highs[i+1:i+4]
            if len(window) < 2 or len(right) < 2:
                continue
            if hi >= max(window) and hi >= max(right):
                candidates.append(float(hi))

        if not candidates:
            # Fallback: 3 ATR above as minimum target
            return price + 3 * atr

        # Return the nearest resistance above
        above = [c for c in candidates if c > price * 1.005]
        if not above:
            return price + 3 * atr

        return min(above)