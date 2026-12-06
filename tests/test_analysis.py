from datetime import date, timedelta
import numpy as np
import pandas as pd
import pytest
from advisor import analysis as an, data, portfolio as pfm, signals
from tests import fixtures as fx
from tests.conftest import make_prices


def test_xirr_known_values():
    d0 = date(2025, 1, 1)
    assert abs(an.xirr([(d0, -1000), (d0 + timedelta(days=365), 1100)]) - 0.10) < 1e-3
    assert abs(an.xirr([(d0, -1000), (d0 + timedelta(days=365), 500)]) + 0.50) < 1e-3
    assert an.xirr([(d0, -1000)]) is None and an.xirr([]) is None
    assert an.xirr([(d0, 100), (d0 + timedelta(days=5), 100)]) is None  # no outflow


def test_round_trip_cost_matters_for_tiny_positions():
    assert an.round_trip_cost(100) / 100 > 0.15
    assert an.round_trip_cost(50000) / 50000 < 0.005


def _a(score, price=100.0, conf=50):
    return {"score": score, "price": price, "confidence": {"score": conf, "history": {"n": 100, "win_rate": 0.5, "base_rate": 0.54}},
            "plan": {"stop_loss": price * 0.9, "atr": 2}}


CFG = {"max_position_pct": 15.0, "max_precious_metals_pct": 15.0}


def test_stock_verdict_rules():
    assert an.stock_verdict(_a(-40), 5000, -20, -1000, None, 10, CFG)["action"] == "SELL"
    assert an.stock_verdict(_a(-15), 5000, -5, -300, None, 10, CFG)["action"] == "REDUCE / WATCH"
    assert an.stock_verdict(_a(50), 5000, 10, 500, None, 5, CFG)["action"] == "HOLD / ADD"
    assert an.stock_verdict(_a(50), 5000, 10, 500, None, 30, CFG)["action"] == "HOLD"  # concentration blocks adding
    assert an.stock_verdict(_a(0), 5000, 0, 0, None, 5, CFG)["action"] == "HOLD"


def test_verdict_waits_for_long_term_status_and_explains_loss_setoff():
    v = an.stock_verdict(_a(-30), 5000, 25, 1000, 20, 10, CFG)
    assert v["action"] != "SELL" and any("long-term" in w for w in v["why"])
    v2 = an.stock_verdict(_a(-40), 5000, -20, -1000, None, 10, CFG)
    assert any("set off" in w for w in v2["why"])


def test_trailing_stop_breach_triggers_exit_when_trend_not_positive():
    v = an.stock_verdict(_a(0, price=90), 5000, 5, 100, None, 5, CFG, trailing_stop=95)
    assert v["action"] == "SELL" and "trailing stop" in v["why"][0]
    v = an.stock_verdict(_a(40, price=90), 5000, 5, 100, None, 5, CFG, trailing_stop=95)
    assert v["action"] != "SELL"


def test_tiny_position_cost_warning():
    v = an.stock_verdict(_a(-40), 80, -50, -80, None, 0.2, CFG)
    assert any("Tiny position" in w for w in v["why"])


def test_mf_verdict_variants():
    sip = {"monthly_amount": 500}
    assert an.mf_verdict(None, {"pnl": 0}, None, 0, 15, False)["action"] == "NO DATA"
    v = an.mf_verdict(_a(-50), {"pnl": -100}, sip, 20, 15, True)
    assert v["action"].startswith("EXIT") and "Pause" in v["sip"]
    v = an.mf_verdict(_a(-50), {"pnl": -100}, sip, 0, 15, False)
    assert v["action"].startswith("PAUSE")
    v = an.mf_verdict(_a(60), {"pnl": 100}, sip, 0, 15, False)
    assert "CONTINUE" in v["action"]
    v = an.mf_verdict(_a(30), {"pnl": 100}, sip, 10, 15, True)  # good trend but over-allocated
    assert v["action"].startswith("TRIM")


def test_sip_detection():
    t = date.today()
    txns = [{"scheme": "A", "type": "PURCHASE", "date": str(t - timedelta(days=30 * i)), "amount": 500} for i in range(4)]
    assert an.detect_sip(txns, "A")["monthly_amount"] == 500
    assert an.detect_sip(txns, "B") is None
    old = [{"scheme": "A", "type": "PURCHASE", "date": str(t - timedelta(days=400 + 30 * i)), "amount": 500} for i in range(4)]
    assert an.detect_sip(old, "A") is None  # stopped SIPs are not "active"


def test_redeploy_sizing_respects_risk_and_budget():
    scan = {"regime": {"bear": False}, "buys": [
        {"symbol": "AAA", "name": "A", "score": 70, "confidence": {"score": 50}, "plan": {"price": 100, "stop_loss": 90, "risk_per_share": 10, "target_1": 120}},
        {"symbol": "ZZZ", "name": "Z", "score": 60, "confidence": {"score": 50}, "plan": {"price": 100000, "stop_loss": 90000, "risk_per_share": 10000, "target_1": 1}}]}
    cfg = {**an.DEFAULT_SETTINGS}
    r = an.redeploy_ideas(scan, cfg, 100000, 20000, 0, set())
    p = r["picks"][0]
    assert p["symbol"] == "AAA" and p["max_loss"] <= 1000 + 10 and p["amount"] <= 8000 and all(x["symbol"] != "ZZZ" for x in r["picks"])
    assert an.redeploy_ideas(scan, cfg, 100000, 20000, 0, {"AAA"})["picks"] == []  # already held
    assert "scan" in an.redeploy_ideas(None, cfg, 1, 1, 0, set())["note"].lower()


@pytest.fixture
def offline(monkeypatch):
    """Deterministic fake market: 'ALPHA' trending up, 'BETA' down, gold fund down, flexi fund up."""
    px = {"ALPHA.NS": make_prices(drift=0.003, seed=3), "BETA.NS": make_prices(drift=-0.003, seed=4), "^NSEI": make_prices(drift=0.0005, seed=5)}
    monkeypatch.setattr(data, "get_prices", lambda syms, period="2y", force=False: {s: px[s] for s in syms if s in px})
    monkeypatch.setattr(data, "get_benchmark", lambda period="2y": px["^NSEI"]["Close"])
    monkeypatch.setattr(data, "market_regime", lambda bench=None: {"known": True, "bear": False, "label": "Bullish", "note": ""})
    monkeypatch.setattr(data, "load_universe", lambda name="nifty500": pd.DataFrame({"Company Name": [], "Industry": [], "Symbol": [], "ISIN Code": []}))
    monkeypatch.setattr(data, "get_fundamentals", lambda s: None)
    monkeypatch.setattr(data, "get_news", lambda q, limit=12: None)
    nav = {"GOLD": make_prices(drift=-0.003, seed=6)[["Close"]], "FLEXI": make_prices(drift=0.002, seed=8)[["Close"]]}
    monkeypatch.setattr(data, "resolve_mf", lambda name: {"code": "GOLD" if "Gold" in name else "FLEXI" if "Flexi" in name else "OLD", "name": name})
    monkeypatch.setattr(data, "mf_nav_history", lambda code: nav.get(code, nav["FLEXI"]))
    return px


def test_full_portfolio_analysis_offline(offline):
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    res = an.analyze_portfolio(pf, {}, None, with_news=False)
    st = {s["name"]: s for s in res["stocks"]}
    assert st["Alpha Corp Ltd"]["verdict"]["action"].startswith("HOLD")
    assert st["Beta Industries"]["verdict"]["action"] in ("SELL", "REDUCE / WATCH")
    mf = {m["name"]: m for m in res["mutual_funds"]}
    gold = mf["Test Gold ETF FoF"]
    assert gold["is_precious_metal"] and gold["sip"] and gold["verdict"]["action"].startswith(("EXIT", "TRIM", "PAUSE"))
    assert res["allocation"]["precious_metals_pct"] > 15
    assert sum(1 for a in res["actions"] if a["type"] == "SELL") >= 1
    assert res["allocation"]["total"] == pytest.approx(sum(s["value"] for s in res["stocks"]) + sum(m["value"] for m in res["mutual_funds"]), rel=1e-6)
    assert "not investment advice" in res["disclaimer"].lower()
    import json; json.dumps(res, default=str)  # serialisable


def test_metals_sale_is_sized_to_cap_not_everything(offline):
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    res = an.analyze_portfolio(pf, {"max_precious_metals_pct": 15}, None, with_news=False)
    total = res["allocation"]["total"]
    gold_val = next(m["value"] for m in res["mutual_funds"] if m["is_precious_metal"])
    sells = [a for a in res["actions"] if a["type"] == "SELL" and "Gold" in a["target"]]
    assert sells
    import re
    amt = float(re.search(r"₹([\d,]+)", sells[0]["text"]).group(1).replace(",", ""))
    assert amt <= gold_val and (gold_val - amt) <= 0.15 * total + 1


def test_switch_review_neutral_language(offline):
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    res = an.analyze_portfolio(pf, {}, None, with_news=False)
    for i in res["insights"]:
        assert "classic pattern" not in i and "blame" not in i.lower() or "not about blame" not in i  # no moralising


def test_missing_price_data_degrades_gracefully(offline, monkeypatch):
    monkeypatch.setattr(data, "get_prices", lambda syms, period="2y", force=False: {})
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    res = an.analyze_portfolio(pf, {}, None, with_news=False)
    assert all(s["verdict"]["action"] == "NO DATA" for s in res["stocks"])


def test_losing_position_in_uptrend_is_never_told_to_add():
    for pnl in (-0.5, -2.0, -10.0):
        v = an.stock_verdict(_a(56), 3000, pnl, pnl * 30, None, 5, CFG)
        assert v["action"] == "HOLD (in loss, trend intact)" and "ADD" not in v["action"]
        assert any("down" in w and "not your profit" in w for w in v["why"])
        assert any("averaging down" in w for w in v["why"])
    assert an.stock_verdict(_a(56), 3000, 5.0, 150, None, 5, CFG)["action"] == "HOLD / ADD"


def test_position_info_engineers_india_case():
    a = _a(56, price=299.05)
    a["plan"] = {"stop_loss": 274.04, "atr": 12.5}
    p = an.position_info(a, 305.0, 10, CFG)
    assert p["pnl"] < 0 and p["pnl_pct"] == pytest.approx(-2.0, abs=0.15) and p["action"].startswith("HOLD (in loss")
    assert any("Exit rule" in w and "274.04" in w for w in p["why"]) and any("normal one-week range" in w for w in p["why"])
    q = an.position_info(a, 205.0, 10, CFG)
    assert q["pnl_pct"] == pytest.approx(45.9, abs=0.1) and q["action"] == "HOLD / ADD"
