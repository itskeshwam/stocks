"""Market scanner: ranks the Nifty 500 and returns the best buy ideas and the weakest stocks."""
from __future__ import annotations
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import data, signals
from .config import DEFAULT_SETTINGS, cache_dir
from . import vault

SCAN_FILE = "scan.json"


def scan_path():
    return cache_dir() / SCAN_FILE


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if not str(k).startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, float) and np.isnan(o):
        return None
    return o


def run_scan(settings: dict | None = None, universe: pd.DataFrame | None = None, top_n: int = 10,
             enrich: int = 15, log=lambda *_: None, progress=None) -> dict:
    cfg = {**DEFAULT_SETTINGS, **(settings or {})}
    t0 = time.time()
    uni = universe if universe is not None else data.load_universe()
    names = dict(zip(uni["Symbol"], uni["Company Name"]))
    sectors = dict(zip(uni["Symbol"], uni["Industry"]))
    syms = [s + ".NS" for s in uni["Symbol"]]
    log(f"Scanning {len(syms)} stocks...")
    px = {s: data.drop_partial_bar(df) for s, df in data.get_prices(syms + [data.BENCH], "2y").items()}
    bench_df = px.get(data.BENCH)
    bench = bench_df["Close"] if bench_df is not None else None
    regime = data.market_regime(bench_df)
    min_turn = cfg["min_daily_turnover_cr"] * 1e7

    rows = []
    for i, s in enumerate(syms):
        df = px.get(s)
        if df is None or len(df) < signals.MIN_ROWS:
            continue
        turn = float((df["Close"] * df["Volume"]).tail(20).mean()) if "Volume" in df else 0
        if turn < min_turn:
            continue
        if df.index[-1] < pd.Timestamp.today().normalize() - pd.Timedelta(days=10):
            continue  # stale / suspended
        f = signals.factor_frame(df, bench)
        r = f.iloc[-1]
        if pd.isna(r["score"]):
            continue
        rows.append((s, float(r["score"]), turn))
        if progress and i % 50 == 0:
            progress(i / len(syms))
    rows.sort(key=lambda x: -x[1])
    log(f"{len(rows)} liquid stocks scored")

    def full(sym: str, with_extras: bool) -> dict | None:
        extras = {}
        if with_extras:
            extras = {"fundamentals": data.get_fundamentals(sym),
                      "news": data.get_news(names.get(sym[:-3], sym[:-3]).replace(" Ltd.", "").replace(" Limited", ""))}
        a = signals.analyze(px[sym], bench, regime, extras)
        if not a.get("ok"):
            return None
        base = sym[:-3]
        a = signals.strip_internal(a)
        a.pop("spark", None)
        a.update({"symbol": base, "name": names.get(base, base), "sector": sectors.get(base)})
        return a

    buys = []
    for sym, sc, _ in rows[: enrich * 2]:
        a = full(sym, with_extras=len(buys) < enrich)
        if a:
            buys.append(a)
    buys = [b for b in buys if b["score"] >= 25]
    # rank by score weighted by confidence so shaky picks sink
    buys.sort(key=lambda b: -(b["score"] * (0.5 + b["confidence"]["score"] / 200)))
    buys = buys[:top_n]
    avoid = []
    for sym, sc, _ in rows[-top_n:][::-1]:
        a = full(sym, with_extras=False)
        if a:
            avoid.append(a)
    breadth = None
    try:
        pct200 = np.mean([px[s]["Close"].iloc[-1] > px[s]["Close"].rolling(200).mean().iloc[-1]
                          for s, _, _ in rows if len(px[s]) >= 200])
        breadth = round(100 * float(pct200), 0)
    except Exception:
        pass
    res = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "regime": regime,
           "breadth_above_200dma_pct": breadth, "universe": len(syms), "scored": len(rows), "buys": buys, "avoid": avoid,
           "seconds": round(time.time() - t0), "disclaimer": "Research aid, not investment advice."}
    res = _clean(res)
    vault.write_json(scan_path(), res)
    return res


def load_scan() -> dict | None:
    return vault.read_json(scan_path(), None)


def scan_age_hours() -> float | None:
    s = load_scan()
    if not s:
        return None
    t = datetime.fromisoformat(s["generated_at"])
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600
