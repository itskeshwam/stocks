"""The buying pool: money you set aside each market day, and when it is big enough for ONE sensible purchase.

Why a pool: Groww charges a fixed depository fee every time you SELL a stock, so a Rs 150-500 buy can lose
5-15% to fees before the price moves at all. Collecting the daily amount and buying one stock once the pool is
large enough keeps the fees around 1%.
"""
from __future__ import annotations
import math
from datetime import date, timedelta

from . import signals, vault
from .analysis import IDEAS_PER_DAY, round_trip_cost
from .config import data_dir
from .guide import tick


def _path():
    return data_dir() / "pool.sav"


def _empty() -> dict:
    return {"balance": 0.0, "month": "", "deposited_month": 0.0, "last_accrual": None}


def load() -> dict:
    try:
        raw = vault.read_json(_path(), None)
    except (OSError, ValueError):
        raw = None
    if not isinstance(raw, dict):
        return _empty()
    out = _empty()
    for k in out:
        if k in raw:
            out[k] = raw[k]
    try:
        out["balance"] = max(0.0, float(out["balance"]))
        out["deposited_month"] = max(0.0, float(out["deposited_month"]))
    except (TypeError, ValueError):
        return _empty()
    return out


def save(state: dict) -> None:
    vault.write_json(_path(), state)


def _weekdays_between(last: date, today: date) -> int:
    """Weekdays in (last, today]."""
    n, d = 0, last
    while d < today:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def accrue(cfg: dict, today: date, persist: bool = True) -> tuple[dict, float]:
    """Add the daily amount for every market day since the last run, within the monthly cap (a cap of 0 means no limit).

    Idempotent: running twice on the same day adds nothing the second time. Days when the PC was off are caught up,
    so no saved day is ever lost. Returns (state, amount_added).
    """
    st = load()
    month = today.strftime("%Y-%m")
    if st["month"] != month:
        st["month"], st["deposited_month"] = month, 0.0
    daily, cap = max(0.0, float(cfg.get("daily_budget") or 0)), float(cfg.get("monthly_cap") or 0)
    last = None
    if st["last_accrual"]:
        try:
            last = date.fromisoformat(st["last_accrual"])
        except ValueError:
            last = None
    if last is not None and last >= today:
        days = 0
    elif last is None:
        days = 1 if today.weekday() < 5 else 0
    else:
        days = _weekdays_between(last, today)
    room = (cap - st["deposited_month"]) if cap > 0 else float("inf")
    add = max(0.0, min(days * daily, room))
    st["balance"] += add
    st["deposited_month"] += add
    st["last_accrual"] = today.isoformat()
    if persist:
        save(st)
    return st, add


def adjust(delta: float) -> dict:
    """Add/remove money (a purchase reported by the user, sale proceeds, or a manual correction). Never below zero."""
    st = load()
    st["balance"] = max(0.0, st["balance"] + delta)
    save(st)
    return st


def set_balance(amount: float) -> dict:
    st = load()
    st["balance"] = max(0.0, float(amount))
    save(st)
    return st


def cost_pct(amount: float) -> float:
    return 100 * round_trip_cost(amount) / amount if amount > 0 else 100.0


def min_buy_amount(max_pct: float) -> int:
    """Smallest purchase (multiple of Rs 100) whose buy+sell charges are at most max_pct of the amount."""
    for a in range(100, 200001, 100):
        if cost_pct(a) <= max_pct:
            return a
    return 200000


def plan_today(scan: dict | None, state: dict, cfg: dict, skip: set[str], k: int = IDEAS_PER_DAY) -> dict:
    """What to do today: the k ideas to show and, if the pool is big enough, the ONE to buy.

    skip: symbols already owned/tracked. The ideas shown are the top-ranked k (buyable-now first). The buy pick is the
    first of them the pool can afford with sensible fees; the others stay on the watch list.
    """
    daily = float(cfg.get("daily_budget") or 0)
    bal = float(state.get("balance") or 0)
    min_buy = min_buy_amount(float(cfg.get("max_cost_pct") or 1.5))
    out = {"ideas": [], "balance": bal, "min_buy": min_buy, "daily": daily, "buy": None, "status": "", "days_to_go": 0,
           "deposited_month": float(state.get("deposited_month") or 0), "monthly_cap": float(cfg.get("monthly_cap") or 0)}
    cands = []
    for b in signals.rank_for_today((scan or {}).get("buys", [])):
        p = b.get("plan") or {}
        if b["symbol"] not in skip and (p.get("price") or 0) > 0 and (p.get("risk_per_share") or 0) > 0:
            cands.append(b)
    out["ideas"] = cands[:k]
    max_pct = float(cfg.get("max_cost_pct") or 1.5)
    cap = float(cfg.get("monthly_cap") or 0)            # 0 = no monthly limit
    if not out["ideas"]:
        out["status"] = "no_ideas"
        return out

    def first_affordable_buy(b):
        """Fewest whole shares of `b` whose buy+sell charges stay within max_pct, as (qty, limit price, amount)."""
        z = b["plan"].get("entry_zone") or [b["plan"]["price"], b["plan"]["price"]]
        limit = tick(z[1], up=True)
        qty = max(1, math.ceil(min_buy / limit))
        while cost_pct(qty * limit) > max_pct and qty < 100000:
            qty += 1
        return qty, limit, qty * limit

    # An idea that has already run up ("extended") is never the buy pick: its limit price sits well below the market,
    # so the order would most likely not fill today. It stays on the watch-list.
    buyable = [b for b in out["ideas"] if not signals.is_extended(b)]
    if not buyable:
        out["status"] = "wait_dip"
        return out

    # what the pool is waiting for: the cheapest purchase (among the buyable ideas) that keeps charges acceptable
    best = min(((first_affordable_buy(b), b) for b in buyable), key=lambda t: t[0][2])
    (nq, nl, na), nb = best
    need = max(0.0, na - bal)
    room = (cap - out["deposited_month"]) if cap > 0 else float("inf")
    days, capped = 0, False
    if need > 0:
        if daily <= 0:
            days = None                                  # nothing is being added: it will never get there
        else:
            capped = need > room                          # this month's limit is used up before the pool is big enough
            days = math.ceil(min(need, max(room, 0.0)) / daily)
    out["next"] = {"idea": nb, "qty": nq, "limit": nl, "amount": round(na), "days": days, "capped": capped}
    if cap > 0 and na > cap and bal < na:                # even the cheapest idea can never be bought within the monthly limit
        out["status"] = "too_expensive"
        return out
    if bal < na:
        out["status"] = "saving"
        out["days_to_go"] = days or 0
        return out
    for b in buyable:
        p = b["plan"]
        z = p.get("entry_zone") or [p["price"], p["price"]]
        limit = tick(z[1], up=True)                        # a limit price on the NSE Rs 0.05 grid: you never pay more than this
        qty = int(bal // limit)
        if qty >= 1 and cost_pct(qty * limit) <= max_pct:
            out["buy"] = {"idea": b, "qty": qty, "limit": limit, "amount": round(qty * limit),
                          "max_loss": round(qty * (limit - p["stop_loss"])), "cost": round_trip_cost(qty * limit),
                          "cost_pct": round(cost_pct(qty * limit), 1)}
            out["status"] = "buy"
            return out
    out["status"] = "too_expensive"
    return out
