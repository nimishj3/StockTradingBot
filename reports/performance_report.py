"""
reports/performance_report.py
Generates comprehensive performance analytics and reports.
"""

from typing import List, Dict, Tuple
from datetime import datetime, timedelta

from core.config import Config
from core.logger import get_logger
from reports.trade_logger import TradeLogger

logger = get_logger("reports.performance")


class PerformanceReport:
    """
    Calculates and formats trading performance metrics.
    """

    def __init__(self):
        self.trade_logger = TradeLogger()

    def generate_daily_report(self) -> str:
        """Generate end-of-day performance report."""
        trades = self._get_today_trades()
        if not trades:
            return "📊 No trades recorded today."
        return self._format_report(trades, "Daily Performance Report")

    def generate_monthly_report(self) -> str:
        """Generate monthly performance report."""
        trades = self.trade_logger.get_all_trades()
        if not trades:
            return "📊 No trades found."
        return self._format_report(trades, "Monthly Performance Report")

    def generate_strategy_breakdown(self) -> str:
        """Break down performance by strategy."""
        trades = self.trade_logger.get_all_trades()
        closed = [t for t in trades if t.get("status") == "CLOSED"]
        if not closed:
            return "No closed trades to analyze."

        by_strategy: Dict[str, List[float]] = {}
        for trade in closed:
            strat = trade.get("strategy", "Unknown")
            pnl = float(trade.get("pnl", 0))
            if strat not in by_strategy:
                by_strategy[strat] = []
            by_strategy[strat].append(pnl)

        lines = ["📈 *Strategy Performance Breakdown*\n"]
        for strat, pnls in by_strategy.items():
            total_pnl = sum(pnls)
            wins = len([p for p in pnls if p > 0])
            total = len(pnls)
            win_rate = (wins / total * 100) if total > 0 else 0
            lines.append(
                f"• *{strat}*\n"
                f"  Trades: {total} | Win Rate: {win_rate:.0f}% | "
                f"P&L: ₹{total_pnl:+,.0f}"
            )

        return "\n".join(lines)

    def _get_today_trades(self) -> List[dict]:
        """Filter trades for today only."""
        today = datetime.now().strftime("%Y-%m-%d")
        all_trades = self.trade_logger.get_all_trades()
        return [t for t in all_trades if t.get("date") == today]

    def _format_report(self, trades: List[dict], title: str) -> str:
        """Format trade list into a performance report string."""
        closed = [t for t in trades if t.get("status") == "CLOSED"]

        if not closed:
            return f"📊 *{title}*\n\nNo closed trades found."

        total_trades = len(closed)
        pnls = [float(t.get("pnl", 0)) for t in closed]
        total_pnl = sum(pnls)
        wins = len([p for p in pnls if p > 0])
        losses = len([p for p in pnls if p < 0])
        win_rate = (wins / total_trades * 100) if total_trades > 0 else 0

        best_trade = max(pnls) if pnls else 0
        worst_trade = min(pnls) if pnls else 0
        avg_win = sum(p for p in pnls if p > 0) / wins if wins > 0 else 0
        avg_loss = sum(p for p in pnls if p < 0) / losses if losses > 0 else 0
        expectancy = (win_rate / 100 * avg_win) + ((1 - win_rate / 100) * avg_loss)

        pnl_emoji = "🟢" if total_pnl >= 0 else "🔴"

        report = (
            f"📊 *{title}*\n"
            f"{'─'*35}\n\n"
            f"{pnl_emoji} *Total P&L: ₹{total_pnl:+,.2f}*\n\n"
            f"📈 Total Trades: `{total_trades}`\n"
            f"✅ Wins: `{wins}` | ❌ Losses: `{losses}`\n"
            f"🎯 Win Rate: `{win_rate:.1f}%`\n\n"
            f"💰 Best Trade: `₹{best_trade:+,.2f}`\n"
            f"💸 Worst Trade: `₹{worst_trade:+,.2f}`\n"
            f"📊 Avg Win: `₹{avg_win:+,.2f}`\n"
            f"📉 Avg Loss: `₹{avg_loss:+,.2f}`\n"
            f"🔢 Expectancy: `₹{expectancy:+,.2f}`\n\n"
            f"Generated: `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`"
        )
        return report
