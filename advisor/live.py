"""Live-price check for ideas.

Every message is built on the last COMPLETED close. If you read it at 12:30 the stock may already be well above the
price in the message. This compares the live price with each idea's buy zone and says plainly whether it is still OK.
"""
from __future__ import annotations
from . import data

CHASE_TOLERANCE = 0.005     # 0.5% above the top of the zone still counts as inside it


def live_price(symbol: str) -> float | None:
    try:
        import yfinance as yf
        v = yf.Ticker(data.to_yahoo(symbol)).fast_info.get("lastPrice")
        v = float(v) if v is not None else None
        return v if v and v > 0 else None
    except Exception:
        return None


def classify(ref_close: float, zone: tuple[float, float], live: float) -> dict:
    lo, hi = float(zone[0]), float(zone[1])
    pct = 100 * (live / ref_close - 1) if ref_close else 0.0
    if abs(pct) < 0.05:
        return {"status": "same", "price": round(live, 2), "pct": round(pct, 2), "text": ""}
    if live > hi * (1 + CHASE_TOLERANCE):
        over = 100 * (live / hi - 1)
        return {"status": "ran_up", "price": round(live, 2), "pct": round(pct, 2),
                "text": f"⚠️ NOW {live:.2f} ({pct:+.1f}% since the close), {over:.1f}% above your limit: do not chase it, wait for {lo:.2f}-{hi:.2f} or skip"}
    if live < lo * (1 - CHASE_TOLERANCE):
        return {"status": "dipped", "price": round(live, 2), "pct": round(pct, 2),
                "text": f"NOW {live:.2f} ({pct:+.1f}%): below the zone, check the news first (a stock can fall for a reason)"}
    return {"status": "in_zone", "price": round(live, 2), "pct": round(pct, 2), "text": f"✅ NOW {live:.2f} ({pct:+.1f}%): still inside the buy zone"}


def annotate(ideas: list[dict], price_fn=None) -> int:
    """Attach b['live'] to each idea that has a buy zone. Never raises. Returns how many were checked."""
    price_fn = price_fn or live_price
    n = 0
    for b in ideas:
        try:
            p = b.get("plan") or {}
            z = p.get("entry_zone")
            ref = p.get("price")
            if not z or not ref:
                continue
            live = price_fn(b["symbol"])
            if live is None:
                continue
            b["live"] = classify(float(ref), (z[0], z[1]), live)
            n += 1
        except Exception:
            continue
    return n
