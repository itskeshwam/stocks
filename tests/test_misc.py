import json
import numpy as np
import pandas as pd
import pytest
from advisor import backtest, data, notify, scanner, security, signals, vault
from tests.conftest import make_prices


def test_vault_roundtrip_atomic(home):
    p = home / "x.sav"
    vault.write_json(p, {"a": [1, 2], "b": "ü"})
    assert vault.read_json(p) == {"a": [1, 2], "b": "ü"}
    assert vault.read_json(home / "none.sav", "dflt") == "dflt"
    p.write_bytes(b"garbage")
    with pytest.raises(ValueError):
        vault.read_json(p)
    assert not list(home.glob(".tmp_*")), "temp files must be cleaned up"


def test_sentiment_and_fundamentals():
    assert data.sentiment_of(["Stock surges on record profit", "Company wins big order"]) > 0.5
    assert data.sentiment_of(["Shares plunge after fraud probe", "Profit miss, downgrade"]) < -0.5
    assert data.sentiment_of([]) == 0
    good = data.score_fundamentals({"returnOnEquity": .25, "debtToEquity": 20, "earningsGrowth": .3, "revenueGrowth": .2, "profitMargins": .2, "trailingPE": 18})
    bad = data.score_fundamentals({"returnOnEquity": .01, "debtToEquity": 400, "earningsGrowth": -.4, "revenueGrowth": -.1, "profitMargins": -.1, "trailingPE": 120})
    assert good["score"] > 0.5 and bad["score"] < -0.5 and good["positives"] and bad["negatives"]
    assert data.score_fundamentals({}) is None


def test_to_yahoo_and_host_rules():
    assert data.to_yahoo("tcs") == "TCS.NS" and data.to_yahoo("^NSEI") == "^NSEI" and data.to_yahoo("RELIANCE.BO") == "RELIANCE.BO"
    assert security.clean_query("TCS") == "TCS" and security.clean_query("M&M") == "M&M" and security.clean_query("<b>") is None


def test_find_symbol_from_universe(monkeypatch):
    u = pd.DataFrame({"Company Name": ["Tata Consultancy Services Ltd.", "Reliance Industries Ltd."], "Industry": ["IT", "Energy"],
                      "Symbol": ["TCS", "RELIANCE"], "ISIN Code": ["INE1", "INE2"]})
    monkeypatch.setattr(data, "load_universe", lambda name="nifty500": u)
    assert data.find_symbol("tcs")[0]["yahoo"] == "TCS.NS"
    assert data.find_symbol("reliance ind")[0]["symbol"] == "RELIANCE"
    assert data.find_symbol("   ") == []


def test_mf_name_matching(monkeypatch):
    monkeypatch.setattr(data, "mf_search", lambda q: [
        {"schemeCode": 1, "schemeName": "HDFC Silver ETF Fund of Fund - Regular Plan - Growth Option"},
        {"schemeCode": 2, "schemeName": "HDFC Silver ETF Fund of Fund - Direct Plan - IDCW Option"},
        {"schemeCode": 3, "schemeName": "HDFC Silver ETF Fund of Fund - Direct Plan - Growth Option"}])
    r = data.resolve_mf("HDFC Silver ETF FoF Direct Growth")
    assert r and r["code"] == 3


def test_calibration_and_backtest_sim_on_synthetic():
    px = {f"S{i}.NS": make_prices(n=900, drift=0.001 * (i % 3), seed=i) for i in range(12)}
    bench = make_prices(n=900, seed=99)["Close"]
    samples = backtest.collect_samples(px, bench)
    assert len(samples) > 300 and {"score", "fwd", "date", "sym"} <= set(samples.columns)
    cal = backtest.calibrate(samples)
    assert cal["n_samples"] == len(samples) and sum(b["n"] for b in cal["buckets"]) == len(samples)
    assert 0 < cal["base_win_rate"] < 1
    sim = backtest.simulate_trades(px, bench, regime_filter=False)
    assert sim["all"]["n_trades"] > 0 and -100 < sim["all"]["avg_return_pct"] < 100
    # forward returns must really look forward: last rows (no future) are excluded
    assert samples["fwd"].notna().all()


def test_bucket_lookup_and_shipped_calibration_is_sane():
    cal = json.loads((backtest.PKG_DIR / "calibration.json").read_text())
    assert cal["n_samples"] > 20000 and 0.4 < cal["base_win_rate"] < 0.7
    assert signals._bucket_for(60, cal)["lo"] == 45
    assert signals._bucket_for(-100, cal)["lo"] < -45
    top, bottom = cal["buckets"][-1], cal["buckets"][0]
    assert top["n"] > 1000
    rep = json.loads((backtest.PKG_DIR / "backtest_report.json").read_text())
    assert rep["caveats"] and "out_of_sample" in rep["simulation"]


def test_notify_escapes_html_and_requires_config(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(k, raising=False)
    assert notify.send("hi") is False and not notify.configured()
    scan = {"regime": {"label": "<b>Bull</b>", "nifty": 1, "vs_200dma_pct": 2}, "buys": [
        {"symbol": "A<script>", "action": "BUY", "score": 50, "confidence": {"score": 50}, "plan": {"price": 1, "entry_zone": [1, 2], "stop_loss": 1, "target_1": 3}}]}
    msg = notify.format_scan(scan)
    assert "<script>" not in msg and "&lt;script&gt;" in msg
    assert "not advice" in msg.lower()
    assert "&lt;" in notify.format_alerts([{"name": "<x>", "level": "high", "text": "t"}])


def test_notify_send_calls_telegram(monkeypatch):
    calls = []
    class R: ok = True
    monkeypatch.setattr(notify.requests, "post", lambda url, **kw: calls.append((url, kw)) or R())
    assert notify.send("x" * 5000, token="T", chat_id="C") is True
    assert len(calls) == 2 and "botT/sendMessage" in calls[0][0] and calls[0][1]["json"]["chat_id"] == "C"
    notify.save_credentials("TT", "99")
    assert notify.get_credentials() == ("TT", "99")


def test_scanner_end_to_end_offline(monkeypatch):
    uni = pd.DataFrame({"Company Name": [f"Co{i}" for i in range(8)], "Industry": ["X"] * 8, "Symbol": [f"S{i}" for i in range(8)], "ISIN Code": [f"I{i}" for i in range(8)]})
    px = {f"S{i}.NS": make_prices(n=500, drift=0.003 if i < 4 else -0.003, seed=i, volume=5_000_000) for i in range(8)}
    px["^NSEI"] = make_prices(n=500, seed=77)
    monkeypatch.setattr(data, "get_prices", lambda syms, period="2y", force=False: {s: px[s] for s in syms if s in px})
    monkeypatch.setattr(data, "get_fundamentals", lambda s: None)
    monkeypatch.setattr(data, "get_news", lambda q, limit=12: None)
    res = scanner.run_scan({"min_daily_turnover_cr": 0}, universe=uni, top_n=3, enrich=3)
    assert res["scored"] == 8 and 1 <= len(res["buys"]) <= 3
    assert all(b["score"] >= 25 for b in res["buys"]) and all("spark" not in b for b in res["buys"])
    assert all(b["score"] < 0 for b in res["avoid"])
    assert scanner.load_scan()["scored"] == 8 and scanner.scan_age_hours() < 0.1
    json.dumps(res)


def test_lookup_verdict_matches_conviction(monkeypatch):
    from advisor import lookup
    df = make_prices(drift=0.003, seed=3)
    monkeypatch.setattr(data, "find_symbol", lambda q: [{"symbol": "AAA", "name": "Aaa Ltd", "yahoo": "AAA.NS"}])
    monkeypatch.setattr(data, "get_prices", lambda syms, period="2y", force=False: {s: df for s in syms})
    monkeypatch.setattr(data, "market_regime", lambda b=None: {"bear": False, "label": "Bullish"})
    monkeypatch.setattr(data, "get_fundamentals", lambda s: None)
    monkeypatch.setattr(data, "get_news", lambda q, limit=12: None)
    r = lookup.lookup("AAA", {"capital": 100000})
    assert r["ok"]
    low = r["analysis"]["confidence"]["score"] < 50 and r["analysis"]["score"] >= 25
    assert (not low) or "low conviction" in r["verdict"].lower()
    assert r["sizing"]["qty"] >= 1 and r["sizing"]["max_loss_at_stop"] <= 1000 * 1.2
    monkeypatch.setattr(data, "find_symbol", lambda q: [])
    assert lookup.lookup("ZZZ")["ok"] is False
