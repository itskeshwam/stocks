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

from . import analysis, data, market, notify, portfolio, scanner, signals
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


def build_message(scan: dict | None, res: dict | None, now: datetime | None = None, live: bool = False) -> str:
    """The cloud message. Same one-line-per-idea layout as the PC message; ideas carry a live price check when live=True."""
    esc = notify.esc
    now = now or market.now_ist()
    today = now.date()
    if live:
        L = [f"📲 <b>Update - {now:%a} {now.day} {now:%b}, {now:%I:%M %p}</b>", "Live prices (delayed up to ~15 min). Sell/avoid advice uses the last completed close."]
    else:
        L = [f"☀️ <b>Good morning - {now:%a} {now.day} {now:%b}</b>", "Prices below are the last close. The market opens at 9:15: check the live price before buying (reply <code>hi</code> any time for a live update)."]
    if scan:
        L.append(notify._market_short(scan, today))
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
    buys = signals.rank_for_today((scan or {}).get("buys", []))
    if res and res["totals"]["value"] > 0:  # skip ideas that make no sense for the size of the portfolio
        cap = max(1500.0, 0.25 * res["totals"]["value"])
        buys = [b for b in buys if b["plan"]["price"] <= cap]
    buys = buys[:3]
    if live:
        from . import live as livemod
        livemod.annotate(buys)
    L.append("")
    if buys:
        L.append("💡 <b>Top ideas</b> (modest statistical edge)")
        L += [notify._pick_line(b, i) for i, b in enumerate(buys, 1)]
    elif scan:
        L.append("No strong ideas today within your budget. Doing nothing is a valid position.")
    L += ["", *notify._note(), "Not advice. Always use the stop-loss."]
    return "\n".join(L)


# ------------------------------------------------------------------ run
def run(ci: bool = False, live: bool = False, log=print) -> int:
    try:
        now = market.now_ist()
        if not live and now.weekday() >= 5:
            log("Weekend: nothing sent.")
            return 0
        scan = scanner.run_scan(None)
        pf = None
        secret = os.environ.get("PORTFOLIO_DATA")
        if secret:
            pf = decode_portfolio(secret)
        elif not ci:
            pf = portfolio.load()
        res = None
        if pf and (pf.get("stocks") or pf.get("mfs")):
            res = analysis.analyze_portfolio(pf, DEFAULT_SETTINGS, scan, with_news=False)
        msg = build_message(scan, res, now, live=live)
        ok = notify.send(msg)
        log(f"Briefing {'sent' if ok else 'NOT sent'} ({len(msg)} chars, portfolio {'included' if res else 'not included'})")  # nothing sensitive
        return 0 if ok else 1
    except Exception as e:
        notify.send(f"⚠️ The update failed ({type(e).__name__}). A data source may be down; try again in a few minutes.")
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
