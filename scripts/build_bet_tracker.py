#!/usr/bin/env python3
"""Build Bet_Tracker.xlsx: a formula-driven multi-sport unit bet tracker.

Each sport tab separates Straight Bets (primary, rows 8-107) and Parlays/SGPs
(secondary, rows 112-161), and feeds a combined Dashboard tab.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "Bet_Tracker.xlsx"
DEFAULT_ENTRIES = ROOT / "data" / "bet_tracker_entries.json"
DEFAULT_SPORTS = ("NBA", "NFL", "Other_Sport")

STRAIGHT_START = 8
STRAIGHT_END = 107
PARLAY_START = 112
PARLAY_END = 161

# Styling palette matching CourtSide / Fieldbook
FOREST_DARK = "182E23"
FOREST_MID = "21573E"
SLATE_PURPLE = "3D3A52"
SLATE_LIGHT = "ECEAF3"
PAPER_BG = "F5F5EF"
SOFT_GREEN = "E6F2EA"
SOFT_BLUE = "E7F0FA"
TOTAL_BG = "E8EDDF"
BORDER_HEX = "C9D1C4"
POS_FILL = PatternFill("solid", fgColor="DCF2E4")
POS_FONT = Font(name="Calibri", size=11, bold=True, color="115C38")
NEG_FILL = PatternFill("solid", fgColor="FADEDB")
NEG_FONT = Font(name="Calibri", size=11, bold=True, color="962D22")

THIN_SIDE = Side(style="thin", color=BORDER_HEX)
MED_BOTTOM = Side(style="medium", color=FOREST_DARK)
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
TOTAL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=MED_BOTTOM)

FONT_BANNER = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
FONT_SUBBANNER = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
FONT_HEADER = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
FONT_KPI_LABEL = Font(name="Calibri", size=9, bold=True, color="4F5B53")
FONT_KPI_VAL = Font(name="Calibri", size=12, bold=True, color="172B22")
FONT_BODY = Font(name="Calibri", size=11, color="172B22")
FONT_FORMULA = Font(name="Calibri", size=11, bold=True, color="172B22")
FONT_TOTAL = Font(name="Calibri", size=11, bold=True, color="172B22")
FONT_MUTED = Font(name="Calibri", size=10, italic=True, color="5A655D")

FILL_BANNER = PatternFill("solid", fgColor=FOREST_DARK)
FILL_STRAIGHT_HDR = PatternFill("solid", fgColor=FOREST_MID)
FILL_PARLAY_HDR = PatternFill("solid", fgColor=SLATE_PURPLE)
FILL_KPI_BG = PatternFill("solid", fgColor=PAPER_BG)
FILL_INPUT = PatternFill("solid", fgColor=SOFT_BLUE)
FILL_ZEBRA = PatternFill("solid", fgColor="FAFBF7")
FILL_WHITE = PatternFill("solid", fgColor="FFFFFF")
FILL_TOTAL = PatternFill("solid", fgColor=TOTAL_BG)

ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")

FMT_UNITS = '0.00"u"'
FMT_PCT = "0.0%"
FMT_ODDS = "+#,##0;-#,##0;0"
FMT_CURRENCY = "$#,##0.00;($#,##0.00);$0.00"
FMT_CLV = "+0.0;-0.0;0.0"
FMT_INT = "#,##0"


def _apply_pos_neg_cf(ws, cell_range):
    ws.conditional_formatting.add(
        cell_range,
        CellIsRule(operator="greaterThan", formula=["0"], fill=POS_FILL, font=POS_FONT),
    )
    ws.conditional_formatting.add(
        cell_range,
        CellIsRule(operator="lessThan", formula=["0"], fill=NEG_FILL, font=NEG_FONT),
    )


def _implied_prob_expr(col_ref):
    return f"IF({col_ref}>0,100/({col_ref}+100),ABS({col_ref})/(ABS({col_ref})+100))"


def _net_units_formula(odds_cell, units_cell, result_cell):
    win_expr = f"IF({odds_cell}>0,{units_cell}*({odds_cell}/100),{units_cell}*(100/ABS({odds_cell})))"
    return (
        f'=IF(OR({odds_cell}="",{units_cell}="",{result_cell}="",{result_cell}="Pending"),"",'
        f'IF({result_cell}="Win",{win_expr},IF({result_cell}="Loss",-{units_cell},0)))'
    )


def _style_banner(ws, cell_range, text, fill, font=FONT_BANNER, height=28):
    ws.merge_cells(cell_range)
    top_left = cell_range.split(":")[0]
    cell = ws[top_left]
    cell.value = text
    cell.fill = fill
    cell.font = font
    cell.alignment = ALIGN_LEFT
    row_num = int("".join(ch for ch in top_left if ch.isdigit()))
    ws.row_dimensions[row_num].height = height


def _add_dropdown(ws, formula_list, cell_range, title):
    dv = DataValidation(type="list", formula1=f'"{formula_list}"', allow_blank=True)
    dv.promptTitle = title
    dv.prompt = f"Choose one: {formula_list}"
    dv.showInputMessage = False
    dv.showErrorMessage = True
    ws.add_data_validation(dv)
    dv.add(cell_range)


def _parse_date(val):
    if isinstance(val, str) and len(val) == 10:
        try:
            return date.fromisoformat(val)
        except ValueError:
            return val
    return val


def _populate_entries(ws, entries):
    if not entries:
        return
    straight_rows = entries.get("straight") or []
    for idx, row in enumerate(straight_rows[: STRAIGHT_END - STRAIGHT_START + 1]):
        r = STRAIGHT_START + idx
        mapping = {
            "A": _parse_date(row.get("date")),
            "B": row.get("game"),
            "C": row.get("bet_type"),
            "D": row.get("pick"),
            "E": row.get("book"),
            "F": row.get("odds"),
            "G": row.get("units"),
            "H": row.get("model_prob"),
            "I": row.get("close_odds"),
            "J": row.get("result", "Pending"),
            "N": row.get("notes"),
        }
        for col, val in mapping.items():
            if val is not None and val != "":
                ws[f"{col}{r}"].value = val

    parlay_rows = entries.get("parlays") or []
    for idx, row in enumerate(parlay_rows[: PARLAY_END - PARLAY_START + 1]):
        r = PARLAY_START + idx
        mapping = {
            "A": _parse_date(row.get("date")),
            "B": row.get("game"),
            "C": row.get("legs"),
            "D": row.get("summary"),
            "E": row.get("book"),
            "F": row.get("odds"),
            "G": row.get("units"),
            "H": row.get("result", "Pending"),
            "K": row.get("notes"),
        }
        for col, val in mapping.items():
            if val is not None and val != "":
                ws[f"{col}{r}"].value = val


def _build_sport_sheet(wb, sport_name, entries=None):
    ws = wb.create_sheet(title=sport_name)
    ws.views.sheetView[0].showGridLines = True
    ws.freeze_panes = f"A{STRAIGHT_START}"

    # Row 1: Title banner
    _style_banner(
        ws,
        "A1:N1",
        f"  {sport_name.upper()} BETTING LEDGER  —  Straight Bets (Primary) & Parlays (Secondary)",
        FILL_BANNER,
        height=30,
    )

    # Rows 2-4: KPI Summary Strip
    _style_banner(ws, "A2:H2", "  STRAIGHT BETS SUMMARY", FILL_STRAIGHT_HDR, font=FONT_SUBBANNER, height=22)
    _style_banner(ws, "J2:N2", "  PARLAYS / SGPs SUMMARY", FILL_PARLAY_HDR, font=FONT_SUBBANNER, height=22)

    straight_kpis = [
        ("A", "Wins", f'=COUNTIF(J{STRAIGHT_START}:J{STRAIGHT_END},"Win")', FMT_INT),
        ("B", "Losses", f'=COUNTIF(J{STRAIGHT_START}:J{STRAIGHT_END},"Loss")', FMT_INT),
        ("C", "Push / Void", f'=COUNTIF(J{STRAIGHT_START}:J{STRAIGHT_END},"Push")+COUNTIF(J{STRAIGHT_START}:J{STRAIGHT_END},"Void")', FMT_INT),
        ("D", "Pending", f'=COUNTIF(J{STRAIGHT_START}:J{STRAIGHT_END},"Pending")', FMT_INT),
        ("E", "Win %", "=IF((A4+B4)>0,A4/(A4+B4),0)", FMT_PCT),
        ("F", "Risked (u)", f'=SUMIFS(G{STRAIGHT_START}:G{STRAIGHT_END},J{STRAIGHT_START}:J{STRAIGHT_END},"Win")+SUMIFS(G{STRAIGHT_START}:G{STRAIGHT_END},J{STRAIGHT_START}:J{STRAIGHT_END},"Loss")', FMT_UNITS),
        ("G", "Net (u)", f"=SUM(K{STRAIGHT_START}:K{STRAIGHT_END})", FMT_UNITS),
        ("H", "ROI %", "=IF(F4>0,G4/F4,0)", FMT_PCT),
    ]
    for col, label, formula, num_fmt in straight_kpis:
        lbl = ws[f"{col}3"]
        val = ws[f"{col}4"]
        lbl.value = label
        lbl.font = FONT_KPI_LABEL
        lbl.fill = FILL_KPI_BG
        lbl.alignment = ALIGN_CENTER
        lbl.border = CELL_BORDER
        val.value = formula
        val.font = FONT_KPI_VAL
        val.fill = FILL_WHITE
        val.alignment = ALIGN_CENTER
        val.number_format = num_fmt
        val.border = CELL_BORDER

    parlay_kpis = [
        ("J", "W - L", f'=COUNTIF(H{PARLAY_START}:H{PARLAY_END},"Win")&"-"&COUNTIF(H{PARLAY_START}:H{PARLAY_END},"Loss")', "@"),
        ("K", "Pending", f'=COUNTIF(H{PARLAY_START}:H{PARLAY_END},"Pending")', FMT_INT),
        ("L", "Risked (u)", f'=SUMIFS(G{PARLAY_START}:G{PARLAY_END},H{PARLAY_START}:H{PARLAY_END},"Win")+SUMIFS(G{PARLAY_START}:G{PARLAY_END},H{PARLAY_START}:H{PARLAY_END},"Loss")', FMT_UNITS),
        ("M", "Net (u)", f"=SUM(I{PARLAY_START}:I{PARLAY_END})", FMT_UNITS),
        ("N", "ROI %", "=IF(L4>0,M4/L4,0)", FMT_PCT),
    ]
    for col, label, formula, num_fmt in parlay_kpis:
        lbl = ws[f"{col}3"]
        val = ws[f"{col}4"]
        lbl.value = label
        lbl.font = FONT_KPI_LABEL
        lbl.fill = FILL_KPI_BG
        lbl.alignment = ALIGN_CENTER
        lbl.border = CELL_BORDER
        val.value = formula
        val.font = FONT_KPI_VAL
        val.fill = FILL_WHITE
        val.alignment = ALIGN_CENTER
        val.number_format = num_fmt
        val.border = CELL_BORDER
    ws.row_dimensions[3].height = 19
    ws.row_dimensions[4].height = 24
    ws.row_dimensions[5].height = 10

    _apply_pos_neg_cf(ws, "G4:H4")
    _apply_pos_neg_cf(ws, "M4:N4")

    # Section 1: Straight Bets
    _style_banner(ws, "A6:N6", "  SECTION 1 — STRAIGHT BETS (PRIMARY)", FILL_STRAIGHT_HDR, font=FONT_SUBBANNER, height=22)
    straight_headers = [
        ("Date", 12, ALIGN_CENTER),
        ("Game", 18, ALIGN_LEFT),
        ("Bet Type", 15, ALIGN_CENTER),
        ("Pick", 30, ALIGN_LEFT),
        ("Book", 15, ALIGN_CENTER),
        ("Odds", 10, ALIGN_RIGHT),
        ("Units", 10, ALIGN_RIGHT),
        ("Model %", 11, ALIGN_RIGHT),
        ("Close Odds", 11, ALIGN_RIGHT),
        ("Result", 12, ALIGN_CENTER),
        ("Net Units", 12, ALIGN_RIGHT),
        ("Implied %", 11, ALIGN_RIGHT),
        ("CLV (pp)", 11, ALIGN_RIGHT),
        ("Notes", 34, ALIGN_LEFT),
    ]
    ws.row_dimensions[7].height = 22
    for idx, (title, width, align) in enumerate(straight_headers, 1):
        col = get_column_letter(idx)
        cell = ws[f"{col}7"]
        cell.value = title
        cell.font = FONT_HEADER
        cell.fill = FILL_BANNER
        cell.alignment = ALIGN_CENTER
        cell.border = CELL_BORDER
        ws.column_dimensions[col].width = width

    for r in range(STRAIGHT_START, STRAIGHT_END + 1):
        row_fill = FILL_ZEBRA if r % 2 == 0 else FILL_WHITE
        ws.row_dimensions[r].height = 20
        for c in range(1, 15):
            cell = ws.cell(row=r, column=c)
            cell.font = FONT_BODY
            cell.fill = row_fill
            cell.border = CELL_BORDER
            cell.alignment = straight_headers[c - 1][2]
        ws[f"A{r}"].number_format = "yyyy-mm-dd"
        ws[f"F{r}"].number_format = FMT_ODDS
        ws[f"G{r}"].number_format = FMT_UNITS
        ws[f"H{r}"].number_format = FMT_PCT
        ws[f"I{r}"].number_format = FMT_ODDS
        ws[f"K{r}"].value = _net_units_formula(f"F{r}", f"G{r}", f"J{r}")
        ws[f"K{r}"].font = FONT_FORMULA
        ws[f"K{r}"].number_format = FMT_UNITS
        ws[f"L{r}"].value = f'=IF(F{r}="","",({_implied_prob_expr(f"F{r}")}))'
        ws[f"L{r}"].number_format = FMT_PCT
        ws[f"M{r}"].value = (
            f'=IF(OR(F{r}="",I{r}=""),"",'
            f'({_implied_prob_expr(f"I{r}")}-{_implied_prob_expr(f"F{r}")})*100)'
        )
        ws[f"M{r}"].number_format = FMT_CLV

    _add_dropdown(ws, "Player Prop,Spread,Moneyline,Total,Team Total,Kalshi Contract", f"C{STRAIGHT_START}:C{STRAIGHT_END}", "Bet Type")
    _add_dropdown(ws, "Hard Rock FL,Kalshi,DraftKings,FanDuel,Bovada,Other", f"E{STRAIGHT_START}:E{STRAIGHT_END}", "Sportsbook")
    _add_dropdown(ws, "Pending,Win,Loss,Push,Void", f"J{STRAIGHT_START}:J{STRAIGHT_END}", "Result")
    _apply_pos_neg_cf(ws, f"K{STRAIGHT_START}:K{STRAIGHT_END}")
    _apply_pos_neg_cf(ws, f"M{STRAIGHT_START}:M{STRAIGHT_END}")

    # Section 2: Parlays / SGPs
    ws.row_dimensions[108].height = 12
    ws.row_dimensions[109].height = 12
    _style_banner(ws, "A110:K110", "  SECTION 2 — PARLAYS / SGPs (FOR FUN — SECONDARY)", FILL_PARLAY_HDR, font=FONT_SUBBANNER, height=22)
    parlay_headers = [
        ("Date", ALIGN_CENTER),
        ("Game(s)", ALIGN_LEFT),
        ("Legs", ALIGN_CENTER),
        ("Parlay Legs Summary", ALIGN_LEFT),
        ("Book", ALIGN_CENTER),
        ("Odds", ALIGN_RIGHT),
        ("Units", ALIGN_RIGHT),
        ("Result", ALIGN_CENTER),
        ("Net Units", ALIGN_RIGHT),
        ("Implied %", ALIGN_RIGHT),
        ("Notes", ALIGN_LEFT),
    ]
    ws.row_dimensions[111].height = 22
    for idx, (title, _) in enumerate(parlay_headers, 1):
        col = get_column_letter(idx)
        cell = ws[f"{col}111"]
        cell.value = title
        cell.font = FONT_HEADER
        cell.fill = FILL_PARLAY_HDR
        cell.alignment = ALIGN_CENTER
        cell.border = CELL_BORDER

    for r in range(PARLAY_START, PARLAY_END + 1):
        row_fill = FILL_ZEBRA if r % 2 == 0 else FILL_WHITE
        ws.row_dimensions[r].height = 20
        for c in range(1, 12):
            cell = ws.cell(row=r, column=c)
            cell.font = FONT_BODY
            cell.fill = row_fill
            cell.border = CELL_BORDER
            cell.alignment = parlay_headers[c - 1][1]
        ws[f"A{r}"].number_format = "yyyy-mm-dd"
        ws[f"C{r}"].number_format = FMT_INT
        ws[f"F{r}"].number_format = FMT_ODDS
        ws[f"G{r}"].number_format = FMT_UNITS
        ws[f"I{r}"].value = _net_units_formula(f"F{r}", f"G{r}", f"H{r}")
        ws[f"I{r}"].font = FONT_FORMULA
        ws[f"I{r}"].number_format = FMT_UNITS
        ws[f"J{r}"].value = f'=IF(F{r}="","",({_implied_prob_expr(f"F{r}")}))'
        ws[f"J{r}"].number_format = FMT_PCT

    _add_dropdown(ws, "Hard Rock FL,Kalshi,DraftKings,FanDuel,Bovada,Other", f"E{PARLAY_START}:E{PARLAY_END}", "Sportsbook")
    _add_dropdown(ws, "Pending,Win,Loss,Push,Void", f"H{PARLAY_START}:H{PARLAY_END}", "Result")
    _apply_pos_neg_cf(ws, f"I{PARLAY_START}:I{PARLAY_END}")
    _populate_entries(ws, entries)


def _build_dashboard(wb, sports):
    ws = wb.active
    ws.title = "Dashboard"
    ws.views.sheetView[0].showGridLines = True

    _style_banner(ws, "A1:L1", "  AGBETS — MULTI-SPORT UNIT BETTING TRACKER", FILL_BANNER, height=32)
    ws.row_dimensions[2].height = 10

    # Bankroll Settings (Rows 3-4)
    _style_banner(ws, "A3:D3", "  BANKROLL SETTINGS (EDIT BLUE CELLS)", FILL_STRAIGHT_HDR, font=FONT_SUBBANNER, height=22)
    ws["A4"].value = "Unit Size ($)"
    ws["A4"].font = FONT_KPI_LABEL
    ws["A4"].fill = FILL_KPI_BG
    ws["A4"].alignment = ALIGN_CENTER
    ws["A4"].border = CELL_BORDER

    ws["B4"].value = 20
    ws["B4"].font = Font(name="Calibri", size=12, bold=True, color="0B3D91")
    ws["B4"].fill = FILL_INPUT
    ws["B4"].alignment = ALIGN_CENTER
    ws["B4"].number_format = FMT_CURRENCY
    ws["B4"].border = CELL_BORDER

    ws["C4"].value = "Starting Bankroll (u)"
    ws["C4"].font = FONT_KPI_LABEL
    ws["C4"].fill = FILL_KPI_BG
    ws["C4"].alignment = ALIGN_CENTER
    ws["C4"].border = CELL_BORDER

    ws["D4"].value = 100.0
    ws["D4"].font = Font(name="Calibri", size=12, bold=True, color="0B3D91")
    ws["D4"].fill = FILL_INPUT
    ws["D4"].alignment = ALIGN_CENTER
    ws["D4"].number_format = FMT_UNITS
    ws["D4"].border = CELL_BORDER

    # Dynamic table row positions
    n_sports = len(sports)
    str_title_row = 9
    str_hdr_row = 10
    str_first_row = 11
    str_last_row = str_first_row + n_sports - 1
    str_total_row = str_last_row + 1

    par_title_row = str_total_row + 2
    par_hdr_row = par_title_row + 1
    par_first_row = par_hdr_row + 1
    par_last_row = par_first_row + n_sports - 1
    par_total_row = par_last_row + 1

    # Combined Summary Strip (Rows 6-7)
    _style_banner(ws, "A5:F5", "  OVERALL BANKROLL SUMMARY (STRAIGHT + PARLAYS)", FILL_BANNER, font=FONT_SUBBANNER, height=22)
    combined_kpis = [
        ("A", "Total Risked (u)", f"=H{str_total_row}+H{par_total_row}", FMT_UNITS),
        ("B", "Combined Net (u)", f"=I{str_total_row}+I{par_total_row}", FMT_UNITS),
        ("C", "Combined ROI %", "=IF(A7>0,B7/A7,0)", FMT_PCT),
        ("D", "Current Bankroll (u)", "=D4+B7", FMT_UNITS),
        ("E", "Est. Total P/L ($)", "=B7*$B$4", FMT_CURRENCY),
        ("F", "Straight Risk Share", f"=IF(A7>0,H{str_total_row}/A7,0)", FMT_PCT),
    ]
    for col, label, formula, num_fmt in combined_kpis:
        lbl = ws[f"{col}6"]
        val = ws[f"{col}7"]
        lbl.value = label
        lbl.font = FONT_KPI_LABEL
        lbl.fill = FILL_KPI_BG
        lbl.alignment = ALIGN_CENTER
        lbl.border = CELL_BORDER
        val.value = formula
        val.font = FONT_KPI_VAL
        val.fill = FILL_WHITE
        val.alignment = ALIGN_CENTER
        val.number_format = num_fmt
        val.border = CELL_BORDER
    ws.row_dimensions[4].height = 24
    ws.row_dimensions[6].height = 20
    ws.row_dimensions[7].height = 25
    ws.row_dimensions[8].height = 10
    _apply_pos_neg_cf(ws, "B7:C7")
    _apply_pos_neg_cf(ws, "E7:E7")

    # Straight Bets By Sport Table
    _style_banner(ws, f"A{str_title_row}:L{str_title_row}", "  PRIMARY FOCUS — STRAIGHT BETS BY SPORT", FILL_STRAIGHT_HDR, font=FONT_SUBBANNER, height=22)
    str_cols = [
        ("Sport", 16, ALIGN_LEFT),
        ("Settled", 10, ALIGN_CENTER),
        ("W", 9, ALIGN_CENTER),
        ("L", 9, ALIGN_CENTER),
        ("P / V", 9, ALIGN_CENTER),
        ("Pending", 10, ALIGN_CENTER),
        ("Win %", 10, ALIGN_RIGHT),
        ("Risked (u)", 13, ALIGN_RIGHT),
        ("Net (u)", 13, ALIGN_RIGHT),
        ("ROI %", 10, ALIGN_RIGHT),
        ("Est. Net ($)", 14, ALIGN_RIGHT),
        ("Avg CLV (pp)", 13, ALIGN_RIGHT),
    ]
    ws.row_dimensions[str_hdr_row].height = 22
    for idx, (title, width, _) in enumerate(str_cols, 1):
        col = get_column_letter(idx)
        c = ws[f"{col}{str_hdr_row}"]
        c.value = title
        c.font = FONT_HEADER
        c.fill = FILL_BANNER
        c.alignment = ALIGN_CENTER
        c.border = CELL_BORDER
        ws.column_dimensions[col].width = max(ws.column_dimensions[col].width or 0, width)

    for offset, sport in enumerate(sports):
        r = str_first_row + offset
        s_ref = f"'{sport}'" if " " in sport else sport
        ws.row_dimensions[r].height = 21
        row_values = [
            (sport, None, ALIGN_LEFT),
            (f"=C{r}+D{r}", FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Win")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Loss")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Push")+COUNTIF({s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Void")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Pending")', FMT_INT, ALIGN_CENTER),
            (f"=IF(B{r}>0,C{r}/B{r},0)", FMT_PCT, ALIGN_RIGHT),
            (f'=SUMIFS({s_ref}!G{STRAIGHT_START}:G{STRAIGHT_END},{s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Win")+SUMIFS({s_ref}!G{STRAIGHT_START}:G{STRAIGHT_END},{s_ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Loss")', FMT_UNITS, ALIGN_RIGHT),
            (f"=SUM({s_ref}!K{STRAIGHT_START}:K{STRAIGHT_END})", FMT_UNITS, ALIGN_RIGHT),
            (f"=IF(H{r}>0,I{r}/H{r},0)", FMT_PCT, ALIGN_RIGHT),
            (f"=I{r}*$B$4", FMT_CURRENCY, ALIGN_RIGHT),
            (f'=IF(COUNT({s_ref}!M{STRAIGHT_START}:M{STRAIGHT_END})>0,AVERAGE({s_ref}!M{STRAIGHT_START}:M{STRAIGHT_END}),"")', FMT_CLV, ALIGN_RIGHT),
        ]
        for idx, (val, fmt, align) in enumerate(row_values, 1):
            cell = ws.cell(row=r, column=idx, value=val)
            cell.font = FONT_FORMULA if idx == 1 else FONT_BODY
            cell.fill = FILL_ZEBRA if offset % 2 == 1 else FILL_WHITE
            cell.alignment = align
            cell.border = CELL_BORDER
            if fmt:
                cell.number_format = fmt

    # Straight Total Row
    ws.row_dimensions[str_total_row].height = 23
    clv_counts = "+".join(
        f"COUNT({(repr(s) if ' ' in s else s)}!M{STRAIGHT_START}:M{STRAIGHT_END})" for s in sports
    )
    clv_sums = "+".join(
        f"SUM({(repr(s) if ' ' in s else s)}!M{STRAIGHT_START}:M{STRAIGHT_END})" for s in sports
    )
    str_totals = [
        ("Total Straight", None, ALIGN_LEFT),
        (f"=SUM(B{str_first_row}:B{str_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(C{str_first_row}:C{str_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(D{str_first_row}:D{str_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(E{str_first_row}:E{str_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(F{str_first_row}:F{str_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=IF(B{str_total_row}>0,C{str_total_row}/B{str_total_row},0)", FMT_PCT, ALIGN_RIGHT),
        (f"=SUM(H{str_first_row}:H{str_last_row})", FMT_UNITS, ALIGN_RIGHT),
        (f"=SUM(I{str_first_row}:I{str_last_row})", FMT_UNITS, ALIGN_RIGHT),
        (f"=IF(H{str_total_row}>0,I{str_total_row}/H{str_total_row},0)", FMT_PCT, ALIGN_RIGHT),
        (f"=SUM(K{str_first_row}:K{str_last_row})", FMT_CURRENCY, ALIGN_RIGHT),
        (f'=IF(({clv_counts})>0,({clv_sums})/({clv_counts}),"")', FMT_CLV, ALIGN_RIGHT),
    ]
    for idx, (val, fmt, align) in enumerate(str_totals, 1):
        cell = ws.cell(row=str_total_row, column=idx, value=val)
        cell.font = FONT_TOTAL
        cell.fill = FILL_TOTAL
        cell.alignment = align
        cell.border = TOTAL_BORDER
        if fmt:
            cell.number_format = fmt
    _apply_pos_neg_cf(ws, f"I{str_first_row}:J{str_total_row}")
    _apply_pos_neg_cf(ws, f"K{str_first_row}:L{str_total_row}")

    # Parlays / SGPs By Sport Table
    ws.row_dimensions[str_total_row + 1].height = 12
    _style_banner(ws, f"A{par_title_row}:K{par_title_row}", "  SECONDARY — PARLAYS / SGPs BY SPORT (FOR FUN)", FILL_PARLAY_HDR, font=FONT_SUBBANNER, height=22)
    par_cols = [
        "Sport", "Settled", "W", "L", "P / V", "Pending", "Hit %", "Risked (u)", "Net (u)", "ROI %", "Est. Net ($)"
    ]
    ws.row_dimensions[par_hdr_row].height = 22
    for idx, title in enumerate(par_cols, 1):
        c = ws.cell(row=par_hdr_row, column=idx, value=title)
        c.font = FONT_HEADER
        c.fill = FILL_PARLAY_HDR
        c.alignment = ALIGN_CENTER
        c.border = CELL_BORDER

    for offset, sport in enumerate(sports):
        r = par_first_row + offset
        s_ref = f"'{sport}'" if " " in sport else sport
        ws.row_dimensions[r].height = 21
        row_values = [
            (sport, None, ALIGN_LEFT),
            (f"=C{r}+D{r}", FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!H{PARLAY_START}:H{PARLAY_END},"Win")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!H{PARLAY_START}:H{PARLAY_END},"Loss")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!H{PARLAY_START}:H{PARLAY_END},"Push")+COUNTIF({s_ref}!H{PARLAY_START}:H{PARLAY_END},"Void")', FMT_INT, ALIGN_CENTER),
            (f'=COUNTIF({s_ref}!H{PARLAY_START}:H{PARLAY_END},"Pending")', FMT_INT, ALIGN_CENTER),
            (f"=IF(B{r}>0,C{r}/B{r},0)", FMT_PCT, ALIGN_RIGHT),
            (f'=SUMIFS({s_ref}!G{PARLAY_START}:G{PARLAY_END},{s_ref}!H{PARLAY_START}:H{PARLAY_END},"Win")+SUMIFS({s_ref}!G{PARLAY_START}:G{PARLAY_END},{s_ref}!H{PARLAY_START}:H{PARLAY_END},"Loss")', FMT_UNITS, ALIGN_RIGHT),
            (f"=SUM({s_ref}!I{PARLAY_START}:I{PARLAY_END})", FMT_UNITS, ALIGN_RIGHT),
            (f"=IF(H{r}>0,I{r}/H{r},0)", FMT_PCT, ALIGN_RIGHT),
            (f"=I{r}*$B$4", FMT_CURRENCY, ALIGN_RIGHT),
        ]
        for idx, (val, fmt, align) in enumerate(row_values, 1):
            cell = ws.cell(row=r, column=idx, value=val)
            cell.font = FONT_FORMULA if idx == 1 else FONT_BODY
            cell.fill = FILL_ZEBRA if offset % 2 == 1 else FILL_WHITE
            cell.alignment = align
            cell.border = CELL_BORDER
            if fmt:
                cell.number_format = fmt

    ws.row_dimensions[par_total_row].height = 23
    par_totals = [
        ("Total Parlays", None, ALIGN_LEFT),
        (f"=SUM(B{par_first_row}:B{par_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(C{par_first_row}:C{par_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(D{par_first_row}:D{par_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(E{par_first_row}:E{par_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=SUM(F{par_first_row}:F{par_last_row})", FMT_INT, ALIGN_CENTER),
        (f"=IF(B{par_total_row}>0,C{par_total_row}/B{par_total_row},0)", FMT_PCT, ALIGN_RIGHT),
        (f"=SUM(H{par_first_row}:H{par_last_row})", FMT_UNITS, ALIGN_RIGHT),
        (f"=SUM(I{par_first_row}:I{par_last_row})", FMT_UNITS, ALIGN_RIGHT),
        (f"=IF(H{par_total_row}>0,I{par_total_row}/H{par_total_row},0)", FMT_PCT, ALIGN_RIGHT),
        (f"=SUM(K{par_first_row}:K{par_last_row})", FMT_CURRENCY, ALIGN_RIGHT),
    ]
    for idx, (val, fmt, align) in enumerate(par_totals, 1):
        cell = ws.cell(row=par_total_row, column=idx, value=val)
        cell.font = FONT_TOTAL
        cell.fill = FILL_TOTAL
        cell.alignment = align
        cell.border = TOTAL_BORDER
        if fmt:
            cell.number_format = fmt
    _apply_pos_neg_cf(ws, f"I{par_first_row}:K{par_total_row}")

    # Head-to-head comparison: Your NFL Card vs AI NFL Baseline
    note_row = par_total_row + 2
    if "NFL" in sports:
        comp_title_row = par_total_row + 2
        comp_hdr_row = comp_title_row + 1
        r_you = comp_hdr_row + 1
        r_ai = comp_hdr_row + 2
        r_diff = comp_hdr_row + 3
        ws.row_dimensions[par_total_row + 1].height = 12
        _style_banner(
            ws,
            f"A{comp_title_row}:J{comp_title_row}",
            "  HEAD-TO-HEAD — YOUR NFL CARD VS AI BASELINE (EXCLUDED FROM BANKROLL TOTALS)",
            FILL_BANNER,
            font=FONT_SUBBANNER,
            height=22,
        )
        comp_cols = [
            "Card",
            "Str Risk (u)",
            "Str Net (u)",
            "Str ROI %",
            "Par Risk (u)",
            "Par Net (u)",
            "Par ROI %",
            "Total Net (u)",
            "Total ROI %",
            "Total P/L ($)",
        ]
        ws.row_dimensions[comp_hdr_row].height = 22
        for idx, title in enumerate(comp_cols, 1):
            c = ws.cell(row=comp_hdr_row, column=idx, value=title)
            c.font = FONT_HEADER
            c.fill = FILL_STRAIGHT_HDR
            c.alignment = ALIGN_CENTER
            c.border = CELL_BORDER

        for idx, (label, ref) in enumerate([("Your NFL Card", "NFL"), ("AI NFL Baseline", "NFL_AI_Baseline")]):
            r = r_you + idx
            ws.row_dimensions[r].height = 21
            vals = [
                (label, None, ALIGN_LEFT),
                (f'=SUMIFS({ref}!G{STRAIGHT_START}:G{STRAIGHT_END},{ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Win")+SUMIFS({ref}!G{STRAIGHT_START}:G{STRAIGHT_END},{ref}!J{STRAIGHT_START}:J{STRAIGHT_END},"Loss")', FMT_UNITS, ALIGN_RIGHT),
                (f"=SUM({ref}!K{STRAIGHT_START}:K{STRAIGHT_END})", FMT_UNITS, ALIGN_RIGHT),
                (f"=IF(B{r}>0,C{r}/B{r},0)", FMT_PCT, ALIGN_RIGHT),
                (f'=SUMIFS({ref}!G{PARLAY_START}:G{PARLAY_END},{ref}!H{PARLAY_START}:H{PARLAY_END},"Win")+SUMIFS({ref}!G{PARLAY_START}:G{PARLAY_END},{ref}!H{PARLAY_START}:H{PARLAY_END},"Loss")', FMT_UNITS, ALIGN_RIGHT),
                (f"=SUM({ref}!I{PARLAY_START}:I{PARLAY_END})", FMT_UNITS, ALIGN_RIGHT),
                (f"=IF(E{r}>0,F{r}/E{r},0)", FMT_PCT, ALIGN_RIGHT),
                (f"=C{r}+F{r}", FMT_UNITS, ALIGN_RIGHT),
                (f"=IF((B{r}+E{r})>0,H{r}/(B{r}+E{r}),0)", FMT_PCT, ALIGN_RIGHT),
                (f"=H{r}*$B$4", FMT_CURRENCY, ALIGN_RIGHT),
            ]
            for c_idx, (val, fmt, align) in enumerate(vals, 1):
                cell = ws.cell(row=r, column=c_idx, value=val)
                cell.font = FONT_FORMULA if c_idx == 1 else FONT_BODY
                cell.fill = FILL_ZEBRA if idx == 1 else FILL_WHITE
                cell.alignment = align
                cell.border = CELL_BORDER
                if fmt:
                    cell.number_format = fmt

        ws.row_dimensions[r_diff].height = 22
        diff_vals = [
            ("Your Adjustments (You - AI)", None, ALIGN_LEFT),
            (f"=B{r_you}-B{r_ai}", FMT_UNITS, ALIGN_RIGHT),
            (f"=C{r_you}-C{r_ai}", FMT_UNITS, ALIGN_RIGHT),
            (f"=D{r_you}-D{r_ai}", FMT_PCT, ALIGN_RIGHT),
            (f"=E{r_you}-E{r_ai}", FMT_UNITS, ALIGN_RIGHT),
            (f"=F{r_you}-F{r_ai}", FMT_UNITS, ALIGN_RIGHT),
            (f"=G{r_you}-G{r_ai}", FMT_PCT, ALIGN_RIGHT),
            (f"=H{r_you}-H{r_ai}", FMT_UNITS, ALIGN_RIGHT),
            (f"=I{r_you}-I{r_ai}", FMT_PCT, ALIGN_RIGHT),
            (f"=J{r_you}-J{r_ai}", FMT_CURRENCY, ALIGN_RIGHT),
        ]
        for c_idx, (val, fmt, align) in enumerate(diff_vals, 1):
            cell = ws.cell(row=r_diff, column=c_idx, value=val)
            cell.font = FONT_TOTAL
            cell.fill = FILL_TOTAL
            cell.alignment = align
            cell.border = TOTAL_BORDER
            if fmt:
                cell.number_format = fmt
        _apply_pos_neg_cf(ws, f"C{r_you}:D{r_diff}")
        _apply_pos_neg_cf(ws, f"F{r_you}:J{r_diff}")
        note_row = r_diff + 2

    # Usage notes
    notes = [
        "How to use:",
        "1. Log Straight Bets in rows 8-107 on each sport tab (Odds as American e.g. -110 or +150; Units as decimal e.g. 1.0 or 0.5).",
        "2. Log fun Parlays / SGPs in rows 112-161 below the Straight Bets section so parlays never muddy your straight-bet ROI.",
        "3. Optionally enter Close Odds right before tip/kickoff to auto-calculate Closing Line Value (CLV) in percentage points.",
    ]
    for i, text in enumerate(notes):
        c = ws.cell(row=note_row + i, column=1, value=text)
        c.font = FONT_FORMULA if i == 0 else FONT_MUTED


def build_workbook(out_path=DEFAULT_OUT, sports=DEFAULT_SPORTS, entries_path=DEFAULT_ENTRIES):
    entries_by_sport = {}
    if entries_path and Path(entries_path).exists():
        entries_by_sport = json.loads(Path(entries_path).read_text())
    wb = Workbook()
    _build_dashboard(wb, list(sports))
    for sport in sports:
        _build_sport_sheet(wb, sport, entries_by_sport.get(sport))
    if "NFL" in sports:
        _build_sport_sheet(wb, "NFL_AI_Baseline", entries_by_sport.get("NFL_AI_Baseline"))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output .xlsx file path")
    parser.add_argument("--sports", nargs="+", default=list(DEFAULT_SPORTS), help="Sport tab names")
    parser.add_argument("--entries", default=str(DEFAULT_ENTRIES), help="Optional JSON file of initial bets")
    args = parser.parse_args()
    out = build_workbook(args.out, args.sports, args.entries)
    print(f"Created {out}")


if __name__ == "__main__":
    main()
