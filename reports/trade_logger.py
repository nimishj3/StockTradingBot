import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
import pytz

from core.config import Config
from core.logger import get_logger

logger = get_logger("reports.trade_logger")
IST = pytz.timezone("Asia/Kolkata")

try:
    import openpyxl
    from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False
    logger.warning("openpyxl not installed. Run: pip install openpyxl")

# ── Colors ─────────────────────────────────────────────────────────────────────
HDR_BG     = "1F4E79"
HDR_FG     = "FFFFFF"
WIN_BG     = "C6EFCE"
LOSS_BG    = "FFC7CE"
PENDING_BG = "FFEB9C"
ALT_BG     = "EBF5FB"
SUMMARY_BG = "D6EAF8"


def _fill(hex_color):
    return PatternFill("solid", fgColor=hex_color)

def _header_font():
    return Font(bold=True, color=HDR_FG, size=11)

def _bold(color="000000"):
    return Font(bold=True, color=color, size=10)

def _center():
    return Alignment(horizontal="center", vertical="center")

def _thin_border():
    s = Side(style="thin", color="AAAAAA")
    return Border(left=s, right=s, top=s, bottom=s)


class TradeLogger:

    SIGNAL_COLS = [
        "Date", "Time", "Symbol", "Direction", "Strategy",
        "Entry ₹", "Stop Loss ₹", "Target ₹", "Qty",
        "Confidence %", "R:R", "Timeframe",
        "Outcome", "Exit Price ₹", "P&L ₹", "Logged At"
    ]

    TRADE_COLS = [
        "Date", "Time", "Symbol", "Direction", "Strategy",
        "Entry ₹", "Exit ₹", "Stop Loss ₹", "Target ₹", "Qty",
        "P&L ₹", "Result", "Confidence %", "R:R",
        "Order ID", "Timeframe", "Mode"
    ]

    def __init__(self):
        self._lock = threading.Lock()
        self.reports_dir = Config.REPORTS_DIR
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self._xlsx_path = self.reports_dir / \
            f"trades_{datetime.now().strftime('%Y_%m')}.xlsx"
        self._signal_row_map: dict = {}

        if HAS_OPENPYXL:
            self._ensure_workbook()

    # ──────────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────────

    def log_signal(self, signal) -> bool:
        """Write a new signal row to 'All Signals' sheet with PENDING outcome."""
        if not HAS_OPENPYXL:
            return False
        try:
            with self._lock:
                wb = openpyxl.load_workbook(self._xlsx_path)
                try:
                    ws = wb["All Signals"]
                    now = datetime.now(IST)
                    row = [
                        now.strftime("%Y-%m-%d"),
                        now.strftime("%H:%M:%S"),
                        signal.symbol,
                        signal.direction,
                        signal.strategy,
                        round(signal.entry, 2),
                        round(signal.stop_loss, 2),
                        round(signal.target, 2),
                        signal.quantity,
                        round(signal.confidence, 1),
                        round(signal.risk_reward, 2),
                        signal.timeframe,
                        "PENDING",
                        "",
                        "",
                        now.strftime("%Y-%m-%d %H:%M:%S"),
                    ]
                    next_row = ws.max_row + 1
                    for col, val in enumerate(row, start=1):
                        cell = ws.cell(row=next_row, column=col, value=val)
                        cell.alignment = _center()
                        cell.border = _thin_border()
                        if next_row % 2 == 0:
                            cell.fill = _fill(ALT_BG)

                    ws.cell(row=next_row, column=13).fill = _fill(PENDING_BG)
                    ws.cell(row=next_row, column=13).font = _bold()
                    self._signal_row_map[signal.symbol] = next_row
                    self._refresh_summary(wb)
                    self._safe_save(wb)
                finally:
                    wb.close()  # always close

            logger.info(f"Signal logged: {signal.symbol}")
            return True
        except Exception as e:
            logger.error(f"Failed to log signal: {e}")
            return False

    def update_signal_outcome(self, symbol: str, outcome: str,
                               exit_price: float, total_pnl: float) -> bool:
        """Update Outcome, Exit Price and P&L for a signal when target/SL hits."""
        if not HAS_OPENPYXL:
            return False
        try:
            with self._lock:
                wb = openpyxl.load_workbook(self._xlsx_path)
                try:
                    ws = wb["All Signals"]

                    row_num = self._signal_row_map.get(symbol)
                    if not row_num:
                        for r in range(ws.max_row, 1, -1):
                            if (ws.cell(r, 3).value == symbol and
                                    ws.cell(r, 13).value == "PENDING"):
                                row_num = r
                                break

                    if not row_num:
                        logger.warning(f"No pending row found for {symbol}")
                        return False

                    outcome_cell = ws.cell(row=row_num, column=13)
                    outcome_cell.value = outcome
                    outcome_cell.font = _bold()
                    outcome_cell.fill = _fill(WIN_BG if outcome == "TARGET" else LOSS_BG)

                    ws.cell(row=row_num, column=14).value = round(exit_price, 2)
                    ws.cell(row=row_num, column=14).alignment = _center()

                    pnl_cell = ws.cell(row=row_num, column=15)
                    pnl_cell.value = round(total_pnl, 2)
                    pnl_cell.alignment = _center()
                    pnl_cell.font = Font(
                        bold=True,
                        color="375623" if total_pnl >= 0 else "9C0006",
                        size=10
                    )

                    self._refresh_summary(wb)
                    self._safe_save(wb)
                finally:
                    wb.close()  # always close

            logger.info(f"Outcome updated: {symbol} → {outcome} ₹{total_pnl:+,.0f}")
            return True
        except Exception as e:
            logger.error(f"Failed to update outcome for {symbol}: {e}")
            return False

    def log_executed_trade(self, trade) -> bool:
        """Write a closed executed trade to 'Executed Trades' sheet."""
        if not HAS_OPENPYXL:
            return False
        try:
            with self._lock:
                wb = openpyxl.load_workbook(self._xlsx_path)
                try:
                    ws = wb["Executed Trades"]
                    result = "WIN" if trade.pnl >= 0 else "LOSS"
                    row = [
                        trade.open_time.strftime("%Y-%m-%d"),
                        trade.open_time.strftime("%H:%M:%S"),
                        trade.symbol,
                        trade.direction,
                        trade.signal.strategy if trade.signal else "Unknown",
                        round(trade.entry_price, 2),
                        round(trade.exit_price, 2) if trade.exit_price else "",
                        round(trade.stop_loss, 2),
                        round(trade.target, 2),
                        trade.quantity,
                        round(trade.pnl, 2),
                        result,
                        round(trade.signal.confidence, 1) if trade.signal else 0,
                        round(trade.signal.risk_reward, 2) if trade.signal else 0,
                        trade.order_id,
                        trade.signal.timeframe if trade.signal else "",
                        Config.TRADING_MODE,
                    ]
                    next_row = ws.max_row + 1
                    row_color = WIN_BG if trade.pnl >= 0 else LOSS_BG
                    for col, val in enumerate(row, start=1):
                        cell = ws.cell(row=next_row, column=col, value=val)
                        cell.alignment = _center()
                        cell.border = _thin_border()
                        cell.fill = _fill(row_color)

                    ws.cell(row=next_row, column=11).font = Font(
                        bold=True,
                        color="375623" if trade.pnl >= 0 else "9C0006",
                        size=10
                    )
                    self._refresh_summary(wb)
                    self._safe_save(wb)
                finally:
                    wb.close()  # always close

            logger.info(f"Executed trade logged: {trade.symbol} ₹{trade.pnl:+,.2f}")
            return True
        except Exception as e:
            logger.error(f"Failed to log executed trade: {e}")
            return False

    def get_all_trades(self) -> list:
        """Return all rows from Executed Trades sheet as list of dicts."""
        if not HAS_OPENPYXL or not self._xlsx_path.exists():
            return []
        wb = None
        try:
            wb = openpyxl.load_workbook(self._xlsx_path, read_only=True)
            ws = wb["Executed Trades"]
            rows = list(ws.iter_rows(min_row=2, values_only=True))
            return [
                dict(zip(self.TRADE_COLS, row))
                for row in rows if any(v is not None for v in row)
            ]
        except Exception as e:
            logger.error(f"Failed to read trades: {e}")
            return []
        finally:
            if wb:
                wb.close()  # always close even on error

    # ──────────────────────────────────────────────────────────────────────────
    # Workbook Setup
    # ──────────────────────────────────────────────────────────────────────────

    def _ensure_workbook(self):
        """Create the Excel file with all 3 sheets if it doesn't exist or is corrupt."""
        if self._xlsx_path.exists():
            # Verify file is readable — if corrupt, back it up and recreate
            try:
                wb = openpyxl.load_workbook(self._xlsx_path)
                wb.close()
                return  # file is fine
            except Exception as e:
                logger.warning(f"Existing workbook is corrupt ({e}). Recreating...")
                backup = self._xlsx_path.with_suffix(".corrupt.xlsx")
                shutil.copy2(self._xlsx_path, backup)
                logger.info(f"Corrupt file backed up to {backup}")
                self._xlsx_path.unlink()

        try:
            wb = openpyxl.Workbook()
            wb.remove(wb.active)  # remove default empty sheet

            # Sheet 1: All Signals
            ws1 = wb.create_sheet("All Signals")
            self._write_header(ws1, self.SIGNAL_COLS)
            self._set_col_widths(ws1, [12, 10, 12, 10, 22, 10, 12, 10, 6,
                                        13, 6, 12, 10, 13, 10, 20])

            # Sheet 2: Executed Trades
            ws2 = wb.create_sheet("Executed Trades")
            self._write_header(ws2, self.TRADE_COLS)
            self._set_col_widths(ws2, [12, 10, 12, 10, 22, 10, 10, 12, 10,
                                        6, 10, 8, 13, 6, 20, 12, 8])

            # Sheet 3: Summary
            ws3 = wb.create_sheet("Summary")
            self._build_summary_shell(ws3)

            self._safe_save(wb)
            wb.close()
            logger.info(f"Excel workbook created: {self._xlsx_path}")
        except Exception as e:
            logger.error(f"Failed to create workbook: {e}")

    def _write_header(self, ws, columns: list):
        for col, name in enumerate(columns, start=1):
            cell = ws.cell(row=1, column=col, value=name)
            cell.fill = _fill(HDR_BG)
            cell.font = _header_font()
            cell.alignment = _center()
            cell.border = _thin_border()
        ws.row_dimensions[1].height = 20
        ws.freeze_panes = "A2"

    def _set_col_widths(self, ws, widths: list):
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w

    def _build_summary_shell(self, ws):
        ws.column_dimensions["A"].width = 28
        ws.column_dimensions["B"].width = 18

        sections = [
            ("ALL SIGNALS PERFORMANCE", 1),
            ("EXECUTED TRADES PERFORMANCE", 11),
        ]
        labels = [
            "Total Signals / Trades",
            "Targets Hit / Wins",
            "Stop Losses Hit / Losses",
            "Pending",
            "Win Rate %",
            "Total P&L ₹",
            "Avg P&L per Trade ₹",
            "Best Trade ₹",
        ]
        for title, start_row in sections:
            title_cell = ws.cell(row=start_row, column=1, value=title)
            title_cell.fill = _fill(HDR_BG)
            title_cell.font = _header_font()
            title_cell.alignment = _center()
            ws.merge_cells(
                start_row=start_row, start_column=1,
                end_row=start_row, end_column=2
            )
            for i, label in enumerate(labels):
                r = start_row + 1 + i
                lbl = ws.cell(row=r, column=1, value=label)
                lbl.fill = _fill(SUMMARY_BG)
                lbl.font = _bold()
                lbl.alignment = _center()
                lbl.border = _thin_border()
                val = ws.cell(row=r, column=2, value="-")
                val.alignment = _center()
                val.border = _thin_border()

    # ──────────────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────────────

    def _safe_save(self, wb):
        """
        Save workbook atomically via a temp file.
        Prevents corruption if the process crashes mid-write.
        """
        tmp_path = self._xlsx_path.with_suffix(".tmp.xlsx")
        wb.save(tmp_path)
        shutil.move(str(tmp_path), str(self._xlsx_path))

    def _refresh_summary(self, wb):
        """Recalculate and update all Summary sheet values."""
        try:
            ws_sig = wb["All Signals"]
            ws_trd = wb["Executed Trades"]
            ws_sum = wb["Summary"]

            # All Signals stats
            sig_rows = [
                r for r in ws_sig.iter_rows(min_row=2, values_only=True)
                if r[0] is not None
            ]
            total_sig    = len(sig_rows)
            targets_hit  = sum(1 for r in sig_rows if r[12] == "TARGET")
            sl_hit       = sum(1 for r in sig_rows if r[12] == "SL")
            pending      = sum(1 for r in sig_rows if r[12] == "PENDING")
            sig_pnls     = [r[14] for r in sig_rows if isinstance(r[14], (int, float))]
            sig_total    = round(sum(sig_pnls), 2)
            sig_wr       = round(targets_hit / total_sig * 100, 1) if total_sig else 0
            sig_avg      = round(sig_total / len(sig_pnls), 2) if sig_pnls else 0
            sig_best     = round(max(sig_pnls), 2) if sig_pnls else 0

            for i, val in enumerate(
                [total_sig, targets_hit, sl_hit, pending, sig_wr, sig_total, sig_avg, sig_best]
            ):
                cell = ws_sum.cell(row=2 + i, column=2, value=val)
                cell.alignment = _center()
                cell.border = _thin_border()
                if i == 4:
                    cell.font = Font(bold=True, size=10,
                                     color="375623" if sig_wr >= 50 else "9C0006")
                if i == 5:
                    cell.font = Font(bold=True, size=10,
                                     color="375623" if sig_total >= 0 else "9C0006")

            # Executed Trades stats
            trd_rows = [
                r for r in ws_trd.iter_rows(min_row=2, values_only=True)
                if r[0] is not None
            ]
            total_trd  = len(trd_rows)
            trd_wins   = sum(1 for r in trd_rows if r[11] == "WIN")
            trd_losses = sum(1 for r in trd_rows if r[11] == "LOSS")
            trd_pend   = total_trd - trd_wins - trd_losses
            trd_pnls   = [r[10] for r in trd_rows if isinstance(r[10], (int, float))]
            trd_total  = round(sum(trd_pnls), 2)
            trd_wr     = round(trd_wins / total_trd * 100, 1) if total_trd else 0
            trd_avg    = round(trd_total / len(trd_pnls), 2) if trd_pnls else 0
            trd_best   = round(max(trd_pnls), 2) if trd_pnls else 0

            for i, val in enumerate(
                [total_trd, trd_wins, trd_losses, trd_pend, trd_wr, trd_total, trd_avg, trd_best]
            ):
                cell = ws_sum.cell(row=12 + i, column=2, value=val)
                cell.alignment = _center()
                cell.border = _thin_border()
                if i == 4:
                    cell.font = Font(bold=True, size=10,
                                     color="375623" if trd_wr >= 50 else "9C0006")
                if i == 5:
                    cell.font = Font(bold=True, size=10,
                                     color="375623" if trd_total >= 0 else "9C0006")

        except Exception as e:
            logger.debug(f"Summary refresh error (non-critical): {e}")
