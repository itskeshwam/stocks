"""Single-stock lookup: 'is this good to buy?'"""
from __future__ import annotations
import numpy as np

from . import data, signals
from .analysis import isin_symbol_map, position_info, round_trip_cost
from .config import DEFAULT_SETTINGS


def lookup(query: str, settings: dict | None = None, pf: dict | None = None, own_price: float | None = None,
           own_qty: float | None = None) -> dict:
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    cands = data.find_symbol(query)
    if not cands:
        return {"ok": False, "error": f"Could not find '{query}'. Try the NSE ticker, e.g. RELIANCE or TCS."}
    c = cands[0]
    px = data.get_prices([c["yahoo"], data.BENCH], "2y")
    df = px.get(c["yahoo"])
    if df is None and c["yahoo"].endswith(".NS"):
        alt = data.get_prices([c["yahoo"][:-3] + ".BO"], "2y")
        df = next(iter(alt.values()), None)
    if df is None:
        return {"ok": False, "error": "No price data available for this symbol right now."}
    bd = px.get(data.BENCH)
    bench = bd["Close"] if bd is not None else None
    regime = data.market_regime(bd)
    fund = data.get_fundamentals(c["yahoo"])
    news = data.get_news(c["name"].replace(" Ltd.", "").replace(" Limited", ""))
    a = signals.analyze(df, bench, regime, {"fundamentals": fund, "news": news})
    if not a.get("ok"):
        return a
    a = signals.strip_internal(a)
    total = 0.0
    held = None
    if pf:
        total = sum((m.get("value") or 0) for m in pf.get("mfs", [])) + sum(s["qty"] * (s.get("close_price") or 0) for s in pf.get("stocks", []))
    capital = total + float(cfg.get("capital") or 0)
    plan = a["plan"]
    sizing = None
    if capital > 0 and plan["risk_per_share"] > 0:
        risk_amt = capital * cfg["risk_per_trade_pct"] / 100
        qty = int(min(risk_amt / plan["risk_per_share"], capital * cfg["max_position_pct"] / 100 / plan["price"]))
        if qty >= 1:
            amt = qty * plan["price"]
            sizing = {"qty": qty, "amount": round(amt), "max_loss_at_stop": round(qty * plan["risk_per_share"]),
                      "est_round_trip_cost": round_trip_cost(amt), "rule": f"Risk about {cfg['risk_per_trade_pct']:g}% of your capital (₹{risk_amt:,.0f}) if the stop is hit, "
                                                                           f"and never more than {cfg['max_position_pct']:g}% of the portfolio in one stock."}
        else:
            sizing = {"qty": 0, "note": "Your risk budget is too small for even one share at this stop distance."}
    # does the user already own it? (from the imported portfolio, or typed in)
    position = None
    avg, qty = own_price, own_qty or 1.0
    if avg is None and pf:
        sym_map = isin_symbol_map(pf)
        for h in pf.get("stocks", []):
            if sym_map.get(h["isin"]) == c["symbol"] and h.get("avg_price"):
                avg, qty = float(h["avg_price"]), float(h["qty"])
                break
    if avg and avg > 0:
        position = position_info(a, float(avg), float(qty), cfg, total)
        position["source"] = "typed in" if own_price is not None else "your imported portfolio"
    price_check = None
    try:
        price_check = data.verify_price(c["symbol"], a["price"], a["as_of"])
    except Exception:
        pass
    hist = a["confidence"]["history"]
    s = a["score"]
    conv = a["confidence"]["score"]
    if s >= 25 and conv >= 50:
        verdict = "Looks favourable to BUY (modest edge)"
    elif s >= 25:
        verdict = "Positive trend but low conviction: small position only, or wait for a pullback"
    elif s >= 10:
        verdict = "Mildly positive: wait for a better entry or stronger confirmation"
    elif s > -10:
        verdict = "No clear edge: better to skip"
    elif s > -25:
        verdict = "Leaning negative: avoid new buying"
    else:
        verdict = "Avoid / sell if you own it"
    exp = None
    if hist.get("n"):
        exp = (f"In similar past setups (n={hist['n']:,}), the stock was higher after {hist['horizon_days']} trading days "
               f"{100 * hist['win_rate']:.0f}% of the time (all stocks: {100 * hist['base_rate']:.0f}%), average move {100 * hist['avg_return']:+.1f}%. "
               "That is a small edge, not a promise.")
    if position:
        verdict = f"You own this: {position['action']}"
    if regime.get("bear") and s > 0 and not position:
        verdict += " (market is falling: use a smaller size)"
    return {"ok": True, "symbol": c["symbol"], "name": c["name"], "candidates": cands[1:4], "regime": regime,
            "verdict": verdict, "analysis": a, "sizing": sizing, "position": position, "price_check": price_check, "expectation": exp,
            "fundamentals": fund, "news": news,
            "disclaimer": "Research aid, not investment advice. You can lose money."}
