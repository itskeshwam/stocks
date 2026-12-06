"""Stocks the user reports buying in Telegram: a trailing stop-loss that only ever moves UP, and plain keep/sell advice.

The Groww export remains the source of truth: once a tracked stock shows up in the imported holdings it is dropped
from here, because the portfolio analysis then looks after it.
"""
from __future__ import annotations
import html
import re
from datetime import date

import pandas as pd

from . import data, signals, vault
from .config import data_dir
from .guide import price as _p, tick


def price(x):
    """A price the user will TYPE into Groww for a stop: shown rounded DOWN to the NSE Rs 0.05 grid."""
    return _p(tick(x, up=False)) if x is not None else "?"

SYMBOL_RE = re.compile(r"^[A-Z0-9&-]{1,20}$")
TRAIL_ATR = 3.0       # trailing stop = highest close since you bought - 3 x ATR (same rule as the stock plan)
WEAK_SCORE = -25      # trend score at or below this = "consider selling"
RAISE_MIN_PCT = 1.0   # only tell the user to move the stop when it rises by at least this much


def _path():
    return data_dir() / "tracked.sav"


def load() -> list[dict]:
    try:
        raw = vault.read_json(_path(), [])
    except (OSError, ValueError):
        return []
    out = []
    for p in raw if isinstance(raw, list) else []:
        try:
            out.append({**p, "symbol": str(p["symbol"]), "qty": int(p["qty"]), "buy_price": float(p["buy_price"]), "bought": str(p["bought"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def save(positions: list[dict]) -> None:
    vault.write_json(_path(), positions)


def clean_symbol(text: str) -> str | None:
    s = (text or "").strip().upper()
    s = s[:-3] if s.endswith(".NS") else s
    return s if SYMBOL_RE.match(s) else None


def _frames(symbols: list[str]):
    yahoo = {s: data.to_yahoo(s) for s in symbols}
    px = {k: data.drop_partial_bar(v) for k, v in data.get_prices(list(yahoo.values()) + [data.BENCH], "2y").items()}
    bench = px.get(data.BENCH)
    return yahoo, px, (bench["Close"] if bench is not None else None)


def plan_for(symbol: str, scan: dict | None = None) -> dict | None:
    """Initial stop / targets for a stock: from today's scan if it is there, otherwise computed from its price history."""
    for b in (scan or {}).get("buys", []):
        if b.get("symbol") == symbol and b.get("plan"):
            p = b["plan"]
            return {"stop": p["stop_loss"], "target1": p.get("target_1"), "target2": p.get("target_2"), "price": p.get("price")}
    try:
        yahoo, px, bench = _frames([symbol])
        df = px.get(yahoo[symbol])
        a = signals.analyze(df, bench) if df is not None else {"ok": False}
        if a.get("ok"):
            p = a["plan"]
            return {"stop": p["stop_loss"], "target1": p.get("target_1"), "target2": p.get("target_2"), "price": p.get("price")}
    except Exception:
        pass
    return None


def add(symbol: str, qty: int, buy_price: float, today: date, scan: dict | None = None) -> dict:
    """Record a purchase (merging with an existing position in the same stock). Returns the stored position."""
    positions = load()
    plan = plan_for(symbol, scan) or {}
    cur = next((p for p in positions if p["symbol"] == symbol), None)
    if cur:
        tot = cur["qty"] + qty
        cur["buy_price"] = round((cur["buy_price"] * cur["qty"] + buy_price * qty) / tot, 2)
        cur["qty"] = tot
        if plan.get("stop") and plan["stop"] < buy_price:
            cur["stop"] = max(cur.get("stop") or 0, round(plan["stop"], 2))
        pos = cur
    else:
        stop = plan.get("stop")
        if stop and stop >= buy_price:           # a stop above what you paid is meaningless: fall back to 7% below
            stop = None
        pos = {"symbol": symbol, "qty": qty, "buy_price": round(buy_price, 2), "bought": today.isoformat(),
               "stop": round(stop, 2) if stop else round(buy_price * 0.93, 2), "initial_stop": round(stop, 2) if stop else round(buy_price * 0.93, 2),
               "target1": plan.get("target1"), "target2": plan.get("target2"), "high": round(buy_price, 2), "target_alerted": False}
        positions.append(pos)
    save(positions)
    return pos


def remove(symbol: str, qty: int | None = None) -> dict | None:
    """Stop tracking (all, or reduce by qty). Returns the position as it was, or None if it was not tracked."""
    positions = load()
    cur = next((p for p in positions if p["symbol"] == symbol), None)
    if not cur:
        return None
    before = dict(cur)
    if qty is not None and 0 < qty < cur["qty"]:
        cur["qty"] -= qty
    else:
        positions.remove(cur)
    save(positions)
    return before


def review(positions: list[dict]) -> tuple[list[dict], list[dict]]:
    """Judge each tracked stock on completed daily bars. Returns (results, updated_positions); nothing is saved here."""
    if not positions:
        return [], []
    yahoo, px, bench = _frames([p["symbol"] for p in positions])
    results, updated = [], []
    for p in positions:
        p = dict(p)
        df = px.get(yahoo[p["symbol"]])
        if df is None or len(df) < 30:
            results.append({"symbol": p["symbol"], "status": "NO_DATA", "pos": p})
            updated.append(p)
            continue
        last = float(df["Close"].iloc[-1])
        try:
            since = df["Close"].loc[pd.Timestamp(p["bought"]):]
            hi = float(since.max()) if len(since) else last      # bought after the last bar (e.g. over a weekend): no bar yet
        except (ValueError, KeyError, TypeError):
            hi = last
        if hi != hi:                                              # NaN guard: never write NaN into the saved position
            hi = last
        hi = max(hi, float(p.get("high") or 0), p["buy_price"])
        a = signals.analyze(df, bench)
        atr = a["plan"]["atr"] if a.get("ok") else None
        score = a.get("score") if a.get("ok") else None
        stop = float(p.get("stop") or 0)
        new_stop = stop
        if atr:
            trail = hi - TRAIL_ATR * atr
            if trail > stop and trail < last:
                new_stop = round(trail, 2)
        raised = stop > 0 and new_stop >= stop * (1 + RAISE_MIN_PCT / 100)
        if last <= stop:
            status = "SELL"
        elif score is not None and score <= WEAK_SCORE:
            status = "WEAK"
        elif p.get("target1") and last >= p["target1"] and not p.get("target_alerted"):
            status = "TARGET"
            if p["buy_price"] > new_stop and p["buy_price"] < last:     # lock in at least break-even, never lower an existing stop
                new_stop = round(p["buy_price"], 2)
                raised = new_stop > stop
        else:
            status = "HOLD"
        res = {"symbol": p["symbol"], "status": status, "last": last, "pnl_pct": 100 * (last / p["buy_price"] - 1), "stop": stop,
               "new_stop": new_stop if raised else stop, "raised": raised, "score": score, "pos": dict(p)}
        results.append(res)
        p["high"] = round(hi, 2)
        if raised:
            p["stop"] = new_stop
        if status == "TARGET":
            p["target_alerted"] = True
        updated.append(p)
    return results, updated


def merge_review(current: list[dict], updated: list[dict], drop=frozenset()) -> list[dict]:
    """Apply a review's changes to the CURRENT saved positions (a `bought`/`sold` reply may have changed them while the review ran).

    Only stop, high and target_alerted are taken from the review, and never in a way that lowers a stop or loses a flag.
    Positions in `drop` (now part of the imported Groww holdings) are removed.
    """
    upd = {p["symbol"]: p for p in updated}
    out = []
    for p in current:
        if p["symbol"] in drop:
            continue
        u = upd.get(p["symbol"])
        if u:
            p = {**p, "stop": max(float(p.get("stop") or 0), float(u.get("stop") or 0)),
                 "high": max(float(p.get("high") or 0), float(u.get("high") or 0)),
                 "target_alerted": bool(p.get("target_alerted") or u.get("target_alerted"))}
        out.append(p)
    return out


def format_review(results: list[dict]) -> list[str]:
    """One short line per tracked stock: what it is doing and what to do."""
    out = []
    for r in results:
        p, s = r["pos"], html.escape(r["symbol"])
        if r["status"] == "NO_DATA":
            out.append(f"❔ <b>{s}</b>: no prices today. Keep stop-loss {price(p.get('stop'))}.")
            continue
        head = f"<b>{s}</b> {price(r['last'])} ({r['pnl_pct']:+.1f}%)"
        stop_now = price(r["new_stop"])
        if r["status"] == "SELL":
            out.append(f"🔴 {head}: below your stop-loss {price(r['stop'])}. <b>SELL now.</b> If your GTT sold it, reply <code>sold {s}</code>.")
        elif r["status"] == "WEAK":
            out.append(f"🟠 {head}: trend turned weak. Consider selling. Else keep stop-loss {stop_now}.")
        elif r["status"] == "TARGET":
            half = p["qty"] // 2
            if half >= 1 and half * r["last"] >= 1000:      # a small partial sale is eaten by the fixed ~Rs 24 sell charge
                out.append(f"🎯 {head}: target {price(p.get('target1'))} reached. Sell half ({half} of {p['qty']}), then GTT → Modify: "
                           f"qty {p['qty'] - half}, trigger {stop_now}.")
            else:
                out.append(f"🎯 {head}: target {price(p.get('target1'))} reached. Sell all, or hold and GTT → Modify trigger to {stop_now}.")
        else:
            line = f"✅ {head}: hold."
            line += (f" Raise stop-loss to <b>{stop_now}</b> (GTT → Modify)." if r["raised"] else f" Stop-loss {price(r['stop'])}.")
            out.append(line)
    return out
