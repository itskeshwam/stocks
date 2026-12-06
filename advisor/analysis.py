"""Portfolio analysis: per-holding verdicts, allocation checks, tax-aware sell logic, action plan."""
from __future__ import annotations
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

from . import data, signals
from .config import (BROKERAGE_CAP, BROKERAGE_MIN, BROKERAGE_PCT, DEFAULT_SETTINGS, DP_BASE, DP_CHARGE_PER_SELL, EXCHANGE_PCT, GST,
                     SEBI_PCT, STAMP_PCT, STT_PCT)

# Indian tax (equity-oriented), approximate and for guidance only - verify with a tax professional.
STCG_RATE = 0.20          # equity held < 12 months
LTCG_RATE = 0.125         # equity held >= 12 months, on gains above the yearly exemption
LTCG_EXEMPT = 125000
IDEAS_PER_DAY = 3         # stock ideas shown per day (dashboard and Telegram)
EQUITY_LT_DAYS = 365
NONEQUITY_LT_DAYS = 730   # gold/silver/debt fund-of-funds: 24 months


def today() -> date:
    return date.today()


def round_trip_cost(value: float) -> float:
    """Cost to buy then sell `value` rupees of delivery shares on Groww (flat price assumed): brokerage both ways
    (Rs 5 minimum), the Rs 20 depository charge on the sell, exchange/SEBI fees, 18% GST on those, STT both ways, stamp duty on the buy."""
    brok = 2 * max(BROKERAGE_MIN, min(BROKERAGE_CAP, BROKERAGE_PCT * value))
    fees = 2 * (EXCHANGE_PCT + SEBI_PCT) * value
    gst = GST * (brok + DP_BASE + fees)
    return round(brok + DP_BASE + fees + gst + 2 * STT_PCT * value + STAMP_PCT * value, 2)


# ------------------------------------------------------------------ XIRR
def xirr(flows: list[tuple[date, float]]) -> float | None:
    flows = [(d, a) for d, a in flows if a]
    if len(flows) < 2 or not (any(a > 0 for _, a in flows) and any(a < 0 for _, a in flows)):
        return None
    t0 = min(d for d, _ in flows)
    ts = np.array([(d - t0).days / 365.0 for d, _ in flows])
    amt = np.array([a for _, a in flows])

    def npv(r):
        return float(np.sum(amt / (1 + r) ** ts))
    lo, hi = -0.99, 10.0
    try:
        flo, fhi = npv(lo), npv(hi)
        if flo * fhi > 0:
            return None
        for _ in range(200):
            mid = (lo + hi) / 2
            fm = npv(mid)
            if abs(fm) < 1e-7:
                break
            if flo * fm < 0:
                hi = mid
            else:
                lo, flo = mid, fm
        return mid
    except Exception:
        return None


# ------------------------------------------------------------------ helpers
def _d(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def isin_symbol_map(pf: dict) -> dict[str, str]:
    m: dict[str, str] = {}
    for o in pf.get("stock_orders", []):
        if o.get("isin") and o.get("symbol"):
            m[o["isin"]] = o["symbol"]
    try:
        u = data.load_universe()
        for isin, sym in zip(u["ISIN Code"], u["Symbol"]):
            m.setdefault(isin, sym)
    except Exception:
        pass
    return m


def precious(category: str, sub: str) -> bool:
    return (sub or "").lower() in ("gold", "silver") or (category or "").lower() == "commodities"


# ------------------------------------------------------------------ stock verdict
def stock_verdict(a: dict, value: float, pnl_pct: float, pnl_abs: float, days_to_lt: int | None,
                  weight_pct: float, settings: dict, trailing_stop: float | None = None) -> dict:
    s = a["score"]
    conf = a["confidence"]["score"]
    why: list[str] = []
    action, urgency = "HOLD", "low"
    cost = round_trip_cost(value) if value > 0 else 0
    cost_pct = 100 * cost / value if value > 0 else 0

    if s <= -25:
        action, urgency = "SELL", "high" if s <= -40 else "medium"
        why.append(f"The chart is in a clear downtrend (score {s:.0f}). Your buy price does not matter to where it goes next: "
                   "the useful question is 'would I buy this today?' and the answer here is no.")
    elif s <= -10:
        action, urgency = "REDUCE / WATCH", "medium"
        why.append(f"Trend is weak (score {s:.0f}). Do not add more. Set a firm exit if it breaks the stop level.")
    elif s >= 25:
        if pnl_pct < 0:
            action = "HOLD (in loss, trend intact)"
            why.append(f"The chart is still in an uptrend (score {s:.0f}), so there is no chart-based reason to sell at a loss. "
                       "Do not add more while it is below your buy price (that is averaging down).")
        elif weight_pct < settings["max_position_pct"]:
            action = "HOLD / ADD"
            why.append(f"Trend and momentum are positive (score {s:.0f}). Fine to hold; you could add on a pullback.")
        else:
            action = "HOLD"
            why.append(f"Positive trend (score {s:.0f}) but already {weight_pct:.0f}% of your portfolio. Do not add.")
    else:
        why.append(f"No strong edge either way (score {s:.0f}). Holding is reasonable; review if it falls below the stop.")

    price = a["price"]
    if pnl_pct < 0 and action.startswith("HOLD"):
        why.append(f"Reminder: you are down {abs(pnl_pct):.1f}% on this position. The score rates the chart, not your profit: "
                   "a stock can be in an uptrend and still be below the price you paid.")
    if trailing_stop and a["price"] < trailing_stop:
        why.insert(0, f"Price ₹{a['price']:.2f} is below its trailing stop (₹{trailing_stop:.2f} = 6-month high minus 3 x ATR): the uptrend that justified holding has broken.")
        if action in ("HOLD", "HOLD / ADD", "REDUCE / WATCH"):
            action, urgency = ("SELL", "medium") if s < 10 else ("REDUCE / WATCH", "medium")
    # historical context for honesty
    h = a["confidence"]["history"]
    if h.get("n") and action in ("SELL", "REDUCE / WATCH"):
        why.append(f"Honest context: stocks with this kind of score were still higher 20 trading days later {100*h['win_rate']:.0f}% of the time "
                   f"(all stocks {100*h['base_rate']:.0f}%). The case for selling is mainly opportunity cost and risk control, not a guarantee it keeps falling.")
    # tax-aware nuance
    if pnl_abs > 0 and days_to_lt is not None and 0 < days_to_lt <= 60 and s > -40:
        why.append(f"It becomes long-term in {days_to_lt} days: selling after that cuts tax on the gain from 20% to 12.5% (and the first "
                   "₹1.25 lakh of yearly long-term gains is tax-free). Waiting is usually worth it unless the trend breaks hard.")
        if action == "SELL":
            action = "REDUCE / WATCH"
    if pnl_abs < 0 and action in ("SELL", "REDUCE / WATCH"):
        why.append("Selling at a loss is not wasted: a capital loss can be set off against capital gains in the same year and carried "
                   "forward for 8 years (you must file your return on time to carry it forward).")
    if value > 0 and cost_pct >= 4:
        why.append(f"Tiny position: about ₹{cost:.0f} of charges ({cost_pct:.0f}% of its value) to buy and sell. "
                   "For positions this small, trading in and out costs a lot - prefer fewer, larger, longer holds.")
    if weight_pct > settings["max_position_pct"] and "HOLD" in action:
        why.append(f"Concentration: {weight_pct:.0f}% of your portfolio is in this one stock (limit {settings['max_position_pct']:.0f}%).")
    return {"action": action, "urgency": urgency, "why": why, "est_round_trip_cost": cost}


def position_info(a: dict, avg_price: float, qty: float, cfg: dict, total: float = 0.0) -> dict:
    """What the analysis means for someone who ALREADY owns the stock at avg_price."""
    price = a["price"]
    value, cost = price * qty, avg_price * qty
    pnl, pnl_pct = value - cost, 100 * (price / avg_price - 1)
    v = stock_verdict(a, value, pnl_pct, pnl, None, 100 * value / total if total else 0, cfg)
    stop = a["plan"]["stop_loss"]
    stop_dist = 100 * (price - stop) / price
    swing = 100 * a["plan"]["atr"] / price
    week = swing * 2.2
    lines = []
    if pnl < 0:
        lines.append(f"You bought at ₹{avg_price:,.2f}; it is ₹{price:,.2f} now, so you are down {abs(pnl_pct):.1f}% (₹{abs(pnl):,.0f}).")
        if a["score"] >= 10:
            tone = "within a normal one-week range" if abs(pnl_pct) <= week else "larger than a normal one-week move"
            lines.append(f"This stock typically swings about ±{swing:.1f}% a day (±{week:.0f}% over a week), so this dip is {tone}.")
    else:
        lines.append(f"You are up {pnl_pct:.1f}% (₹{pnl:,.0f}) on this position.")
    lines.append(f"Exit rule: sell if it closes below ₹{stop:,.2f} ({stop_dist:.1f}% under today's price). Until then the plan is to hold; do not decide on one red day.")
    return {"qty": qty, "avg_price": round(avg_price, 2), "value": round(value, 2), "pnl": round(pnl, 2), "pnl_pct": round(pnl_pct, 1),
            "stop": stop, "stop_distance_pct": round(stop_dist, 1), "daily_swing_pct": round(swing, 1),
            "action": v["action"], "urgency": v["urgency"], "why": lines + v["why"]}


def mf_verdict(a: dict | None, item: dict, sip: dict | None, over_cap: float, cap_pct: float, is_metal: bool) -> dict:
    why: list[str] = []
    if a is None:
        return {"action": "NO DATA", "urgency": "low", "why": ["Could not fetch NAV history for this fund."], "sip": "unknown"}
    s = a["score"]
    action, urgency, sip_advice = "HOLD", "low", "Continue" if sip else "n/a"
    if s <= -25:
        action = "EXIT / SWITCH" if (is_metal and over_cap > 0) else "PAUSE SIP / REVIEW"
        urgency = "high" if (is_metal and over_cap > 0) else "medium"
        sip_advice = "Pause - it is buying into a falling trend" if sip else "n/a"
        why.append(f"The fund's trend is down (score {s:.0f}): it is below its 200-day average and still falling. Adding more now is 'catching a falling knife'; "
                   "averaging down only works when the trend turns.")
    elif s <= -10:
        action, urgency = "HOLD - DO NOT ADD", "medium"
        sip_advice = "Reduce or pause the SIP until the trend recovers" if sip else "n/a"
        why.append(f"Trend is weak (score {s:.0f}). Hold what you have but avoid adding until it stabilises.")
    elif s >= 25:
        action = "HOLD / CONTINUE SIP"
        why.append(f"Trend is positive (score {s:.0f}). Continue the SIP.")
    else:
        why.append(f"Neutral trend (score {s:.0f}). Continue as planned.")
    if is_metal and over_cap > 0:
        why.append(f"Gold + silver are {over_cap + cap_pct:.0f}% of your total portfolio; the sensible cap is about {cap_pct:.0f}%. "
                   "Precious metals are a hedge, not a growth engine: they can stay flat or fall for years.")
        if action.startswith("HOLD"):
            action, urgency = "TRIM (over-allocated)", "medium"
    if item.get("pnl", 0) < 0 and ("EXIT" in action or "TRIM" in action):
        why.append("Realising the loss is allowed to offset other capital gains (carry forward 8 years). Switching to a diversified equity "
                   "fund keeps you invested without staying stuck in the same asset.")
    return {"action": action, "urgency": urgency, "why": why, "sip": sip_advice}


# ------------------------------------------------------------------ detect SIPs
def detect_sip(txns: list[dict], scheme: str) -> dict | None:
    buys = sorted([t for t in txns if t["scheme"] == scheme and t["type"] in ("PURCHASE", "SIP")], key=lambda t: t["date"])
    if len(buys) < 3:
        return None
    recent = [t for t in buys if (today() - _d(t["date"])).days <= 125]
    if len(recent) < 3:
        return None
    amts = sorted(t["amount"] for t in recent if t["amount"])
    typical = amts[len(amts) // 2] if amts else None
    return {"monthly_amount": typical, "last_date": buys[-1]["date"], "n_recent": len(recent)}


def mf_xirr(txns: list[dict], scheme: str, current_value: float) -> float | None:
    flows = []
    for t in txns:
        if t["scheme"] != scheme or not t.get("amount"):
            continue
        flows.append((_d(t["date"]), -t["amount"] if t["type"] in ("PURCHASE", "SIP", "SWITCH IN") else t["amount"]))
    flows.append((today(), current_value))
    return xirr(flows)


def metal_name(sub: str) -> str:
    return (sub or "").title()


def switch_review(pf: dict, navs: dict[str, pd.DataFrame | None]) -> list[dict]:
    """Detect 'redeem fund A, then buy other funds within 10 days' and compare outcomes since."""
    out = []
    tx = sorted(pf.get("mf_txns", []), key=lambda t: t["date"])
    for r in [t for t in tx if t["type"] in ("REDEEM", "REDEMPTION") and t.get("amount", 0) and t["amount"] >= 5000]:
        d0 = _d(r["date"])
        buys = [t for t in tx if t["type"] in ("PURCHASE", "SIP") and t["scheme"] != r["scheme"]
                and 0 <= (_d(t["date"]) - d0).days <= 10 and (t.get("amount") or 0) >= 2000]
        if not buys:
            continue
        nav_a = navs.get(r["scheme"])
        if nav_a is None or nav_a.empty:
            continue
        old_now = r["units"] * float(nav_a["Close"].iloc[-1])
        new_cost = sum(b["amount"] for b in buys)
        new_now = 0.0
        for b in buys:
            n = navs.get(b["scheme"])
            if n is None or n.empty:
                new_now = None
                break
            new_now += b["units"] * float(n["Close"].iloc[-1])
        if new_now is None:
            continue
        scale = min(1.0, r["amount"] / new_cost) if new_cost else 1
        out.append({"date": r["date"], "sold": r["scheme"], "sold_amount": round(r["amount"]),
                    "bought": sorted({b["scheme"] for b in buys}), "bought_amount": round(new_cost),
                    "sold_fund_value_if_held": round(old_now), "new_funds_value_now": round(new_now),
                    "difference": round(new_now - old_now)})
    return out


# ------------------------------------------------------------------ main
def analyze_portfolio(pf: dict, settings: dict | None = None, scan: dict | None = None, with_news: bool = True) -> dict:
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    # Score on COMPLETED days only: at 09:20 Yahoo's bar for today is a few minutes old (tiny volume, opening price).
    bench_df = data.drop_partial_bar(data.get_prices([data.BENCH], "2y").get(data.BENCH))
    bench = bench_df["Close"] if bench_df is not None else None
    regime = data.market_regime(bench_df)
    sym_map = isin_symbol_map(pf)

    # ---------------- stocks
    stock_items: list[dict] = []
    yahoo_syms = {}
    for h in pf.get("stocks", []):
        sym = sym_map.get(h["isin"])
        yahoo_syms[h["isin"]] = (sym + ".NS") if sym else None
    px = data.get_prices([y for y in yahoo_syms.values() if y], "2y")
    try:
        official = data.official_closes()
    except Exception:
        official = None
    for h in pf.get("stocks", []):
        y = yahoo_syms[h["isin"]]
        df = px.get(y) if y else None
        if df is None and y:  # try BSE
            alt = data.get_prices([y.replace(".NS", ".BO")], "2y")
            df = next(iter(alt.values()), None)
        lots = [l for l in pf.get("stock_lots", []) if l.get("isin") == h["isin"]]
        price = float(df["Close"].iloc[-1]) if df is not None and len(df) else (h.get("close_price") or 0)
        value = price * h["qty"]
        cost = h.get("buy_value") or (h["qty"] * (h.get("avg_price") or 0))
        pnl = value - cost
        pnl_pct = 100 * pnl / cost if cost else 0
        # tax lots
        days_to_lt, st_gain, lt_gain = None, 0.0, 0.0
        for l in lots:
            if not l.get("date"):
                continue
            held = (today() - _d(l["date"])).days
            gain = (price - (l.get("price") or 0)) * (l.get("qty") or 0)
            if held >= EQUITY_LT_DAYS:
                lt_gain += gain
            else:
                st_gain += gain
                rem = EQUITY_LT_DAYS - held
                days_to_lt = rem if days_to_lt is None else min(days_to_lt, rem)
        extras = {}
        if df is not None and h.get("name") and with_news and not h["name"].upper().startswith("HDFCAMC"):
            f = data.get_fundamentals(y) if y else None
            n = data.get_news(h["name"].title().replace(" Ltd", "").replace(" Limited", "")) if with_news else None
            extras = {"fundamentals": f, "news": n}
        sdf = data.drop_partial_bar(df) if df is not None else None   # completed days only, see above
        a = signals.analyze(sdf, bench, regime, extras) if sdf is not None else {"ok": False, "error": "No price data found for this symbol."}
        trail = None
        if sdf is not None and a.get("ok"):
            since = sdf.index[-120]
            hh = float(sdf["Close"].loc[since:].max())
            trail = round(hh - 3 * a["plan"]["atr"], 2)
        item: dict[str, Any] = {"kind": "stock", "name": h["name"].title(), "symbol": (y or "").replace(".NS", ""), "qty": h["qty"],
                                "avg_price": h.get("avg_price"), "price": round(price, 2), "value": round(value, 2),
                                "invested": round(cost, 2), "pnl": round(pnl, 2), "pnl_pct": round(pnl_pct, 1),
                                "short_term_gain": round(st_gain, 2), "long_term_gain": round(lt_gain, 2), "days_to_long_term": days_to_lt, "trailing_stop": trail}
        if a.get("ok"):
            item["day_change_pct"] = a["day_change_pct"]
            item["day_pnl"] = round(h["qty"] * (a["price"] - a["prev_close"]), 2)
        item["analysis"] = a
        if df is not None and len(df):
            try:
                item["price_check"] = data.verify_price((y or "").replace(".NS", ""), price, df.index[-1], official)
            except Exception:
                item["price_check"] = None
        stock_items.append(item)

    # ---------------- mutual funds
    mf_items: list[dict] = []
    navs: dict[str, Any] = {}
    for m in pf.get("mfs", []):
        r = data.resolve_mf(m["scheme"])
        nav = data.mf_nav_history(r["code"]) if r else None
        navs[m["scheme"]] = nav
        mf_items.append({"_m": m, "_r": r, "_nav": nav})
    for t in pf.get("mf_txns", []):  # funds that were fully sold (for switch review)
        if t["scheme"] not in navs:
            r = data.resolve_mf(t["scheme"])
            navs[t["scheme"]] = data.mf_nav_history(r["code"]) if r else None

    total_stock = sum(i["value"] for i in stock_items)
    total_mf = sum((m["_m"].get("value") or 0) for m in mf_items)
    total = total_stock + total_mf
    metals_value = sum((m["_m"].get("value") or 0) for m in mf_items if precious(m["_m"]["category"], m["_m"]["sub_category"]))
    metals_pct = 100 * metals_value / total if total else 0
    over_cap = max(0.0, metals_pct - cfg["max_precious_metals_pct"])

    mf_out = []
    for it in mf_items:
        m, nav = it["_m"], it["_nav"]
        a = signals.analyze(nav, None, regime) if nav is not None and len(nav) >= signals.MIN_ROWS else None
        if a is None and nav is not None and len(nav):
            a = {"ok": False}
        if a is not None and not a.get("ok"):
            a = None
        value = m.get("value") or 0
        pnl = value - (m.get("invested") or 0)
        sip = detect_sip(pf.get("mf_txns", []), m["scheme"])
        metal = precious(m["category"], m["sub_category"])
        v = mf_verdict(a, {"pnl": pnl}, sip, over_cap if metal else 0, cfg["max_precious_metals_pct"], metal)
        perf = {}
        if nav is not None and len(nav) > 260:
            c = nav["Close"]
            perf = {"ret_1m": round(100 * (c.iloc[-1] / c.iloc[-22] - 1), 1), "ret_3m": round(100 * (c.iloc[-1] / c.iloc[-64] - 1), 1),
                    "ret_1y": round(100 * (c.iloc[-1] / c.iloc[-253] - 1), 1),
                    "from_peak_pct": round(100 * (c.iloc[-1] / c.tail(252).max() - 1), 1)}
        x = mf_xirr(pf.get("mf_txns", []), m["scheme"], value)
        mf_out.append({"kind": "mf", "name": m["scheme"].replace(" Direct Plan Growth", "").replace(" Direct Growth", ""),
                       "category": m["category"], "sub_category": m["sub_category"], "units": m["units"],
                       "invested": m.get("invested"), "value": round(value, 2), "pnl": round(pnl, 2),
                       "pnl_pct": round(100 * pnl / m["invested"], 1) if m.get("invested") else None,
                       "xirr_pct": round(100 * x, 1) if x is not None else None,
                       "is_precious_metal": metal, "sip": sip, "performance": perf, "analysis": a, "verdict": v,
                       "matched_fund": (it["_r"] or {}).get("name"),
                       "nav_date": str(nav.index[-1].date()) if nav is not None and len(nav) else None})

    # stock verdicts (need weights)
    for it in stock_items:
        a = it["analysis"]
        if a.get("ok"):
            it["verdict"] = stock_verdict(a, it["value"], it["pnl_pct"], it["pnl"], it["days_to_long_term"],
                                          100 * it["value"] / total if total else 0, cfg, it.get("trailing_stop"))
        else:
            it["verdict"] = {"action": "NO DATA", "urgency": "low", "why": [a.get("error", "No data.")], "est_round_trip_cost": 0}

    # ---------------- allocation + actions
    alloc = {"stocks": round(total_stock, 2), "mutual_funds": round(total_mf, 2),
             "precious_metals": round(metals_value, 2), "precious_metals_pct": round(metals_pct, 1),
             "precious_metals_cap_pct": cfg["max_precious_metals_pct"], "total": round(total, 2)}
    actions, freed_now, freed_monthly = [], 0.0, 0.0
    tiny_limit = max(300.0, 0.01 * total)
    tiny_sells = []
    for it in stock_items:
        v = it["verdict"]
        if v["action"] == "SELL":
            if it["value"] < tiny_limit:
                tiny_sells.append(it)
                continue
            freed_now += it["value"]
            actions.append({"priority": 1 if v["urgency"] == "high" else 2, "type": "SELL", "target": it["name"],
                            "text": f"Sell {it['qty']:g} shares of {it['name']} (~₹{it['value']:.0f}). P&L {it['pnl']:+.0f} ({it['pnl_pct']:+.0f}%).",
                            "why": v["why"][:2]})
        elif v["action"] == "REDUCE / WATCH":
            actions.append({"priority": 3, "type": "WATCH", "target": it["name"],
                            "text": f"Watch {it['name']}: weak trend. Do not add; exit if it makes a new low.", "why": v["why"][:1]})
    if tiny_sells:
        val = sum(i["value"] for i in tiny_sells)
        chg = sum(i["verdict"].get("est_round_trip_cost", 0) for i in tiny_sells)
        # selling only costs the sell-side charge (~DP fee); report that
        sell_chg = DP_CHARGE_PER_SELL * len(tiny_sells)
        freed_now += max(val - sell_chg, 0)
        actions.append({"priority": 4, "type": "CLEANUP", "target": ", ".join(i["name"] for i in tiny_sells),
                        "text": f"Optional clean-up: {len(tiny_sells)} tiny weak positions ({', '.join(i['name'] for i in tiny_sells)}) are worth only ₹{val:.0f} in total. "
                                f"Selling costs about ₹{sell_chg:.0f} in charges; the effect on your portfolio is tiny either way. Do it only if you want a simpler portfolio.",
                        "why": ["Their trends are weak, but at this size neither a win nor a loss matters. Realised losses can offset capital gains."]})
    # precious metals: sell only what is needed to reach the cap, weakest trend first
    metal_sell = {}
    if over_cap > 0:
        need = metals_value - cfg["max_precious_metals_pct"] / 100 * total
        for it in sorted([m for m in mf_out if m["is_precious_metal"]], key=lambda m: (m["analysis"] or {}).get("score", 0)):
            amt = min(it["value"], max(need, 0))
            if amt > 1 and it["verdict"]["action"].startswith(("EXIT", "TRIM")):
                metal_sell[it["name"]] = amt
                need -= amt
    for it in mf_out:
        v = it["verdict"]
        if v["action"].startswith(("EXIT", "TRIM")):
            amt = metal_sell.get(it["name"], it["value"] if not it["is_precious_metal"] else 0)
            if amt > 1:
                freed_now += amt
                full = amt >= it["value"] * 0.98
                extra = [] if not it["is_precious_metal"] else [
                    "Check the exit load on Groww before confirming: some funds charge a small fee on units held for less than a few weeks.",
                    "A loss on a gold/silver fund is a short-term capital loss if held under 24 months. It can offset any capital gains this year and carry forward 8 years."]
                actions.append({"priority": 1, "type": "SELL", "target": it["name"],
                                "text": f"{'Sell all of' if full else 'Trim'} {it['name']}: redeem about ₹{amt:,.0f}" + ("" if full else f" (keep ~₹{it['value'] - amt:,.0f}).") + " Stop its SIP.",
                                "why": v["why"][:2] + extra})
            else:
                actions.append({"priority": 2, "type": "SIP", "target": it["name"],
                                "text": f"Keep the remaining {it['name']} but stop adding. If its trend is still down at your next review, exit the rest.", "why": v["why"][:1]})
        if it["sip"] and ("Pause" in v["sip"] or "Reduce" in v["sip"]):
            freed_monthly += it["sip"]["monthly_amount"] or 0
            actions.append({"priority": 2, "type": "SIP", "target": it["name"],
                            "text": f"{v['sip']}: {it['name']} (₹{it['sip']['monthly_amount']:.0f}/month).", "why": v["why"][:1]})
    actions.sort(key=lambda a: a["priority"])

    ideas = redeploy_ideas(scan, cfg, total, freed_now, freed_monthly, {i["symbol"] for i in stock_items})
    if freed_monthly > 0 or freed_now > 0:
        ideas["core_suggestion"] = ("For the part you don't want to pick stocks for, a low-cost Nifty 50 index fund (or the diversified multi-cap fund you held earlier) "
                                    f"is the usual home for redirected SIP money (about ₹{freed_monthly:,.0f}/month freed). Equity funds can also fall: keep the horizon at 5+ years.")
    insights = []
    if over_cap > 0:
        insights.append(f"Gold + silver make up {metals_pct:.0f}% of your total portfolio (suggested cap {cfg['max_precious_metals_pct']:.0f}%). "
                        "That is a very concentrated bet on two correlated commodities.")
    try:
        for sw in switch_review(pf, navs):
            direction = "ahead of" if sw["difference"] >= 0 else "behind"
            insights.append(
                f"Switch check: on {sw['date']} you sold {sw['sold']} (₹{sw['sold_amount']:,}) and within 10 days bought "
                f"{', '.join(sw['bought'])} (₹{sw['bought_amount']:,}). Had that fund simply been kept, it would be worth about "
                f"₹{sw['sold_fund_value_if_held']:,} today versus ₹{sw['new_funds_value_now']:,} for the new purchases, so you are "
                f"₹{abs(sw['difference']):,} {direction} the do-nothing alternative. Judge each switch on this kind of evidence, not on the headline loss of one fund.")
    except Exception:
        pass
    small = [i for i in stock_items if i["value"] < 500]
    if len(small) >= 3:
        insights.append(f"{len(small)} of your stocks are under ₹500 each. At this size charges eat a large share of any gain, and they cannot "
                        "move the needle on your total. Fewer, higher-quality positions (or an index fund) work better.")

    return {"as_of": str(today()), "regime": regime, "allocation": alloc,
            "totals": {"day_pnl": round(sum(i.get("day_pnl", 0) for i in stock_items), 2), "value": round(total, 2), "invested": round(sum(i["invested"] for i in stock_items) + sum((m['invested'] or 0) for m in mf_out), 2),
                       "pnl": round(sum(i["pnl"] for i in stock_items) + sum(m["pnl"] for m in mf_out), 2)},
            "stocks": [_clean(i) for i in stock_items], "mutual_funds": [_clean(i) for i in mf_out],
            "actions": actions, "redeploy": ideas, "insights": insights,
            "disclaimer": "Research aid, not investment advice. Markets are uncertain; you can lose money. Verify tax points with a professional."}


def _clean(i: dict) -> dict:
    out = dict(i)
    if isinstance(out.get("analysis"), dict):
        out["analysis"] = signals.strip_internal(out["analysis"])
    return out


def redeploy_ideas(scan: dict | None, cfg: dict, total: float, freed_now: float, freed_monthly: float, held: set[str]) -> dict:
    """Where freed money could go, sized so one idea risks only `risk_per_trade_pct` of capital."""
    capital = total + float(cfg.get("capital") or 0)
    budget = freed_now + float(cfg.get("capital") or 0)
    sat = 0.4 * budget
    res = {"freed_now": round(freed_now), "freed_monthly": round(freed_monthly), "budget": round(budget), "picks": [], "note": "",
           "core_amount": round(budget - sat), "satellite_budget": round(sat),
           "split_note": "Suggested split: ~60% in a broad index fund (the core), at most ~40% in individual stock ideas (the satellite)."}
    if not scan or not scan.get("buys"):
        res["note"] = "Run a market scan to get specific ideas."
        return res
    if scan.get("regime", {}).get("bear"):
        res["note"] = "The broad market is in a downtrend. Staying partly in cash and deploying slowly is reasonable."
    risk_budget = capital * cfg["risk_per_trade_pct"] / 100
    pos_cap = capital * cfg["max_position_pct"] / 100

    cands = []  # (rank, scan entry): buyable-now stocks first, then the 'wait for a dip' ones; held stocks and unusable plans dropped
    for rank, b in enumerate(signals.rank_for_today(scan["buys"])):
        p = b.get("plan") or {}
        if b["symbol"] not in held and (p.get("risk_per_share") or 0) > 0 and (p.get("price") or 0) > 0:
            cands.append((rank, b))

    def max_qty(b):  # what the 1%-risk rule and the max-position limit allow, ignoring the budget
        p = b["plan"]
        return int(min(risk_budget / p["risk_per_share"], pos_cap / p["price"]))

    chosen: dict[str, int] = {}   # symbol -> qty
    remaining = sat
    # Pass 1 - aim for exactly IDEAS_PER_DAY ideas: split what is left across the open slots so buying all of them
    # stays inside the satellite budget.
    skipped = []
    for rank, b in cands:
        slots_left = IDEAS_PER_DAY - len(chosen)
        if slots_left <= 0 or remaining <= 0:
            break
        qty = min(max_qty(b), int(remaining / slots_left / b["plan"]["price"]))
        if qty >= 1:
            chosen[b["symbol"]] = qty
            remaining -= qty * b["plan"]["price"]
        else:
            skipped.append((rank, b))
    # Pass 2 - a stock too pricey for its slot can still be worth 1 share if the real remaining budget covers it.
    for rank, b in skipped:
        if len(chosen) >= IDEAS_PER_DAY:
            break
        if max_qty(b) >= 1 and b["plan"]["price"] <= remaining:
            chosen[b["symbol"]] = 1
            remaining -= b["plan"]["price"]
    # Pass 3 - fewer than N ideas leaves budget idle: scale the chosen ones up toward the risk / position limits.
    if 0 < len(chosen) < IDEAS_PER_DAY:
        for rank, b in cands:
            q = chosen.get(b["symbol"])
            if q:
                add = min(max_qty(b) - q, int(remaining / b["plan"]["price"]))
                if add > 0:
                    chosen[b["symbol"]] = q + add
                    remaining -= add * b["plan"]["price"]

    for rank, b in cands:  # keep the ranking order
        qty = chosen.get(b["symbol"])
        if not qty:
            continue
        p = b["plan"]
        amt = qty * p["price"]
        cost = round_trip_cost(amt)
        res["picks"].append({"symbol": b["symbol"], "name": b["name"], "qty": qty, "amount": round(amt), "price": p["price"], "stop": p["stop_loss"],
                             "target": p["target_1"], "max_loss": round(qty * p["risk_per_share"]), "confidence": b["confidence"]["score"],
                             "score": b["score"], "est_cost": cost, "cost_pct": round(100 * cost / amt, 1) if amt else None})
    if not res["picks"] and not res["note"]:
        res["note"] = "No scanned idea fits your budget and risk limits right now."
    return res
