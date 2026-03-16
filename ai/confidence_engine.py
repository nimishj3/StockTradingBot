"""
ai/confidence_engine.py
Multi-factor confidence scoring engine.
Aggregates signals from multiple strategies into a single confidence score
and generates structured TradeSignal objects.
"""

from dataclasses import dataclass, field
from typing import List, Optional, Dict
from datetime import datetime

import pandas as pd
import pytz

from core.config import Config
from core.logger import get_logger
from strategies.ema_strategy import StrategyResult

logger = get_logger("ai.confidence_engine")
IST = pytz.timezone("Asia/Kolkata")


@dataclass
class TradeSignal:
    """
    Complete trade signal ready for Telegram notification and execution.
    """
    symbol: str
    strategy: str
    direction: str         # "BUY" or "SELL"
    entry: float
    stop_loss: float
    target: float
    confidence: float      # 0-100
    risk_reward: float
    quantity: int
    timestamp: datetime = field(default_factory=lambda: datetime.now(IST))
    timeframe: str = "5minute"

    # Score breakdown
    trend_score: float = 0.0
    volume_score: float = 0.0
    momentum_score: float = 0.0
    sr_score: float = 0.0

    # Raw metadata from strategy
    metadata: Dict = field(default_factory=dict)

    @property
    def risk_amount(self) -> float:
        """Risk per share in INR."""
        return abs(self.entry - self.stop_loss)

    @property
    def reward_amount(self) -> float:
        """Reward per share in INR."""
        return abs(self.target - self.entry)

    @property
    def max_loss(self) -> float:
        """Maximum loss for this trade in INR."""
        return self.risk_amount * self.quantity

    @property
    def max_profit(self) -> float:
        """Maximum profit for this trade in INR."""
        return self.reward_amount * self.quantity

    def to_telegram_message(self) -> str:
        """Format signal as a Telegram message."""
        direction_emoji = "📈" if self.direction == "BUY" else "📉"
        confidence_bar = "█" * int(self.confidence / 10) + "░" * (10 - int(self.confidence / 10))

        msg = (
            f"{'='*40}\n"
            f"🎯 *TRADE SETUP DETECTED*\n"
            f"{'='*40}\n\n"
            f"{direction_emoji} *{self.symbol}* | {self.direction}\n"
            f"📋 Strategy: `{self.strategy}`\n"
            f"⏱ Timeframe: `{self.timeframe}`\n\n"
            f"💰 *Trade Parameters:*\n"
            f"  Entry:      `₹{self.entry:.2f}`\n"
            f"  Stop Loss:  `₹{self.stop_loss:.2f}`\n"
            f"  Target:     `₹{self.target:.2f}`\n"
            f"  Quantity:   `{self.quantity} shares`\n\n"
            f"📊 *Risk/Reward:*\n"
            f"  R/R Ratio:  `1:{self.risk_reward:.1f}`\n"
            f"  Max Risk:   `₹{self.max_loss:,.0f}`\n"
            f"  Max Profit: `₹{self.max_profit:,.0f}`\n\n"
            f"🧠 *AI Confidence: {self.confidence:.1f}%*\n"
            f"`[{confidence_bar}]`\n\n"
            f"📈 Score Breakdown:\n"
            f"  Trend:      `{self.trend_score:.0f}/100`\n"
            f"  Volume:     `{self.volume_score:.0f}/100`\n"
            f"  Momentum:   `{self.momentum_score:.0f}/100`\n"
            f"  S/R Align:  `{self.sr_score:.0f}/100`\n\n"
            f"⏰ Signal Time: `{self.timestamp.strftime('%H:%M:%S IST')}`\n\n"
            f"{'─'*40}\n"
            f"✅ Reply: `EXECUTE {self.symbol}`\n"
            f"❌ Reply: `SKIP {self.symbol}`\n"
            f"{'─'*40}"
        )
        return msg


class ConfidenceEngine:
    """
    Multi-strategy confidence scoring engine.

    Scoring model (equal weighting across 4 factors):
    ┌─────────────────────────────────┬────────┐
    │ Factor                          │ Weight │
    ├─────────────────────────────────┼────────┤
    │ Trend Strength (EMA alignment)  │  25%   │
    │ Volume Confirmation             │  25%   │
    │ Momentum Strength (RSI/candle)  │  25%   │
    │ Support/Resistance Alignment    │  25%   │
    └─────────────────────────────────┴────────┘

    Multi-strategy bonus: If 2+ strategies agree, +5% bonus per agreement.
    """

    WEIGHTS = {
        "trend": 0.25,
        "volume": 0.25,
        "momentum": 0.25,
        "sr": 0.25,
    }

    MULTI_STRATEGY_BONUS = 5.0   # Per additional confirming strategy
    MIN_CONFIDENCE = Config.MIN_CONFIDENCE_SCORE

    def evaluate(
        self,
        symbol: str,
        strategy_results: List[StrategyResult],
        df: pd.DataFrame,
        live_price: float,
    ) -> Optional[TradeSignal]:
        """
        Evaluate strategy results and return a TradeSignal if confidence is high enough.

        Args:
            symbol:           Trading symbol
            strategy_results: List of StrategyResult from all strategies
            df:               Historical OHLCV DataFrame
            live_price:       Current price

        Returns:
            TradeSignal if confidence >= MIN_CONFIDENCE, else None
        """
        if not strategy_results:
            return None

        # Determine dominant direction (majority vote)
        buy_results = [r for r in strategy_results if r.direction == "BUY"]
        sell_results = [r for r in strategy_results if r.direction == "SELL"]

        if len(buy_results) >= len(sell_results):
            dominant_results = buy_results if buy_results else sell_results
            direction = "BUY"
        else:
            dominant_results = sell_results
            direction = "SELL"

        if not dominant_results:
            return None

        # Aggregate scores across confirming strategies
        avg_trend = sum(r.trend_score for r in dominant_results) / len(dominant_results)
        avg_volume = sum(r.volume_score for r in dominant_results) / len(dominant_results)
        avg_momentum = sum(r.momentum_score for r in dominant_results) / len(dominant_results)
        avg_sr = sum(r.sr_score for r in dominant_results) / len(dominant_results)

        base_confidence = (
            avg_trend * self.WEIGHTS["trend"] +
            avg_volume * self.WEIGHTS["volume"] +
            avg_momentum * self.WEIGHTS["momentum"] +
            avg_sr * self.WEIGHTS["sr"]
        )

        # Blend with strategy's own confidence_hint (contains MACD, proximity etc.)
        avg_hint = sum(r.confidence_hint for r in dominant_results) / len(dominant_results)
        # For single strategies, trust the strategy's own scoring more
        hint_weight = 0.7 if len(dominant_results) == 1 else 0.5
        blended = base_confidence * (1 - hint_weight) + avg_hint * hint_weight

        # Multi-strategy consensus bonus
        consensus_bonus = max(0, len(dominant_results) - 1) * self.MULTI_STRATEGY_BONUS
        confidence = min(blended + consensus_bonus, 100.0)

        logger.info(
            f"{symbol} | {direction} | Confidence: {confidence:.1f}% "
            f"(T:{avg_trend:.0f} V:{avg_volume:.0f} M:{avg_momentum:.0f} SR:{avg_sr:.0f})"
        )

        if confidence < self.MIN_CONFIDENCE:
            return None

        # Use the best result as primary signal parameters
        primary = max(dominant_results, key=lambda r: r.confidence_hint)

        # Calculate position size
        quantity = self._calculate_quantity(
            primary.entry_price,
            primary.stop_loss,
            Config.MAX_CAPITAL_PER_TRADE,
        )

        if quantity <= 0:
            logger.debug(f"Skipping {symbol}: calculated quantity is 0")
            return None

        # Validate risk/reward
        risk = abs(primary.entry_price - primary.stop_loss)
        reward = abs(primary.target - primary.entry_price)
        if risk <= 0:
            return None
        rr = reward / risk

        if rr < Config.RISK_REWARD_RATIO:
            logger.debug(f"{symbol}: R/R {rr:.1f} below minimum {Config.RISK_REWARD_RATIO}")
            return None

        # Determine best strategy name
        strategy_names = list({r.strategy_name for r in dominant_results})
        strategy_label = " + ".join(strategy_names)

        signal = TradeSignal(
            symbol=symbol,
            strategy=strategy_label,
            direction=direction,
            entry=primary.entry_price,
            stop_loss=primary.stop_loss,
            target=primary.target,
            confidence=round(confidence, 2),
            risk_reward=round(rr, 2),
            quantity=quantity,
            timeframe=primary.timeframe,
            trend_score=round(avg_trend, 2),
            volume_score=round(avg_volume, 2),
            momentum_score=round(avg_momentum, 2),
            sr_score=round(avg_sr, 2),
            metadata=primary.metadata or {},
        )

        return signal

    def _calculate_quantity(
        self,
        entry_price: float,
        stop_loss: float,
        max_capital: float,
    ) -> int:
        """
        Calculate position size based on capital and risk management.

        Uses fixed capital approach: quantity = max_capital / entry_price
        Subject to maximum risk constraint: quantity * risk_per_share <= 2% of capital

        Args:
            entry_price:  Entry price per share
            stop_loss:    Stop loss price
            max_capital:  Maximum capital to allocate (INR)

        Returns:
            Number of shares to buy/sell
        """
        if entry_price <= 0:
            return 0

        # Simple capital-based sizing
        quantity_by_capital = int(max_capital / entry_price)

        # Risk-based sizing (2% of capital as max risk)
        risk_per_share = abs(entry_price - stop_loss)
        if risk_per_share > 0:
            max_risk_capital = max_capital * 0.02   # Max 2% risk per trade
            quantity_by_risk = int(max_risk_capital / risk_per_share)
        else:
            quantity_by_risk = quantity_by_capital

        # Take the more conservative of the two
        quantity = min(quantity_by_capital, quantity_by_risk)
        return max(1, quantity)