import numpy as np
import pandas as pd
from advisor import indicators as ind, signals
from tests.conftest import make_prices


def test_rsi_bounds_and_extremes():
    s = pd.Series(np.arange(1, 100, dtype=float))
    assert ind.rsi(s).iloc[-1] == 100
    r = ind.rsi(make_prices()["Close"]).dropna()
    assert (r >= 0).all() and (r <= 100).all()
    assert ind.rsi(pd.Series(np.arange(100, 1, -1, dtype=float))).iloc[-1] < 1


def test_sma_ema_atr_adx_basics():
    df = make_prices()
    c = df["Close"]
    assert abs(ind.sma(c, 10).iloc[-1] - c.tail(10).mean()) < 1e-9
    assert ind.ema(c, 20).iloc[-1] > 0
    assert (ind.atr(df.High, df.Low, c).dropna() > 0).all()
    a = ind.adx(df.High, df.Low, c).dropna()
    assert (a >= 0).all() and (a <= 100).all()
    line, sig, hist = ind.macd(c)
    assert np.allclose((line - sig).dropna(), hist.dropna())


def test_uptrend_scores_positive_downtrend_negative():
    up = signals.analyze(make_prices(drift=0.003, vol=0.008, seed=3))
    dn = signals.analyze(make_prices(drift=-0.003, vol=0.008, seed=3))
    assert up["ok"] and dn["ok"]
    assert up["score"] > 25 and dn["score"] < -25
    assert "BUY" in up["action"] and ("SELL" in dn["action"] or "AVOID" in dn["action"])


def test_insufficient_history():
    r = signals.analyze(make_prices(n=120))
    assert r["ok"] is False and "history" in r["error"].lower()
    assert signals.analyze(None)["ok"] is False


def test_no_lookahead():
    df = make_prices(n=700, seed=5)
    full = signals.factor_frame(df)
    t = 500
    part = signals.factor_frame(df.iloc[: t + 1])
    for col in ["score", "trend", "momentum", "structure", "rsi", "atr"]:
        assert np.isclose(full[col].iloc[t], part[col].iloc[-1], equal_nan=True), col


def test_extended_stock_stop_is_below_the_pullback_entry_zone():
    """Regression: stop 2338 vs dip-entry zone 2328-2366 would stop a buyer out the moment they entered."""
    row = pd.Series({"close": 2412.0, "atr": 37.0, "ema20": 2347.0, "rsi": 76.0})
    df = pd.DataFrame({"Low": [2400.0] * 10})
    p = signals.trade_plan(row, df)
    assert "extended" in p["entry_note"]
    assert p["stop_loss"] < p["entry_zone"][0]
    assert p["stop_loss"] < p["price"] < p["target_1"] < p["target_2"]


def test_plan_and_confidence_sane():
    a = signals.analyze(make_prices(drift=0.002, seed=7))
    p = a["plan"]
    assert p["stop_loss"] < p["price"] < p["target_1"] < p["target_2"]
    assert 0 < p["risk_pct"] <= 100 * 3.5 * p["atr"] / p["price"] + 0.1
    assert p["risk_pct"] >= 100 * 1.0 * p["atr"] / p["price"] - 0.1
    assert 5 <= a["confidence"]["score"] <= signals.MAX_CONFIDENCE
    assert a["reasons"]["positives"] or a["reasons"]["negatives"]
    assert len(a["spark"]) == 90


def test_confidence_uses_calibration_edge():
    row = signals.factor_frame(make_prices(drift=0.003, seed=3)).iloc[-1]
    flat_cal = {"base_win_rate": 0.5, "buckets": [{"lo": -1000, "hi": 1000, "n": 1000, "win_rate": 0.5, "avg_fwd_return": 0.01}]}
    edge_cal = {"base_win_rate": 0.5, "buckets": [{"lo": -1000, "hi": 1000, "n": 1000, "win_rate": 0.62, "avg_fwd_return": 0.03}]}
    c0 = signals.confidence(row, 60, flat_cal)["score"]
    c1 = signals.confidence(row, 60, edge_cal)["score"]
    assert c1 > c0 + 20, "confidence must rise only when historical edge is large"
    assert signals.confidence(row, 60, {})["score"] <= 45  # no calibration -> never high


def test_fundamental_and_news_blend_changes_score():
    df = make_prices(drift=0.002, seed=9)
    base = signals.analyze(df)["score"]
    good = signals.analyze(df, extras={"fundamentals": {"score": 1.0, "positives": ["x"], "negatives": []}})["score"]
    bad = signals.analyze(df, extras={"fundamentals": {"score": -1.0, "positives": [], "negatives": ["y"]}})["score"]
    assert bad < base < good or bad < good


def test_bear_market_dampens_buys():
    df = make_prices(drift=0.003, seed=3)
    n = signals.analyze(df)["score"]
    b = signals.analyze(df, market_regime={"bear": True})["score"]
    assert b < n
