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


def _scan(buys=()):
    return {"regime": {"label": "Mixed", "nifty": 25000, "vs_200dma_pct": 2}, "buys": list(buys)}


def _idea(sym, price, zone=None):
    z = zone or [price * .98, price * 1.0]
    return {"symbol": sym, "as_of": "2026-12-04", "confidence": {"score": 55}, "reasons": {"positives": ["x"]},
            "plan": {"price": price, "entry_zone": z, "stop_loss": price * .9, "target_1": price * 1.2, "risk_per_share": price * .1, "entry_note": "ok"}}


def test_briefing_roundtrip_and_message(monkeypatch):
    from advisor import briefing, portfolio as pfm
    from tests import fixtures as fx
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    s = briefing.encode_portfolio(pf)
    assert len(s) < briefing.SECRET_LIMIT
    back = briefing.decode_portfolio(s)
    assert back["stocks"] == pf["stocks"] and back["mf_txns"] == pf["mf_txns"] and back["mfs"] == pf["mfs"]
    assert {o["isin"]: o["symbol"] for o in back["stock_orders"]}["INE000A01011"] == "ALPHA"
    blob = json.dumps(back)
    for secret in fx.FAKE.values():
        assert secret not in blob
    res = {"totals": {"value": 5000, "pnl": -300, "day_pnl": -40}, "regime": {"label": "Mixed"},
           "stocks": [{"name": "Eng <India>", "value": 3000, "day_change_pct": -3.7, "pnl_pct": -2.0, "verdict": {"action": "HOLD (in loss, trend intact)"}, "price_check": {"status": "mismatch"}}],
           "actions": [{"priority": 1, "text": "Sell <x>"}, {"priority": 4, "text": "ignored cleanup"}]}
    from datetime import datetime
    now = datetime(2026, 12, 7, 8, 30, tzinfo=data.IST)
    msg = briefing.build_message(_scan(), res, now)
    assert "Good morning - Mon 7 Dec" in msg and "-3.7% on the day" in msg and "Eng &lt;India&gt;" in msg and "Sell &lt;x&gt;" in msg
    assert "ignored cleanup" not in msg and "Price check failed" in msg and "not advice" in msg.lower() and "reply <code>hi</code>" in msg
    quiet = briefing.build_message(None, {**res, "actions": [], "stocks": []}, now)
    assert "No action needed" in quiet


def test_briefing_skips_unaffordable_ideas():
    from advisor import briefing
    res = {"totals": {"value": 35000, "pnl": 0, "day_pnl": 0}, "regime": {}, "stocks": [], "actions": []}
    msg = briefing.build_message(_scan([_idea("BIGPRICE", 27000), _idea("OKPRICE", 800)]), res)
    assert "OKPRICE" in msg and "BIGPRICE" not in msg


def test_live_briefing_flags_ideas_that_ran_up(monkeypatch):
    from advisor import briefing, live
    from datetime import datetime
    monkeypatch.setattr(live, "live_price", lambda sym: {"RAN": 1080.0, "FINE": 995.0}[sym])
    msg = briefing.build_message(_scan([_idea("RAN", 1000, [980, 1000]), _idea("FINE", 1000, [980, 1000])]), None,
                                 datetime(2026, 12, 7, 12, 40, tzinfo=data.IST), live=True)
    assert "Update - Mon 7 Dec, 12:40 PM" in msg and "do not chase" in msg and "still inside the buy zone" in msg


def test_briefing_run_sends_and_logs_nothing_sensitive(monkeypatch):
    from advisor import briefing, portfolio as pfm
    from datetime import datetime
    from tests import fixtures as fx
    pf = pfm.import_files([(k, fn()) for k, fn in fx.ALL.items()])["portfolio"]
    monkeypatch.setenv("PORTFOLIO_DATA", briefing.encode_portfolio(pf))
    monkeypatch.setattr(briefing.market, "now_ist", lambda: datetime(2026, 12, 7, 8, 30, tzinfo=data.IST))
    sent, logs = [], []
    monkeypatch.setattr(briefing.scanner, "run_scan", lambda *a, **k: _scan())
    monkeypatch.setattr(briefing.analysis, "analyze_portfolio", lambda *a, **k: {"totals": {"value": 1234, "pnl": 5, "day_pnl": 1}, "regime": {}, "stocks": [], "actions": []})
    monkeypatch.setattr(briefing.notify, "send", lambda m, *a, **k: sent.append(m) or True)
    assert briefing.run(ci=True, log=logs.append) == 0
    assert "1,234" in sent[0] and all("1,234" not in l and "ALPHA" not in l for l in logs)
    monkeypatch.setattr(briefing.scanner, "run_scan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    sent.clear()
    assert briefing.run(ci=True, log=logs.append) == 1 and "failed" in sent[0].lower() and "boom" not in sent[0]


def test_briefing_not_sent_on_weekend_unless_live(monkeypatch):
    from advisor import briefing
    from datetime import datetime
    monkeypatch.setattr(briefing.market, "now_ist", lambda: datetime(2026, 12, 6, 8, 30, tzinfo=data.IST))   # a Sunday
    sent = []
    monkeypatch.setattr(briefing.notify, "send", lambda m, *a, **k: sent.append(m) or True)
    monkeypatch.setattr(briefing.scanner, "run_scan", lambda *a, **k: _scan())
    assert briefing.run(ci=True, log=lambda *_: None) == 0 and not sent
    assert briefing.run(ci=True, live=True, log=lambda *_: None) == 0 and sent       # "hi" on a Sunday still answers


def test_price_cache_never_serves_partial_day_after_close(tmp_path):
    import os
    from datetime import datetime, timedelta
    I = data.IST
    p = tmp_path / "px.csv"; p.write_text("x")
    def stamp(dt): os.utime(p, (dt.timestamp(), dt.timestamp()))
    fri_2pm = datetime(2026, 12, 4, 14, 0, tzinfo=I)       # during the session: partial candle
    stamp(fri_2pm)
    assert not data.price_cache_ok(p, datetime(2026, 12, 4, 20, 0, tzinfo=I)), "mid-session cache must be refreshed after the close"
    assert not data.price_cache_ok(p, datetime(2026, 12, 6, 10, 0, tzinfo=I))
    stamp(datetime(2026, 12, 4, 16, 30, tzinfo=I))           # fetched after final close
    assert data.price_cache_ok(p, datetime(2026, 12, 6, 10, 0, tzinfo=I)), "final-close cache is valid all weekend"
    assert data.price_cache_ok(p, datetime(2026, 12, 7, 9, 0, tzinfo=I)), "and until Monday's session"
    assert not data.price_cache_ok(p, datetime(2026, 12, 7, 12, 0, tzinfo=I)), "during a session only <10 min old"
    stamp(datetime(2026, 12, 7, 11, 55, tzinfo=I))
    assert data.price_cache_ok(p, datetime(2026, 12, 7, 12, 0, tzinfo=I))
    assert not data.price_cache_ok(tmp_path / "missing.csv")


def test_verify_price_statuses(monkeypatch):
    from datetime import date
    monkeypatch.setattr(data, "market_open", lambda now=None: False)
    off = {"date": date(2026, 12, 4), "close": {"ENGINERSIN": 299.05}}
    v = data.verify_price("ENGINERSIN", 299.05, "2026-12-04", off)
    assert v["status"] == "verified" and "official close" in v["text"]
    assert data.verify_price("ENGINERSIN", 299.30, "2026-12-04", off)["status"] == "verified"   # within 0.3%
    m = data.verify_price("ENGINERSIN", 310.0, "2026-12-04", off)
    assert m["status"] == "mismatch" and "WARNING" in m["text"] and m["diff_pct"] > 3
    assert data.verify_price("ZZZ", 10, "2026-12-04", off)["status"] == "unverified"
    assert data.verify_price("ENGINERSIN", 299.05, "2026-12-03", off)["status"] == "unverified"  # different day: never compare
    monkeypatch.setattr(data, "market_open", lambda now=None: True)
    monkeypatch.setattr(data, "now_ist", lambda: datetime_(2026, 12, 7, 11, 0))
    assert data.verify_price("ENGINERSIN", 300, "2026-12-07", off)["status"] == "live"


from datetime import datetime as _dt


def datetime_(*a):
    return _dt(*a, tzinfo=data.IST)
