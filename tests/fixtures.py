"""Synthetic Groww-style exports (fake person, fake holdings) for tests. No real data."""
from __future__ import annotations
import io
import openpyxl

FAKE = {"name": "Test Person", "pan": "ABCDE1234F", "mobile": "9999900000", "client": "1234567890"}


def _wb(rows_by_sheet: dict) -> bytes:
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    b = io.BytesIO(); wb.save(b); return b.getvalue()


def stock_holdings() -> bytes:
    return _wb({"Sheet1": [
        ["Name", FAKE["name"]], ["Unique Client Code", FAKE["client"]], ["Holdings statement for stocks as on 26-11-2026"],
        ["Summary"], ["Invested Value", 1000.0], [],
        ["Stock Name", "ISIN", "Quantity", "Average buy price", "Buy value", "Closing price", "Closing value", "Unrealised P&L"],
        ["ALPHA CORP LTD", "INE000A01011", 10.0, 50.0, 500.0, 80.0, 800.0, 300.0],
        ["BETA INDUSTRIES", "INE000B01012", 5.0, 100.0, 500.0, 60.0, 300.0, -200.0]]})


def mf_holdings() -> bytes:
    return _wb({"Holdings": [
        ["Personal Details"], ["Name", FAKE["name"]], ["Mobile Number", FAKE["mobile"]], ["PAN", FAKE["pan"]],
        ["HOLDING SUMMARY"], ["Total Investments", "Current Portfolio Value"], ["5000", "4000"], ["HOLDINGS AS ON 2026-11-27"],
        ["Scheme Name", "AMC", "Category", "Sub-category", "Folio No.", "Source", "Units", "Invested Value", "Current Value", "Returns", "XIRR"],
        ["Test Gold ETF FoF Direct Growth", "Test MF", "Commodities", "Gold", "1", "Groww", 100.0, "3000.00", "2000.00", -1000.0, "-30.00%"],
        ["Test Flexi Cap Fund Direct Growth", "Test MF", "Equity", "Flexi Cap", "2", "Groww", 50.0, "2000.00", "2200.00", 200.0, "10.00%"]]})


def stock_orders() -> bytes:
    return _wb({"Sheet1": [
        ["Name", FAKE["name"]], ["Unique Client Code", FAKE["client"]], ["Order history for stocks from 01-04-2020 to 26-11-2026"],
        ["Stock name", "Symbol", "ISIN", "Type", "Quantity", "Value", "Exchange", "Exchange Order Id", "Execution date and time", "Order status"],
        ["ALPHA CORP LTD", "ALPHA", "INE000A01011", "BUY", 10.0, 500.0, "NSE", "1", "04-12-2023 09:39 AM", "Executed"],
        ["BETA INDUSTRIES", "BETA", "INE000B01012", "BUY", 5.0, 500.0, "NSE", "2", "04-12-2024 09:40 AM", "Executed"],
        ["BETA INDUSTRIES", "BETA", "INE000B01012", "BUY", 5.0, 400.0, "NSE", "3", "05-12-2024 09:40 AM", "Cancelled"]]})


def mf_orders() -> bytes:
    rows = [["Personal Details"], ["Name", FAKE["name"]], ["PAN", FAKE["pan"]], ["TRANSACTIONS FROM Apr 01 2019 TO Nov 27 2026"],
            ["Scheme Name", "Transaction Type", "Units", "NAV", "Amount", "Date"]]
    for m, d in [("Jul", "06"), ("Aug", "06"), ("Sep", "07"), ("Oct", "07"), ("Nov", "07")]:
        rows.append(["Test Gold ETF FoF Direct Growth", "PURCHASE", "10", "50", "500", f"{d} {m} 2026"])
        rows.append(["Test Flexi Cap Fund Direct Growth", "PURCHASE", "5", "40", "200", f"{d} {m} 2026"])
    rows.append(["Test Old Fund Direct Growth", "REDEEM", "60", "330", "19,800", "25 May 2026"])
    return _wb({"Transactions": rows})


def stock_pnl() -> bytes:
    return _wb({"Trade Level": [
        ["Name", FAKE["name"]], ["Unique Client Code", float(FAKE["client"])], ["P&L Statement for stocks from 01-04-2019 TO 26-11-2026"],
        ["Summary"], ["P&L"], ["Realised P&L", 22.2], ["Unrealised P&L", 100.0], ["Charges"], ["Total", 170.93], [],
        ["Realised trades"],
        ["Stock name", "ISIN", "Quantity", "Buy date", "Buy price", "Buy value", "Sell date", "Sell price", "Sell value", "Realised P&L", "Remark"],
        ["GAMMA LTD", "INE000C01013", 2.0, "04-12-2023", 10.0, 20.0, "05-12-2023", 11.0, 22.0, 2.0, ""],
        ["Unrealised trades"],
        ["Stock name", "ISIN", "Quantity", "Buy date", "Buy price", "Buy value", "Closing date", "Closing price", "Closing value", "Unrealised P&L", "Remark"],
        ["ALPHA CORP LTD", "INE000A01011", 10.0, "04-12-2023", 50.0, 500.0, "26-11-2026", 80.0, 800.0, 300.0, ""],
        ["BETA INDUSTRIES", "INE000B01012", 5.0, "04-12-2024", 100.0, 500.0, "26-11-2026", 60.0, 300.0, -200.0, ""],
        ["Disclaimer: "]],
        "Scrip Level": [["Realised"], ["Stock name", "ISIN"]]})


ALL = {"stock_holdings": stock_holdings, "mf_holdings": mf_holdings, "stock_orders": stock_orders, "mf_orders": mf_orders, "stock_pnl": stock_pnl}
