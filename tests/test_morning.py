"""Morning digest: market-open gate, exactly 3 ideas, completed-bar-only scoring, new/continuing tags."""
from datetime import date, datetime

import pandas as pd
import pytest

from advisor import __main__ as cli, analysis as an, data, market, notify


def ist(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=market.IST)


# ------------------------------------------------------------------ market open / closed
def test_weekend_is_closed_without_any_network(monkeypatch):
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: pytest.fail("must not probe on a weekend"))
    ok, why = market.market_status(ist(2026, 11, 29, 9, 20))      # a Sunday
    assert ok is False and "Sunday" in why


def test_weekday_holiday_detected_from_live_data(monkeypatch):
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: False)
    ok, why = market.market_status(ist(2026, 12, 25, 9, 20))      # Friday, but no bar for today
    assert ok is False and "holiday" in why


def test_weekday_open_and_fail_open_when_probe_cannot_tell(monkeypatch):
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: True)
    assert market.market_status(ist(2026, 11, 30, 9, 20))[0] is True
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: None)   # Yahoo down: never skip a real trading day
    assert market.market_status(ist(2026, 11, 30, 9, 20))[0] is True


def test_catch_up_run_before_9am_is_skipped_so_the_0920_run_is_the_only_one(monkeypatch):
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: pytest.fail("market has not opened yet"))
    ok, why = market.market_status(ist(2026, 11, 30, 8, 50))
    assert ok is False and "09:20" in why


def test_run_between_9_and_open_waits_for_the_open_then_checks_holiday(monkeypatch):
    slept = []
    monkeypatch.setattr(market.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(market, "now_ist", lambda: ist(2026, 12, 25, 9, 16))       # clock after the wait
    monkeypatch.setattr(market, "_nifty_traded_on", lambda d: False)               # Christmas: no trading
    ok, why = market.market_status(ist(2026, 12, 25, 9, 5), wait=True)
    assert ok is False and "holiday" in why and slept and 600 < slept[0] < 700      # ~11.5 minutes
    slept.clear()
    ok, _ = market.market_status(ist(2026, 12, 25, 9, 5), wait=False)                # no wait/probe requested: still sends
    assert ok is True and not slept


def test_last_completed_session():
    assert market.last_completed_session(ist(2026, 11, 30, 9, 20)) == date(2026, 11, 27)   # Mon morning -> Friday
    assert market.last_completed_session(ist(2026, 11, 30, 16, 0)) == date(2026, 11, 30)   # Mon after close -> Monday
    assert market.last_completed_session(ist(2026, 11, 30, 14, 0)) == date(2026, 11, 27)   # Mon mid-session -> Friday
    assert market.last_completed_session(ist(2026, 11, 29, 12, 0)) == date(2026, 11, 27)   # Sunday -> Friday
    assert market.last_completed_session(ist(2026, 12, 1, 9, 20)) == date(2026, 11, 30)    # Tue morning -> Monday


def test_alerts_command_skips_on_closed_market_unless_forced(monkeypatch, capsys):
    monkeypatch.setattr(market, "market_status", lambda *a, **k: (False, "it is Sunday: the Indian market is closed at weekends"))
    from advisor import portfolio
    monkeypatch.setattr(portfolio, "load", lambda: pytest.fail("must stop before touching the portfolio"))
    assert cli.main(["alerts"]) == 0
    assert "Nothing sent" in capsys.readouterr().out
    monkeypatch.setattr(portfolio, "load", lambda: {})          # with --force it proceeds (no portfolio, no scan: nothing to say)
    monkeypatch.setattr(cli, "_fresh_scan", lambda cfg: None)
    assert cli.main(["alerts", "--force", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "sending anyway" in out and "Nothing to send" in out


# ------------------------------------------------------------------ partial bar
def test_partial_today_bar_dropped_only_while_market_is_open():
    df = pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=pd.to_datetime(["2026-11-26", "2026-11-27", "2026-11-30"]))
    assert len(data.drop_partial_bar(df, datetime(2026, 11, 30, 9, 20))) == 2    # market open: today's bar is unfinished
    assert len(data.drop_partial_bar(df, datetime(2026, 11, 30, 16, 5))) == 3    # after the close it is complete
    assert len(data.drop_partial_bar(df, datetime(2026, 11, 30, 8, 55))) == 3    # before the open there is no new bar anyway
    assert len(data.drop_partial_bar(df, datetime(2026, 11, 28, 11, 0))) == 3    # Saturday


# ------------------------------------------------------------------ exactly 3 ideas, sized
def buy(sym, price, score, extended=False, as_of="2026-11-27"):
    note = "Price looks extended - wait" if extended else "Price is not extended"
    atr = price * 0.02
    return {"symbol": sym, "name": sym.title(), "action": "BUY - strong signal", "score": score, "as_of": as_of,
            "confidence": {"score": 50}, "reasons": {"positives": ["Above its 50-day average"]},
            "plan": {"price": price, "entry_zone": [price - atr, price + atr], "entry_note": note, "stop_loss": price - 3 * atr,
                     "risk_per_share": 3 * atr, "risk_pct": 6.0, "target_1": price + 6 * atr, "target_2": price + 10 * atr}}


SCAN = {"regime": {"label": "Uptrend", "nifty": 25000, "vs_200dma_pct": 5, "bear": False}, "buys": [
    buy("EXT1", 500, 80, extended=True), buy("AAA", 400, 70), buy("BBB", 300, 65), buy("CCC", 200, 60), buy("DDD", 150, 55)]}


def test_redeploy_returns_three_ideas_buyable_now_first():
    cfg = {**an.DEFAULT_SETTINGS, "capital": 50000}
    r = an.redeploy_ideas(SCAN, cfg, 0, 0, 0, set())
    syms = [p["symbol"] for p in r["picks"]]
    assert len(syms) == 3
    assert syms == ["AAA", "BBB", "CCC"]                         # EXT1 scores highest but needs a dip, so it ranks after
    assert sum(p["amount"] for p in r["picks"]) <= r["satellite_budget"]   # buying all three stays inside the budget
    assert all(p["qty"] >= 1 and p["est_cost"] > 0 for p in r["picks"])


def test_redeploy_skips_held_and_unaffordable_to_still_reach_three():
    cfg = {**an.DEFAULT_SETTINGS, "capital": 20000}              # satellite budget 8,000 -> about 2,666 per slot
    scan = {**SCAN, "buys": [buy("BIG", 9000, 90)] + SCAN["buys"]}
    syms = [p["symbol"] for p in an.redeploy_ideas(scan, cfg, 0, 0, 0, {"AAA"})["picks"]]
    assert "BIG" not in syms and "AAA" not in syms and len(syms) == 3


def sized(scan, capital, total=100000, freed=10209):
    cfg = {**an.DEFAULT_SETTINGS, "capital": capital, "risk_per_trade_pct": 5, "max_position_pct": 50}
    return an.redeploy_ideas(scan, cfg, total, freed, 0, set())


def test_budget_fits_two_pricey_stocks_instead_of_returning_nothing():
    """Regression: a per-slot cap of budget/3 skipped every 3,000-rupee stock although two of them fit the budget."""
    scan = {"regime": {}, "buys": [buy("AAA", 3000, 70), buy("BBB", 3000, 65), buy("CCC", 3000, 60)]}
    r = sized(scan, 10000)                                    # satellite budget about 8,084
    assert [p["symbol"] for p in r["picks"]] == ["AAA", "BBB"]
    assert sum(p["amount"] for p in r["picks"]) <= r["satellite_budget"] and "fits" not in r["note"]


def test_best_ranked_stock_is_not_dropped_for_being_pricey():
    scan = {"regime": {}, "buys": [buy("TOP", 3000, 80), buy("S1", 500, 70), buy("S2", 500, 65)]}
    syms = [p["symbol"] for p in sized(scan, 10000)["picks"]]
    assert syms[0] == "TOP" and len(syms) == 3


def test_idle_budget_is_used_when_fewer_than_three_stocks_qualify():
    one = {"regime": {}, "buys": [buy("ONLY", 1679, 70)]}
    p = sized(one, 10000)["picks"][0]
    assert p["qty"] > 1 and p["amount"] <= sized(one, 10000)["satellite_budget"]     # not stuck at 1 share


def test_dropped_candidates_have_no_effect_on_unusable_plans():
    bad = buy("BAD", 100, 90)
    bad["plan"]["risk_per_share"] = 0                          # zero risk/share would divide by zero
    nan = buy("NOPRICE", 100, 85)
    nan["plan"]["price"] = 0
    scan = {"regime": {}, "buys": [bad, nan, buy("OK", 400, 60)]}
    assert [p["symbol"] for p in sized(scan, 10000)["picks"]] == ["OK"]


# ------------------------------------------------------------------ Telegram message splitting
def test_long_messages_split_on_lines_and_keep_html_balanced():
    lines = [f"â€¢ Buy about <b>{i} shares â‰ˆ â‚¹5,037</b> near <b>â‚¹1,554</b> - max loss â‰ˆ â‚¹376" for i in range(120)]
    chunks = notify.split_message("\n".join(lines))
    assert len(chunks) > 1 and all(len(c) <= 3900 for c in chunks)
    assert all(c.count("<b>") == c.count("</b>") for c in chunks)
    assert "\n".join(chunks) == "\n".join(lines)               # nothing lost or duplicated


def test_single_huge_line_is_still_split():
    assert all(len(c) <= 3900 for c in notify.split_message("x" * 9000))


# ------------------------------------------------------------------ message
def test_message_shows_three_ideas_date_price_note_and_budget_total():
    cfg = {**an.DEFAULT_SETTINGS, "capital": 50000}
    picks = an.redeploy_ideas(SCAN, cfg, 0, 0, 0, set())
    msg = notify.format_ideas(SCAN, picks["picks"], picks["budget"], set(), extra_cash=50000, today=date(2026, 11, 30))
    assert "Today's 3 stock ideas - Mon 30 Nov" in msg
    assert msg.count("Stop-loss: sell if it falls to") == 3
    assert "Prices are from the last close (Fri 27 Nov)" in msg
    assert "Buying all 3 would use about" in msg and "Broker + tax costs" in msg


def test_message_says_so_when_fewer_than_three_qualify():
    scan = {**SCAN, "buys": SCAN["buys"][1:3]}
    msg = notify.format_ideas(scan, None, 0, set(), today=date(2026, 11, 30))
    assert "Only 2 of 3" in msg


def test_unsized_message_without_budget_still_gives_three_and_ranks_buyable_first():
    msg = notify.format_ideas(SCAN, None, 0, set(), today=date(2026, 11, 30))
    assert "Aaa" in msg and "Bbb" in msg and "Ccc" in msg
    assert "Ext1" not in msg                      # top scorer, but it needs a dip, so buyable-now stocks fill the 3 slots
    assert msg.count("Stop-loss: sell if it falls to") == 3 and "advisor budget" in msg


def test_cloud_scan_message_is_generic_top3():
    msg = notify.format_scan(SCAN, today=date(2026, 11, 30))
    assert "top 3 ideas" in msg and msg.count("Stop-loss: sell if it falls to") == 3 and "not personalised" in msg


def test_budget_label_names_only_real_sources():
    scan = {"regime": {}, "buys": [buy("AAA", 400, 70)]}
    pick = [{"symbol": "AAA", "qty": 3, "amount": 1200, "max_loss": 100, "est_cost": 20, "cost_pct": 1.7}]
    freed_only = notify.format_ideas(scan, pick, 10209, set(), extra_cash=0, freed=10209, today=date(2026, 11, 30))
    assert "money freed by the EXIT/SELL suggestions" in freed_only and "your extra cash" not in freed_only
    cash_only = notify.format_ideas(scan, pick, 10000, set(), extra_cash=10000, freed=0, today=date(2026, 11, 30))
    assert "your extra cash" in cash_only and "freed" not in cash_only
    assert "costs take a big bite" in cash_only                                    # 1.7% >= 1.5% warns


# ------------------------------------------------------------------ scan freshness
def test_scan_made_before_the_last_close_is_refreshed(monkeypatch):
    from advisor import scanner
    old = {"buys": [{"as_of": "2026-11-27"}], "generated_at": "x"}                    # built on Friday's bar
    monkeypatch.setattr(scanner, "load_scan", lambda: old)
    monkeypatch.setattr(scanner, "scan_age_hours", lambda: 19.0)                      # young enough by the clock
    monkeypatch.setattr(market, "now_ist", lambda: ist(2026, 12, 1, 9, 20))           # Tuesday: Monday's close exists
    fresh = {"buys": [{"as_of": "2026-11-30"}]}
    monkeypatch.setattr(scanner, "run_scan", lambda *a, **k: fresh)
    assert cli._fresh_scan({}) is fresh
    monkeypatch.setattr(market, "now_ist", lambda: ist(2026, 11, 30, 9, 20))          # Monday: Friday's bar IS the newest
    monkeypatch.setattr(scanner, "run_scan", lambda *a, **k: pytest.fail("scan was already current"))
    assert cli._fresh_scan({}) is old


# ------------------------------------------------------------------ new / continuing tags
def test_malformed_history_never_crashes_or_blocks_the_message(home):
    from advisor import vault
    p = home / "seen.sav"
    for bad in (["not", "a", "dict"], {"A": {"first": "2026-11-01"}}, {"A": "str"}, {"A": {"first": "x", "last": "y"}}):
        vault.write_json(p, bad)
        assert cli._first_seen(p, date(2026, 12, 2)) == {}
        cli._save_seen(p, ["AAA"], date(2026, 12, 2))                                   # self-heals instead of raising
        assert cli._first_seen(p, date(2026, 12, 2)) == {"AAA": "2026-12-02"}


def test_idea_stays_continuing_across_a_long_weekend(home):
    p = home / "seen.sav"
    cli._save_seen(p, ["AAA"], date(2026, 11, 27))                                      # Friday
    assert cli._first_seen(p, date(2026, 12, 1)) == {"AAA": "2026-11-27"}               # Tuesday after a Monday holiday


def test_history_tags_new_and_continuing_ideas(home):
    p = home / "seen.sav"
    d1, d2 = date(2026, 11, 30), date(2026, 12, 2)
    assert cli._first_seen(p, d1) == {}
    cli._save_seen(p, ["AAA", "BBB"], d1)
    seen = cli._first_seen(p, d2)
    assert seen == {"AAA": "2026-11-30", "BBB": "2026-11-30"}
    msg = notify.format_ideas(SCAN, None, 0, set(), first_seen=seen, today=d2)
    assert "on the list for 2 days" in msg and "new today" in msg           # AAA/BBB continue, CCC is new
    cli._save_seen(p, ["AAA"], d2)
    assert cli._first_seen(p, d2)["AAA"] == "2026-11-30"                      # first-seen date is kept
    assert cli._first_seen(p, date(2026, 12, 20)) == {}                       # gone for >3 days = new again


# ------------------------------------------------------------------ scheduling helper
def test_local_time_conversion_is_hh_mm():
    local, crossed = cli._local_time_for_ist("09:20")
    assert len(local) == 5 and local[2] == ":" and isinstance(crossed, bool)
