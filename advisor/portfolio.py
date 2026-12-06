"""Import Groww exports (xlsx) into a normalised, PII-free portfolio, stored encrypted.

Supported reports (auto-detected from content, file name does not matter):
  Stocks Holdings statement, Mutual Funds Holdings statement,
  Stocks Order history, Mutual Funds Order history, Stocks P&L report.
Name / PAN / mobile / client code found in the files are NEVER stored.
"""
from __future__ import annotations
import io
import re
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

from . import vault
from .config import data_dir

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNZIPPED_BYTES = 60 * 1024 * 1024
KINDS = ("stock_holdings", "mf_holdings", "stock_orders", "mf_orders", "stock_pnl")


class ImportError_(ValueError):
    pass


def portfolio_path() -> Path:
    return data_dir() / "portfolio.sav"


# ---------------------------------------------------------------- low-level helpers
def _num(x) -> float | None:
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace(",", "").replace("%", "").replace("₹", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _date(x) -> str | None:
    if isinstance(x, datetime):
        return x.date().isoformat()
    if isinstance(x, date):
        return x.isoformat()
    if not x:
        return None
    s = str(x).strip()
    for fmt in ("%d-%m-%Y %I:%M %p", "%d-%m-%Y", "%d %b %Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _read_workbook(content: bytes) -> dict[str, list[tuple]]:
    if len(content) > MAX_FILE_BYTES:
        raise ImportError_("File is too large (max 5 MB).")
    if not content.startswith(b"PK"):
        raise ImportError_("Not an .xlsx file.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_BYTES:
                raise ImportError_("File expands to an unreasonable size.")
            names = z.namelist()
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise ImportError_("Macro-enabled files are not accepted.")
    except zipfile.BadZipFile:
        raise ImportError_("Corrupt .xlsx file.")
    import warnings
    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    out = {}
    for ws in wb.worksheets:
        out[ws.title] = [tuple(r) for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
    return out


def _flat_text(rows: list[tuple], n: int = 15) -> str:
    return " | ".join(str(c) for r in rows[:n] for c in r if c not in (None, "")).lower()


def detect_kind(sheets: dict[str, list[tuple]]) -> str:
    all_text = " ".join(_flat_text(rows, 40) for rows in sheets.values())
    if "p&l statement for stocks" in all_text:
        return "stock_pnl"
    if "order history for stocks" in all_text:
        return "stock_orders"
    if "holdings statement for stocks" in all_text:
        return "stock_holdings"
    if "transaction type" in all_text and "scheme name" in all_text:
        return "mf_orders"
    if "scheme name" in all_text and ("folio" in all_text or "holding summary" in all_text):
        return "mf_holdings"
    raise ImportError_("Could not recognise this file. Use the Groww reports: Holdings statement, Order history or P&L report.")


def _find_header(rows: list[tuple], must: list[str], start: int = 0) -> tuple[int, dict[str, int]] | None:
    for i in range(start, len(rows)):
        lowered = [str(c).strip().lower() if c is not None else "" for c in rows[i]]
        if all(any(m in cell for cell in lowered) for m in must):
            return i, {cell: j for j, cell in enumerate(lowered) if cell}
    return None


def _col(cols: dict[str, int], *names: str) -> int | None:
    for n in names:
        for k, j in cols.items():
            if k == n.lower():
                return j
    for n in names:
        for k, j in cols.items():
            if n.lower() in k:
                return j
    return None


def _table(rows, hdr_idx, cols, stop_words=("total", "disclaimer", "unrealised", "realised", "summary")):
    for r in rows[hdr_idx + 1:]:
        first = str(r[0]).strip().lower() if r and r[0] is not None else ""
        if not first:
            continue  # blank / unevaluated-formula cell: skip row, keep reading
        if any(first.startswith(w) for w in stop_words):
            break
        yield r


# ---------------------------------------------------------------- parsers
def parse_stock_holdings(sheets) -> dict:
    rows = next(iter(sheets.values()))
    h = _find_header(rows, ["stock name", "isin", "quantity"])
    if not h:
        raise ImportError_("Stock holdings table not found.")
    i, cols = h
    cn, ci, cq, ca, cb, cc = (_col(cols, "stock name"), _col(cols, "isin"), _col(cols, "quantity"),
                              _col(cols, "average buy price"), _col(cols, "buy value"), _col(cols, "closing price"))
    out = []
    for r in _table(rows, i, cols):
        q = _num(r[cq])
        if not q:
            continue
        out.append({"name": str(r[cn]).strip(), "isin": str(r[ci]).strip(), "qty": q, "avg_price": _num(r[ca]),
                    "buy_value": _num(r[cb]), "close_price": _num(r[cc])})
    as_of = None
    m = re.search(r"as on (\d{2}-\d{2}-\d{4})", _flat_text(rows, 6))
    if m:
        as_of = _date(m.group(1))
    return {"stocks": out, "stocks_as_of": as_of}


def parse_mf_holdings(sheets) -> dict:
    rows = next(iter(sheets.values()))
    h = _find_header(rows, ["scheme name", "units", "invested value"])
    if not h:
        raise ImportError_("Mutual fund holdings table not found.")
    i, cols = h
    out = []
    for r in _table(rows, i, cols):
        units = _num(r[_col(cols, "units")])
        if not units:
            continue
        out.append({"scheme": str(r[_col(cols, "scheme name")]).strip(), "amc": str(r[_col(cols, "amc")] or ""),
                    "category": str(r[_col(cols, "category")] or ""), "sub_category": str(r[_col(cols, "sub-category")] or ""),
                    "units": units, "invested": _num(r[_col(cols, "invested value")]),
                    "value": _num(r[_col(cols, "current value")]), "xirr_stmt": _num(r[_col(cols, "xirr")])})
    m = re.search(r"as on (\d{4}-\d{2}-\d{2})", " ".join(_flat_text(rows, 15).split()))
    return {"mfs": out, "mf_as_of": m.group(1) if m else None}


def parse_stock_orders(sheets) -> dict:
    rows = next(iter(sheets.values()))
    h = _find_header(rows, ["stock name", "symbol", "type"])
    if not h:
        raise ImportError_("Stock order table not found.")
    i, cols = h
    out = []
    for r in _table(rows, i, cols):
        if str(r[_col(cols, "order status")] or "").lower() not in ("executed", ""):
            continue
        out.append({"name": str(r[_col(cols, "stock name")]).strip(), "symbol": str(r[_col(cols, "symbol")]).strip(),
                    "isin": str(r[_col(cols, "isin")]).strip(), "type": str(r[_col(cols, "type")]).upper(),
                    "qty": _num(r[_col(cols, "quantity")]), "value": _num(r[_col(cols, "value")]),
                    "date": _date(r[_col(cols, "execution date")]), "exchange": str(r[_col(cols, "exchange")] or "")})
    return {"stock_orders": out}


def parse_mf_orders(sheets) -> dict:
    rows = next(iter(sheets.values()))
    h = _find_header(rows, ["scheme name", "transaction type", "units"])
    if not h:
        raise ImportError_("Mutual fund transaction table not found.")
    i, cols = h
    out = []
    for r in _table(rows, i, cols):
        d = _date(r[_col(cols, "date")])
        if not d:
            continue
        out.append({"scheme": str(r[_col(cols, "scheme name")]).strip(), "type": str(r[_col(cols, "transaction type")]).upper(),
                    "units": _num(r[_col(cols, "units")]), "nav": _num(r[_col(cols, "nav")]),
                    "amount": _num(r[_col(cols, "amount")]), "date": d})
    return {"mf_txns": out}


def parse_stock_pnl(sheets) -> dict:
    trade = None
    for name, rows in sheets.items():
        if "trade" in name.lower():
            trade = rows
    if trade is None:
        trade = next(iter(sheets.values()))
    # summary numbers
    realised_total = charges_total = None
    for r in trade[:30]:
        k = str(r[0]).strip().lower() if r and r[0] else ""
        if k == "realised p&l":
            realised_total = _num(r[1])
        elif k == "total" and charges_total is None and _num(r[1]) is not None:
            charges_total = _num(r[1])
    lots, realised = [], []
    sec = None
    cols = None
    for r in trade:
        first = str(r[0]).strip().lower() if r and r[0] is not None else ""
        if first == "realised trades":
            sec, cols = "real", None; continue
        if first == "unrealised trades":
            sec, cols = "unreal", None; continue
        if sec and cols is None and first == "stock name":
            cols = {str(c).strip().lower(): j for j, c in enumerate(r) if c}; continue
        if sec and cols and first and not first.startswith(("disclaimer", "this report", "groww")):
            if sec == "unreal":
                lots.append({"name": str(r[0]).strip(), "isin": str(r[_col(cols, "isin")]).strip(), "qty": _num(r[_col(cols, "quantity")]),
                             "date": _date(r[_col(cols, "buy date")]), "price": _num(r[_col(cols, "buy price")])})
            else:
                realised.append({"name": str(r[0]).strip(), "qty": _num(r[_col(cols, "quantity")]), "buy_date": _date(r[_col(cols, "buy date")]),
                                 "sell_date": _date(r[_col(cols, "sell date")]), "pnl": _num(r[_col(cols, "realised p&l")])})
    return {"stock_lots": lots, "realised": realised, "realised_total": realised_total, "charges_total": charges_total}


PARSERS = {"stock_holdings": parse_stock_holdings, "mf_holdings": parse_mf_holdings, "stock_orders": parse_stock_orders,
           "mf_orders": parse_mf_orders, "stock_pnl": parse_stock_pnl}


# ---------------------------------------------------------------- store
def empty_portfolio() -> dict:
    return {"version": 1, "updated": None, "sources": {}, "stocks": [], "stock_lots": [], "stock_orders": [], "realised": [],
            "mfs": [], "mf_txns": []}


def load() -> dict:
    return vault.read_json(portfolio_path(), None) or empty_portfolio()


def save(pf: dict) -> None:
    pf["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    vault.write_json(portfolio_path(), pf)


def import_files(files: list[tuple[str, bytes]]) -> dict:
    """files = [(filename, bytes)]. Returns {'imported': [...], 'errors': [...], 'portfolio': pf}."""
    pf = load()
    imported, errors = [], []
    for fname, content in files:
        try:
            sheets = _read_workbook(content)
            kind = detect_kind(sheets)
            parsed = PARSERS[kind](sheets)
            for k, v in parsed.items():
                if k.endswith("_as_of"):
                    pf["sources"][k] = v
                else:
                    pf[k] = v
            pf["sources"][kind] = datetime.now(timezone.utc).date().isoformat()
            n = {"stock_holdings": "stocks", "mf_holdings": "mfs", "stock_orders": "stock_orders", "mf_orders": "mf_txns",
                 "stock_pnl": "stock_lots"}[kind]
            imported.append({"file": Path(fname).name[:60], "type": kind, "rows": len(pf[n])})
        except ImportError_ as e:
            errors.append({"file": Path(fname).name[:60], "error": str(e)})
        except Exception:
            errors.append({"file": Path(fname).name[:60], "error": "Could not read this file."})
    if imported:
        save(pf)
    return {"imported": imported, "errors": errors, "portfolio": pf}


# ---------------------------------------------------------------- pick up the newest Groww exports from Downloads
EXPORT_NAMES = {
    "stock_holdings": re.compile(r"^Stocks_Holdings_Statement", re.I),
    "mf_holdings": re.compile(r"^Mutual_Funds_(?!Order_History)", re.I),
    "stock_orders": re.compile(r"^Stocks_Order_History", re.I),
    "mf_orders": re.compile(r"^Mutual_Funds_Order_History", re.I),
    "stock_pnl": re.compile(r"^Stocks_PnL_Report", re.I),
}


def find_latest_exports(folder: Path | None = None, max_age_days: int = 14) -> dict[str, Path]:
    """The newest recent Groww report of each kind in `folder` (default: your Downloads), chosen by file name."""
    folder = Path(folder) if folder else Path.home() / "Downloads"
    cutoff = datetime.now().timestamp() - max_age_days * 86400
    best: dict[str, tuple[float, Path]] = {}
    try:
        files = list(folder.glob("*.xlsx"))
    except OSError:
        return {}
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff or st.st_size > MAX_FILE_BYTES or not f.is_file():
            continue
        for kind, rx in EXPORT_NAMES.items():
            if rx.match(f.name) and (kind not in best or st.st_mtime > best[kind][0]):
                best[kind] = (st.st_mtime, f)
    return {k: v[1] for k, v in best.items()}


def import_latest(folder: Path | None = None) -> dict:
    """Import the newest export of each kind. Returns the import_files() result plus 'found' and 'missing' kinds."""
    found = find_latest_exports(folder)
    files, unreadable, dates = [], [], {}
    for kind, path in found.items():
        try:
            files.append((path.name, path.read_bytes()))
            dates[kind] = datetime.fromtimestamp(path.stat().st_mtime).date()
        except OSError:
            unreadable.append({"file": path.name[:60], "error": "could not be read (is it open in another program? Close it and try again)"})
    res = import_files(files) if files else {"imported": [], "errors": [], "portfolio": load()}
    res["errors"] = list(res["errors"]) + unreadable
    res["found"] = sorted(k for k in found if k in dates)
    res["missing"] = [k for k in KINDS if k not in dates]
    res["file_dates"] = {k: v.isoformat() for k, v in dates.items()}
    if res["imported"]:
        # judge freshness by the REPORT's date, not by the day it was imported: an old file left in Downloads must not
        # make stale data look fresh
        pf = load()
        for item in res["imported"]:
            if item["type"] in dates:
                pf["sources"][item["type"]] = dates[item["type"]].isoformat()
        held = [pf["sources"][k] for k in ("stock_holdings", "mf_holdings") if pf["sources"].get(k)]
        if held:
            pf["data_as_of"] = min(held)
        vault.write_json(portfolio_path(), pf)
        res["portfolio"] = pf
    return res


def data_age_days(pf: dict | None, today: date) -> int | None:
    """How old the Groww data is, in days: the older of the two holdings reports, else the last import."""
    iso = (pf or {}).get("data_as_of") or (pf or {}).get("updated")
    if not iso:
        return None
    try:
        return (today - date.fromisoformat(str(iso)[:10])).days
    except ValueError:
        return None


def summary(pf: dict) -> dict:
    return {"has_data": bool(pf.get("stocks") or pf.get("mfs")), "updated": pf.get("updated"),
            "sources": pf.get("sources", {}), "n_stocks": len(pf.get("stocks", [])), "n_mfs": len(pf.get("mfs", [])),
            "missing": [k for k in KINDS if k not in pf.get("sources", {})]}
