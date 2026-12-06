"""Scoring engine: turns a price history into a score (-100..100), an action, a confidence
score, a trade plan and plain-English reasons.

Design rules
* The SAME vectorised function is used for live analysis and for back-testing, so the
  confidence numbers come from how these exact rules behaved on past data.
* Nothing here predicts the future. It measures trend, momentum, relative strength,
  volume and risk, then reports how similar setups behaved historically.
"""
from __future__ import annotations
import json
from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd

from . import indicators as ind
from .config import PKG_DIR

# Weights chosen from a train(<=2022)/validation(2023)/test(2024+) factor study on the Nifty 500:
# only long-horizon momentum, 52-week-high proximity, trend and relative strength were robust.
# RSI / MACD / Bollinger / volume showed no stable edge: they are shown as context, NOT scored.
WEIGHTS = {"trend": 0.26, "momentum": 0.32, "relstr": 0.10, "structure": 0.32}
MIN_ROWS = 273  # 12-1 month momentum needs ~13 months of history
MAX_CONFIDENCE = 90  # never claim certainty

# Score thresholds -> action (non-holder view)
ACTIONS = [
    (45, "BUY - strong signal"), (25, "BUY - moderate signal"), (10, "WATCH (leaning positive)"),
    (-10, "NEUTRAL"), (-25, "WEAK (leaning negative)"), (-45, "SELL / AVOID"),
]


def clip(x, lo=-1.0, hi=1.0):
    return np.clip(x, lo, hi)


def factor_frame(df: pd.DataFrame, bench: pd.Series | None = None) -> pd.DataFrame:
    """Per-date factor scores in [-1, 1] plus helper columns. Needs Close; High/Low/Volume optional."""
    c = df["Close"].astype(float)
    h = df["High"].astype(float) if "High" in df else c
    l = df["Low"].astype(float) if "Low" in df else c
    v = df["Volume"].astype(float) if "Volume" in df else pd.Series(0.0, index=c.index)

    sma20, sma50, sma200 = ind.sma(c, 20), ind.sma(c, 50), ind.sma(c, 200)
    ema20 = ind.ema(c, 20)
    rsi14 = ind.rsi(c, 14)
    _, _, hist = ind.macd(c)
    atr14 = ind.atr(h, l, c, 14) if "High" in df else c.diff().abs().ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    adx14 = ind.adx(h, l, c, 14) if "High" in df else pd.Series(np.nan, index=c.index)

    # --- trend
    t1 = clip((c / sma200 - 1) / 0.15)
    t2 = clip((c / sma50 - 1) / 0.08)
    t3 = clip((sma50 / sma50.shift(20) - 1) / 0.05)
    trend = 0.4 * t1 + 0.3 * t2 + 0.3 * t3

    # --- momentum (long horizon; RSI/MACD are context only)
    r3 = c / c.shift(63) - 1
    r6 = c / c.shift(126) - 1
    r12_1 = c.shift(21) / c.shift(252) - 1
    momentum = 0.55 * clip(r12_1 / 0.5) + 0.25 * clip(r6 / 0.35) + 0.20 * clip(r3 / 0.20)
    r_adj = clip((rsi14 - 50) / 20)  # context only
    macd_s = clip(hist / c / 0.01)   # context only

    # --- relative strength vs benchmark (3m)
    if bench is not None and len(bench) > 70:
        b = bench.reindex(c.index).ffill()
        rs = clip((r3 - (b / b.shift(63) - 1)) / 0.15)
    else:
        rs = pd.Series(0.0, index=c.index)
    relstr = rs.fillna(0.0)

    # --- volume (accumulation vs distribution)
    vol20 = v.rolling(20, min_periods=10).mean()
    ret5 = c.pct_change(5)
    if float(v.sum()) > 0:
        vr = (v.rolling(5, min_periods=3).mean() / vol20.replace(0, np.nan)) - 1
        vol_s = clip(np.sign(ret5) * clip(vr, -1, 1) * 1.0)
        o = ind.obv(c, v)
        obv_s = clip((o - o.shift(20)) / (vol20 * 20).replace(0, np.nan))
        volume = (0.5 * vol_s + 0.5 * obv_s).fillna(0.0)
    else:
        volume = pd.Series(0.0, index=c.index)

    # --- structure: proximity to 52-week high (robust) and damage from deep drawdowns
    hi252, lo252 = c.rolling(252, min_periods=120).max(), c.rolling(252, min_periods=120).min()
    pos52 = (c - lo252) / (hi252 - lo252).replace(0, np.nan)
    dd = c / hi252 - 1
    pctb = ind.bollinger_pctb(c)
    st = 0.6 * clip((pos52 - 0.5) / 0.4)
    st = st + np.where(dd < -0.40, -0.6, np.where(dd < -0.25, -0.3, 0.0))
    structure = clip(st)

    out = pd.DataFrame({
        "trend": trend, "momentum": momentum, "relstr": relstr, "structure": structure,
        "volume_score": volume, "close": c, "sma20": sma20, "sma50": sma50, "sma200": sma200, "ema20": ema20, "rsi": rsi14,
        "macd_hist": hist, "r12_1": r12_1, "atr": atr14, "adx": adx14, "r3": r3, "r6": r6, "dd52": dd, "pos52": pos52,
        "pctb": pctb,
    })
    valid = c.rolling(MIN_ROWS, min_periods=MIN_ROWS).count().notna() & sma200.notna() & rsi14.notna()
    score = sum(WEIGHTS[k] * out[k] for k in WEIGHTS) * 100
    out["score"] = score.where(valid)
    return out


# ------------------------------------------------------------------ calibration
@lru_cache(maxsize=1)
def load_calibration() -> dict:
    p = PKG_DIR / "calibration.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}
    return {}


def _bucket_for(score: float, cal: dict) -> dict | None:
    for b in cal.get("buckets", []):
        if b["lo"] <= score < b["hi"]:
            return b
    return None


def action_for(score: float) -> str:
    for thr, name in ACTIONS:
        if score >= thr:
            return name
    return "SELL / AVOID - strong signal"


def confidence(row: pd.Series, score: float, calibration: dict | None = None) -> dict:
    """Conviction 5..90 (NOT a probability of profit): factor agreement, signal strength and, mainly, the
    historical edge of similar scores versus the base rate."""
    cal = calibration if calibration is not None else load_calibration()
    direction = 1 if score >= 0 else -1
    parts = np.array([row[k] for k in WEIGHTS], dtype=float)
    w = np.array([WEIGHTS[k] for k in WEIGHTS])
    parts = np.nan_to_num(parts)
    agree = float((w * (np.sign(parts) == direction) * np.abs(parts)).sum() / max((w * np.abs(parts)).sum(), 1e-9))

    hist = {"n": 0, "win_rate": None, "avg_return": None, "base_rate": None, "edge": 0.0}
    b = _bucket_for(score, cal)
    edge = 0.0
    if b and b["n"] >= 30:
        k = 20  # shrink small samples toward the base rate
        base = cal.get("base_win_rate", 0.5)
        wr = (b["win_rate"] * b["n"] + base * k) / (b["n"] + k)
        lift = (wr - base) * direction
        edge = float(np.clip(lift / 0.08, 0, 1))  # +8pts hit-rate over the base rate = full marks
        hist = {"n": int(b["n"]), "win_rate": round(b["win_rate"], 3), "avg_return": round(b["avg_fwd_return"], 4),
                "base_rate": round(base, 3), "edge": round(edge, 2),
                "horizon_days": cal.get("horizon_days", 20)}
    atr_pct = float(row["atr"] / row["close"]) if row["close"] else 0.05
    vol_pen = 0.0 if atr_pct < 0.03 else min((atr_pct - 0.03) * 400, 15)
    strength = min(abs(score) / 50, 1.0)
    # Honest weighting: confidence only gets high when the HISTORICAL edge of this score bucket was large.
    conf = 100 * (0.20 * agree + 0.20 * strength + 0.60 * edge) - vol_pen
    conf = float(np.clip(conf, 5, MAX_CONFIDENCE))
    return {"score": round(conf), "agreement": round(agree, 2), "history": hist,
            "volatility_penalty": round(vol_pen, 1)}


# ------------------------------------------------------------------ trade plan
def trade_plan(row: pd.Series, df: pd.DataFrame, costs: float = 0.0) -> dict:
    close, atr = float(row["close"]), float(row["atr"])
    low10 = float(df["Low"].tail(10).min()) if "Low" in df else close - 2 * atr
    stop = min(close - 2.0 * atr, low10 - 0.1 * atr)
    stop = max(stop, close - 3.5 * atr)
    ema20, rsi = float(row["ema20"]), float(row["rsi"])
    extended = rsi > 70 or close > ema20 * 1.06
    if extended:
        zone = (ema20 - 0.5 * atr, ema20 + 0.5 * atr)
        entry_note = "Price looks extended - better to wait for a pullback toward the 20-day average."
        # the stop must sit BELOW the pullback entry zone, otherwise a buy on the dip is stopped out immediately
        stop = min(stop, zone[0] - 1.0 * atr)
    else:
        zone = (close - 0.5 * atr, close + 0.3 * atr)
        entry_note = "Price is not extended; entering near the current level is reasonable."
    risk = close - stop
    return {
        "price": round(close, 2),
        "entry_zone": [round(zone[0], 2), round(zone[1], 2)],
        "entry_note": entry_note,
        "stop_loss": round(stop, 2),
        "risk_per_share": round(risk, 2),
        "risk_pct": round(100 * risk / close, 1),
        "target_1": round(close + 2.0 * risk, 2),
        "target_2": round(close + 3.5 * risk, 2),
        "reward_risk": "2.0 - 3.5",
        "trailing_stop_rule": "Once in profit, raise the stop to (highest close since entry - 3 x ATR). Never lower it.",
        "time_stop": "If it has not gained anything after ~6 weeks (30 trading days), re-check or exit.",
        "atr": round(atr, 2),
    }


# ------------------------------------------------------------------ explanation
def reasons(row: pd.Series) -> dict:
    pos, neg = [], []

    def add(cond_pos, msg_pos, cond_neg=False, msg_neg=""):
        if cond_pos:
            pos.append(msg_pos)
        if cond_neg:
            neg.append(msg_neg)

    c, s50, s200 = row["close"], row["sma50"], row["sma200"]
    add(c > s200, f"Trading {100*(c/s200-1):.0f}% above its 200-day average (long-term uptrend)",
        c < s200, f"Trading {100*(1-c/s200):.0f}% below its 200-day average (long-term downtrend)")
    add(c > s50, "Above its 50-day average (medium-term trend up)",
        c < s50, "Below its 50-day average (medium-term trend down)")
    r = row["rsi"]
    add(50 <= r <= 70, f"RSI {r:.0f}: healthy momentum without being overheated",
        r > 75, f"RSI {r:.0f}: overheated, pullback risk is elevated")
    if r < 30:
        pos.append(f"RSI {r:.0f}: oversold, a bounce is possible, but only buy if the trend stabilises")
    add(row["macd_hist"] > 0, "MACD momentum is positive", row["macd_hist"] < 0, "MACD momentum is negative")
    if pd.notna(row["r3"]):
        add(row["r3"] > 0.05, f"Up {100*row['r3']:.0f}% in 3 months", row["r3"] < -0.05, f"Down {abs(100*row['r3']):.0f}% in 3 months")
    add(row["relstr"] > 0.3, "Outperforming the Nifty 50 over 3 months", row["relstr"] < -0.3, "Lagging the Nifty 50 over 3 months")
    add(row["volume_score"] > 0.25, "Volume shows accumulation (buyers active)", row["volume_score"] < -0.25, "Volume shows distribution (sellers active)")
    if pd.notna(row["dd52"]):
        add(row["dd52"] > -0.05, "Within 5% of its 52-week high", row["dd52"] < -0.30, f"{abs(100*row['dd52']):.0f}% below its 52-week high (damaged chart)")
    return {"positives": pos, "negatives": neg}


# ------------------------------------------------------------------ public API
def analyze(df: pd.DataFrame, bench: pd.Series | None = None, market_regime: dict | None = None,
            extras: dict | None = None) -> dict[str, Any]:
    """Full analysis of one instrument from a price DataFrame (index = dates)."""
    if df is None or len(df) < MIN_ROWS:
        return {"ok": False, "error": f"Not enough price history ({0 if df is None else len(df)} days, need {MIN_ROWS})."}
    df = df.dropna(subset=["Close"]).copy()
    f = factor_frame(df, bench)
    row = f.iloc[-1]
    if pd.isna(row["score"]):
        return {"ok": False, "error": "Indicators not ready (insufficient history)."}
    tech = float(row["score"])
    comp = {"technical": round(tech, 1)}
    fund = (extras or {}).get("fundamentals")
    news = (extras or {}).get("news")
    # blend: technical 70%, fundamentals 20%, news 10% (only if available; weights renormalised)
    parts, ws = [tech], [0.70]
    if fund and fund.get("score") is not None:
        parts.append(fund["score"] * 100); ws.append(0.20); comp["fundamental"] = round(fund["score"] * 100, 1)
    if news and news.get("score") is not None and news.get("count", 0) >= 3:
        parts.append(news["score"] * 100); ws.append(0.10); comp["news"] = round(news["score"] * 100, 1)
    score = float(np.dot(parts, ws) / sum(ws))

    if market_regime and market_regime.get("bear") and score > 0:
        score *= 0.75  # don't fight a falling market
        comp["market_regime_adjustment"] = "x0.75 (broad market in downtrend)"
    conf = confidence(row, score)
    rs = reasons(row)
    if fund:
        rs["positives"] += fund.get("positives", [])
        rs["negatives"] += fund.get("negatives", [])
    if news and news.get("headlines"):
        rs["news"] = news["headlines"][:5]
    plan = trade_plan(row, df)
    last = df.index[-1]
    closes = df["Close"].tail(90)
    return {
        "ok": True,
        "as_of": str(pd.Timestamp(last).date()),
        "price": round(float(row["close"]), 2),
        "prev_close": round(float(df["Close"].iloc[-2]), 2),
        "day_change_pct": round(100 * (float(df["Close"].iloc[-1]) / float(df["Close"].iloc[-2]) - 1), 2),
        "score": round(score, 1),
        "components": comp,
        "action": action_for(score),
        "confidence": conf,
        "factors": {k: round(float(row[k]), 2) for k in WEIGHTS},
        "indicators": {k: (None if pd.isna(row[k]) else round(float(row[k]), 3))
                       for k in ["rsi", "sma50", "sma200", "adx", "atr", "r3", "r6", "r12_1", "dd52", "pos52"]},
        "reasons": rs,
        "plan": plan,
        "spark": [round(float(x), 2) for x in closes.tolist()],
        "_row": row,  # internal (stripped before JSON)
    }


def is_extended(buy: dict) -> bool:
    """True when the plan says to wait for a pullback instead of buying at the current price."""
    return str((buy.get("plan") or {}).get("entry_note", "")).startswith("Price looks extended")


def rank_for_today(buys: list[dict]) -> list[dict]:
    """Stocks you can buy NOW first (keeping the scanner's own order), 'wait for a dip' ones after them."""
    return sorted(buys, key=is_extended)  # sorted() is stable, so the original ranking is kept inside each group


def strip_internal(d: dict) -> dict:
    return {k: v for k, v in d.items() if not k.startswith("_")}
