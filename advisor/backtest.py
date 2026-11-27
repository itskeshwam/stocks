"""Walk-forward style back-test of the scoring rules.

Produces advisor/calibration.json (hit-rate of each score bucket vs the base rate) and a
trade-simulation summary. Caveats are stored alongside the numbers and shown in the UI:
  * survivorship bias (today's Nifty 500 members only) inflates results,
  * fundamentals/news cannot be back-tested (no free point-in-time data), so technicals only,
  * past behaviour does not guarantee future results.
"""
from __future__ import annotations
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import data, signals
from .config import PKG_DIR

EDGES = [-1000, -45, -25, -10, 10, 25, 45, 1000]
HORIZON = 20
SPLIT_DATE = "2024-01-01"
ROUND_TRIP_COST = 0.0035


def collect_samples(prices: dict[str, pd.DataFrame], bench: pd.Series, step: int = 5, horizon: int = HORIZON) -> pd.DataFrame:
    rows = []
    for sym, df in prices.items():
        if sym == data.BENCH or len(df) < signals.MIN_ROWS + horizon + 20:
            continue
        f = signals.factor_frame(df, bench)
        c = df["Close"]
        fwd = c.shift(-horizon) / c - 1
        sub = pd.DataFrame({"score": f["score"], "fwd": fwd, "atr_pct": f["atr"] / f["close"]}).dropna()
        sub = sub.iloc[::step]
        sub["sym"] = sym
        rows.append(sub)
    if not rows:
        return pd.DataFrame(columns=["score", "fwd", "atr_pct", "sym"])
    out = pd.concat(rows)
    out.index.name = "date"
    return out.reset_index()


def calibrate(samples: pd.DataFrame, horizon: int = HORIZON) -> dict:
    base_win = float((samples["fwd"] > 0).mean())
    base_avg = float(samples["fwd"].mean())
    buckets = []
    for lo, hi in zip(EDGES[:-1], EDGES[1:]):
        s = samples[(samples["score"] >= lo) & (samples["score"] < hi)]
        if len(s) == 0:
            buckets.append({"lo": lo, "hi": hi, "n": 0, "win_rate": base_win, "avg_fwd_return": 0.0, "median": 0.0})
            continue
        buckets.append({"lo": lo, "hi": hi, "n": int(len(s)), "win_rate": round(float((s["fwd"] > 0).mean()), 4),
                        "avg_fwd_return": round(float(s["fwd"].mean()), 4), "median": round(float(s["fwd"].median()), 4),
                        "p10": round(float(s["fwd"].quantile(0.10)), 4), "p90": round(float(s["fwd"].quantile(0.90)), 4)})
    return {"horizon_days": horizon, "base_win_rate": round(base_win, 4), "base_avg_return": round(base_avg, 4),
            "n_samples": int(len(samples)), "buckets": buckets}


def oos_report(samples: pd.DataFrame) -> dict:
    """Same bucket stats split before/after SPLIT_DATE (is the edge stable, or only in-sample?)."""
    res = {}
    for name, s in (("in_sample", samples[samples["date"] < SPLIT_DATE]), ("out_of_sample", samples[samples["date"] >= SPLIT_DATE])):
        if len(s) == 0:
            continue
        base = float((s["fwd"] > 0).mean())
        rows = []
        for lo, hi in zip(EDGES[:-1], EDGES[1:]):
            b = s[(s["score"] >= lo) & (s["score"] < hi)]
            if len(b) >= 30:
                rows.append({"range": f"{lo if lo > -1000 else '-inf'}..{hi if hi < 1000 else 'inf'}", "n": int(len(b)),
                             "win_rate": round(float((b['fwd'] > 0).mean()), 3), "avg_return": round(float(b['fwd'].mean()), 4)})
        res[name] = {"base_win_rate": round(base, 3), "base_avg_return": round(float(s['fwd'].mean()), 4), "buckets": rows}
    return res


def simulate_trades(prices: dict[str, pd.DataFrame], bench: pd.Series, entry_score: float = 25.0, max_hold: int = 30,
                    stop_atr: float = 2.0, target_atr: float = 4.0, regime_filter: bool = True) -> dict:
    """Event simulation: signal at close, enter next open, ATR stop / target / time exit, costs included."""
    bf = signals.factor_frame(pd.DataFrame({"Close": bench}), None) if regime_filter else None
    bull = None
    if bf is not None:
        bull = (bf["close"] > bf["sma200"]).reindex(bench.index)
    trades = []
    for sym, df in prices.items():
        if sym == data.BENCH or len(df) < signals.MIN_ROWS + max_hold + 5 or "High" not in df:
            continue
        f = signals.factor_frame(df, bench)
        sc, atr_ = f["score"].values, f["atr"].values
        o, h, l, c = (df[k].values for k in ("Open", "High", "Low", "Close"))
        idx = df.index
        bull_arr = bull.reindex(idx).ffill().fillna(False).values if bull is not None else np.ones(len(idx), bool)
        i, n = signals.MIN_ROWS, len(df)
        last_exit = -1
        while i < n - 2:
            if i > last_exit and sc[i] >= entry_score and not np.isnan(sc[i]) and bull_arr[i] and not np.isnan(atr_[i]):
                e = o[i + 1]
                if e <= 0:
                    i += 1
                    continue
                a = atr_[i]
                stop, tgt = e - stop_atr * a, e + target_atr * a
                exit_p, j = c[min(i + 1 + max_hold, n - 1)], min(i + 1 + max_hold, n - 1)
                for k in range(i + 1, min(i + 1 + max_hold, n - 1) + 1):
                    if o[k] <= stop:            # gap down through stop
                        exit_p, j = o[k], k; break
                    if l[k] <= stop:
                        exit_p, j = stop, k; break
                    if h[k] >= tgt:
                        exit_p, j = tgt, k; break
                ret = exit_p / e - 1 - ROUND_TRIP_COST
                trades.append({"sym": sym, "date": idx[i], "ret": ret, "days": j - i, "r": ret / ((stop_atr * a) / e)})
                last_exit = j
                i = j + 1
            else:
                i += 1
    if not trades:
        return {"n_trades": 0}
    t = pd.DataFrame(trades)

    def stats(x: pd.DataFrame) -> dict:
        if len(x) == 0:
            return {}
        w, lz = x[x["ret"] > 0], x[x["ret"] <= 0]
        pf = float(w["ret"].sum() / abs(lz["ret"].sum())) if len(lz) and lz["ret"].sum() != 0 else None
        return {"n_trades": int(len(x)), "win_rate": round(float((x["ret"] > 0).mean()), 3),
                "avg_return_pct": round(100 * float(x["ret"].mean()), 2), "median_return_pct": round(100 * float(x["ret"].median()), 2),
                "avg_win_pct": round(100 * float(w["ret"].mean()), 2) if len(w) else 0, "avg_loss_pct": round(100 * float(lz["ret"].mean()), 2) if len(lz) else 0,
                "profit_factor": round(pf, 2) if pf else None, "avg_hold_days": round(float(x["days"].mean()), 1),
                "worst_trade_pct": round(100 * float(x["ret"].min()), 1)}
    return {"all": stats(t), "in_sample": stats(t[t["date"] < SPLIT_DATE]), "out_of_sample": stats(t[t["date"] >= SPLIT_DATE]),
            "params": {"entry_score": entry_score, "stop_atr": stop_atr, "target_atr": target_atr, "max_hold_days": max_hold,
                       "regime_filter": regime_filter, "round_trip_cost_pct": 100 * ROUND_TRIP_COST}}


def run(symbols: list[str], period: str = "7y", save: bool = True, log=print) -> dict:
    t0 = time.time()
    log(f"Downloading {len(symbols)} symbols ({period})...")
    px = data.get_prices(symbols + [data.BENCH], period)
    bench = px[data.BENCH]["Close"]
    stocks = {k: v for k, v in px.items() if k != data.BENCH}
    log(f"Got {len(stocks)} stocks. Scoring history...")
    samples = collect_samples(stocks, bench)
    cal = calibrate(samples)
    oos = oos_report(samples)
    sim = simulate_trades(stocks, bench)
    sim["variants"] = {f"entry>={t}": simulate_trades(stocks, bench, entry_score=t)["all"] for t in (35, 45)}
    sim["no_regime_filter"] = simulate_trades(stocks, bench, regime_filter=False)["all"]
    result = {"calibration": cal, "oos": oos, "simulation": sim, "universe_size": len(stocks),
              "generated": pd.Timestamp.utcnow().strftime("%Y-%m-%d"),
              "caveats": ["Uses today's Nifty 500 members: survivorship bias makes results look better than reality.",
                          "Technical rules only; fundamentals and news cannot be back-tested with free data.",
                          "Past behaviour does not guarantee future returns."]}
    if save:
        out = dict(cal); out["generated"] = result["generated"]; out["universe_size"] = len(stocks)
        (PKG_DIR / "calibration.json").write_text(json.dumps(out, indent=1))
        (PKG_DIR / "backtest_report.json").write_text(json.dumps({k: v for k, v in result.items() if k != "calibration"}, indent=1))
        signals.load_calibration.cache_clear()
    log(f"Done in {time.time() - t0:.0f}s")
    return result
