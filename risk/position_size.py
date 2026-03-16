"""
risk/position_size.py
Position sizing and risk management utilities.
Implements fixed fractional and ATR-based position sizing.
"""

from core.config import Config
from core.logger import get_logger

logger = get_logger("risk.position_size")


class PositionSizer:
    """
    Calculates appropriate position sizes based on risk management rules.

    Rules:
    1. Maximum capital per equity trade = Config.MAX_CAPITAL_PER_TRADE
    2. Maximum risk per trade = 2% of allocated capital
    3. Minimum risk/reward ratio = Config.RISK_REWARD_RATIO (1:2)
    4. Futures: 1 lot only
    """

    def __init__(self, total_capital: float = None):
        self.total_capital = total_capital or Config.MAX_CAPITAL_PER_TRADE * Config.MAX_OPEN_TRADES
        self.max_risk_per_trade_pct = 0.02   # 2%

    def calculate_equity_quantity(
        self,
        entry_price: float,
        stop_loss: float,
        capital: float = None,
    ) -> int:
        """
        Calculate equity position size.

        Args:
            entry_price: Entry price per share
            stop_loss:   Stop loss price
            capital:     Capital to allocate (defaults to MAX_CAPITAL_PER_TRADE)

        Returns:
            Number of shares
        """
        capital = capital or Config.MAX_CAPITAL_PER_TRADE
        if entry_price <= 0:
            return 0

        risk_per_share = abs(entry_price - stop_loss)

        # Capital-based limit
        qty_by_capital = int(capital / entry_price)

        # Risk-based limit (2% of capital as max loss)
        max_risk_amount = capital * self.max_risk_per_trade_pct
        if risk_per_share > 0:
            qty_by_risk = int(max_risk_amount / risk_per_share)
        else:
            qty_by_risk = qty_by_capital

        quantity = max(1, min(qty_by_capital, qty_by_risk))
        logger.debug(
            f"Position size: {quantity} shares | "
            f"Capital: ₹{capital:,.0f} | Risk/share: ₹{risk_per_share:.2f} | "
            f"Max risk: ₹{max_risk_amount:,.0f}"
        )
        return quantity

    def validate_risk_reward(
        self,
        entry: float,
        stop_loss: float,
        target: float,
    ) -> tuple:
        """
        Validate that a trade meets minimum risk/reward requirements.

        Returns:
            (is_valid: bool, rr_ratio: float)
        """
        risk = abs(entry - stop_loss)
        reward = abs(target - entry)
        if risk <= 0:
            return False, 0.0
        rr = reward / risk
        is_valid = rr >= Config.RISK_REWARD_RATIO
        return is_valid, round(rr, 2)

    def calculate_portfolio_heat(self, active_trades: list) -> float:
        """
        Calculate total portfolio heat (% of capital at risk).

        Args:
            active_trades: List of ActiveTrade objects

        Returns:
            Portfolio heat as percentage (0-100)
        """
        total_risk = sum(
            abs(t.entry_price - t.stop_loss) * t.quantity
            for t in active_trades
        )
        if self.total_capital <= 0:
            return 0.0
        return (total_risk / self.total_capital) * 100

    def can_add_trade(self, active_trades: list) -> bool:
        """Check if a new trade can be added based on risk limits."""
        if len(active_trades) >= Config.MAX_OPEN_TRADES:
            return False
        heat = self.calculate_portfolio_heat(active_trades)
        max_heat = self.max_risk_per_trade_pct * 100 * Config.MAX_OPEN_TRADES
        return heat < max_heat
