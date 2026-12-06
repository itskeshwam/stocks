"""Morning briefing (sent to Telegram at ~9:00 AM IST by a GitHub Actions schedule, so your laptop can be off).

Portfolio data reaches the cloud job ONLY through an encrypted GitHub secret (PORTFOLIO_DATA) that you create
with `python -m advisor export-portfolio`. Nothing portfolio-related is ever printed to the job log.
"""
from __future__ import annotations
import base64
import json
import os
import subprocess
import zlib
from datetime import datetime

from . import analysis, data, notify, portfolio, scanner
from .config import DEFAULT_SETTINGS, data_dir

SECRET_LIMIT = 45_000  # GitHub secrets max 48 KB


# ------------------------------------------------------------------ portfolio <-> secret string
def compact_portfolio(pf: dict) -> dict:
    """Only what the analysis needs. No names/PAN/phone exist in pf at all; order history is reduced to ISIN->symbol."""
    sym = {}
    for o in pf.get("stock_orders", []):
        if o.get("isin") and o.get("symbol"):
            sym[o["isin"]] = o["symbol"]
    return {"version": 1, "stocks": pf.get("stocks", []), "stock_lots": pf.get("stock_lots", []),
            "mfs": pf.get("mfs", []), "mf_txns": pf.get("mf_txns", []),
            "stock_orders": [{"isin": k, "symbol": v} for k, v in sym.items()], "sources": pf.get("sources", {})}


def encode_portfolio(pf: dict) -> str:
    raw = json.dumps(compact_portfolio(pf), separators=(",", ":")).encode()
    out = base64.b64encode(zlib.compress(raw, 9)).decode()
    if len(out) > SECRET_LIMIT:
        raise ValueError("Portfolio is too large for a GitHub secret.")
    return out


def decode_portfolio(s: str) -> dict:
    pf = json.loads(zlib.decompress(base64.b64decode(s.strip())))
    base = portfolio.empty_portfolio()
    base.update({k: pf.get(k, base[k]) for k in ("stocks", "stock_lots", "mfs", "mf_txns", "stock_orders", "sources")})
    return base


# ------------------------------------------------------------------ message
def _inr(x: float) -> str:
    return f"₹{abs(x):,.0f}"


def _sgn(x: float) -> str:
    return ("+" if x >= 0 else "-") + _inr(x)


def build_message(scan: dict | None, res: dict | None, now: datetime | None = None) -> str:
    esc = notify.esc
    now = now or data.now_ist()
    L = [f"☀️ <b>Good morning - {now:%a %d %b}</b>"]
    rg = (scan or {}).get("regime") or (res or {}).get("regime") or {}
    if rg.get("known", True) and rg:
        L.append(f"Market: <b>{esc(rg.get('label', '?'))}</b> (Nifty {esc(rg.get('nifty', '?'))}, {esc(rg.get('vs_200dma_pct', '?'))}% vs 200-day). "
                 "Prices below are the last close; the market opens at 9:15.")
    if res:
        t = res["totals"]
        L += ["", f"💼 <b>Your portfolio</b>: {_inr(t['value'])} (total P&amp;L {_sgn(t['pnl'])})"]
        if t.get("day_pnl"):
            L.append(f"Stocks on the last session: {_sgn(t['day_pnl'])}")
        movers = [i for i in res["stocks"] if abs(i.get("day_change_pct") or 0) >= 3 and i["value"] >= 300]
        for i in sorted(movers, key=lambda i: -abs(i["day_change_pct"]))[:4]:
            L.append(f"  {esc(i['name'])}: {i['day_change_pct']:+.1f}% on the day, overall {i['pnl_pct']:+.1f}% - {esc(i['verdict']['action'])}")
        acts = [a for a in res["actions"] if a["priority"] <= 3]
        if acts:
            L += ["", "<b>Needs attention</b>"]
            for a in acts[:5]:
                L.append(f"  {'🔴' if a['priority'] == 1 else '🟠'} {esc(a['text'][:170])}")
        else:
            L += ["", "✅ No action needed on your holdings. Stay with your plan."]
        stale = [i for i in res["stocks"] if (i.get("price_check") or {}).get("status") == "mismatch"]
        if stale:
            L.append("⚠️ Price check failed for: " + esc(", ".join(i["name"] for i in stale)) + " - verify on Groww.")
    buys = (scan or {}).get("buys", [])
    if res and res["totals"]["value"] > 0:  # skip ideas that make no sense for the size of the portfolio
        cap = max(1500.0, 0.25 * res["totals"]["value"])
        buys = [b for b in buys if b["plan"]["price"] <= cap]
    if buys:
        L += ["", "💡 <b>Top ideas</b> (modest statistical edge, always use the stop)"]
        for b in buys[:3]:
            p = b["plan"]
            L.append(f"  <b>{esc(b['symbol'])}</b> conviction {b['confidence']['score']} | price {p['price']} | stop {p['stop_loss']} | target {p['target_1']}")
    elif scan:
        L += ["", "No strong setups today within your budget. Doing nothing is a valid position."]
    L += ["", "<i>Research aid, not advice.</i>"]
    return "\n".join(L)


# ------------------------------------------------------------------ run
def run(ci: bool = False, log=print) -> int:
    try:
        scan = scanner.run_scan(None if ci else None)
        pf = None
        secret = os.environ.get("PORTFOLIO_DATA")
        if secret:
            pf = decode_portfolio(secret)
        elif not ci:
            pf = portfolio.load()
        res = None
        if pf and (pf.get("stocks") or pf.get("mfs")):
            res = analysis.analyze_portfolio(pf, DEFAULT_SETTINGS, scan, with_news=False)
        msg = build_message(scan, res)
        ok = notify.send(msg)
        log(f"Briefing {'sent' if ok else 'NOT sent'} ({len(msg)} chars, portfolio {'included' if res else 'not included'})")  # nothing sensitive
        return 0 if ok else 1
    except Exception as e:
        notify.send(f"⚠️ Morning briefing failed ({type(e).__name__}). Data source may be down; I will try again tomorrow.")
        log(f"Briefing failed: {type(e).__name__}")
        return 1


def export_for_github() -> str:
    pf = portfolio.load()
    if not (pf.get("stocks") or pf.get("mfs")):
        raise SystemExit("Import your Groww files in the dashboard first.")
    s = encode_portfolio(pf)
    if os.name == "nt":
        subprocess.run(["clip"], input=s.encode(), check=True)
        return "Copied to your clipboard. Paste it as the value of a GitHub secret named PORTFOLIO_DATA (see README)."
    p = data_dir() / "portfolio_secret.txt"
    p.write_text(s)
    os.chmod(p, 0o600)
    return f"Saved to {p}. Paste its contents as the GitHub secret PORTFOLIO_DATA, then delete the file."
