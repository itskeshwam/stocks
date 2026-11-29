"""Regression tests for the problems an independent review found in the guided-buying code."""
import time
from datetime import date, datetime
from pathlib import Path

import pytest

from advisor import __main__ as cli, analysis as an, chatbot, guide, market, notify, pool, portfolio, tracker, vault
from tests.test_guided import CFG, SCAN, bot, frames, pos  # noqa: F401  (fixtures/helpers)
from tests.test_morning import buy
from tests.conftest import make_prices


# ---------------------------------------------------------------- tracker advice
def test_target_never_lowers_a_stop_and_tells_you_to_modify_the_gtt(monkeypatch):
    df = make_prices(drift=0.003, vol=0.006, seed=12)
    frames(monkeypatch, df)
    last = float(df["Close"].iloc[-1])
    buy_price = float(df["Close"].iloc[-30])
    high_stop = max(buy_price * 1.01, last * 0.97)                    # an existing stop already ABOVE the buy price
    res, upd = tracker.review([pos(df, stop=high_stop, target1=last * 0.9, qty=10)])
    assert res[0]["status"] == "TARGET" and res[0]["new_stop"] >= high_stop and upd[0]["stop"] >= high_stop
    msg = tracker.format_review(res)[0]
    assert "Modify" in msg and "quantity <b>5</b>" in msg


def test_small_position_is_not_advised_to_sell_half(monkeypatch):
    df = make_prices(drift=0.003, vol=0.006, seed=12)
    frames(monkeypatch, df)
    last = float(df["Close"].iloc[-1])
    for qty in (1, 2):                                                # half a Rs 650 share is worth far less than the sell charge
        res, _ = tracker.review([pos(df, stop=1.0, target1=last * 0.9, qty=qty)])
        msg = tracker.format_review(res)[0]
        assert "Sell about half" not in msg and "sell it all" in msg and "Modify" in msg


def test_bought_after_the_last_bar_does_not_write_nan(monkeypatch):
    df = make_prices(seed=5)
    frames(monkeypatch, df)
    p = pos(df, stop=1.0)
    p["bought"] = "2099-01-01"                                         # e.g. bought over the weekend: no bar on/after that date yet
    res, upd = tracker.review([p])
    assert upd[0]["high"] == upd[0]["high"] and upd[0]["high"] >= p["buy_price"]        # not NaN


def test_merge_never_lowers_a_stop_or_loses_flags_and_drops_held():
    current = [{"symbol": "A", "qty": 5, "stop": 120.0, "high": 130.0, "target_alerted": True, "buy_price": 100.0, "bought": "x"},
               {"symbol": "B", "qty": 1, "stop": 10.0, "high": 11.0, "target_alerted": False, "buy_price": 10.0, "bought": "x"},
               {"symbol": "C", "qty": 1, "stop": 1.0, "high": 1.0, "target_alerted": False, "buy_price": 1.0, "bought": "x"}]
    reviewed = [{"symbol": "A", "qty": 2, "stop": 110.0, "high": 125.0, "target_alerted": False},   # stale view of A
                {"symbol": "B", "qty": 1, "stop": 12.0, "high": 14.0, "target_alerted": True}]
    out = {p["symbol"]: p for p in tracker.merge_review(current, reviewed, drop={"C"})}
    assert out["A"]["stop"] == 120.0 and out["A"]["high"] == 130.0 and out["A"]["target_alerted"] is True and out["A"]["qty"] == 5
    assert out["B"]["stop"] == 12.0 and out["B"]["target_alerted"] is True
    assert "C" not in out


# ---------------------------------------------------------------- pool
def test_pool_keeps_growing_on_days_with_no_ideas(home, monkeypatch, capsys):
    monkeypatch.setattr(market, "market_status", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(market, "now_ist", lambda: datetime(2026, 12, 1, 9, 20, tzinfo=market.IST))
    monkeypatch.setattr(cli, "_fresh_scan", lambda cfg: None)                          # the scan failed or found nothing
    assert cli.main(["alerts", "--force"]) == 0
    assert pool.load()["balance"] == 500                                                # today's 500 was still saved


def test_monthly_cap_zero_means_no_limit_everywhere(home):
    unlimited = {**CFG, "monthly_cap": 0}
    assert pool.accrue(unlimited, date(2026, 11, 2))[1] == 500
    assert pool.accrue(unlimited, date(2026, 11, 13))[1] == 4500
    p = pool.plan_today(SCAN, {"balance": 100.0, "deposited_month": 5000.0}, unlimited, set())
    assert p["status"] == "saving" and p["next"]["days"] >= 1 and not p["next"]["capped"]


def test_waiting_estimate_accounts_for_the_monthly_limit():
    cfg = {**CFG, "monthly_cap": 3000}
    p = pool.plan_today(SCAN, {"balance": 1000.0, "deposited_month": 2800.0}, cfg, set())          # only 200 of room left this month
    assert p["status"] == "saving" and p["next"]["capped"] is True and p["next"]["days"] == 1        # 200 / 500 per day, then next month
    msg = notify.format_plan(p, {**SCAN, "regime": {}}, date(2026, 11, 30))
    assert "comes next month" in msg
    nothing_added = pool.plan_today(SCAN, {"balance": 1000.0, "deposited_month": 0.0}, {**CFG, "daily_budget": 0}, set())
    assert nothing_added["next"]["days"] is None
    assert "daily 500" in notify.format_plan(nothing_added, {**SCAN, "regime": {}}, date(2026, 11, 30))


def test_enough_money_is_never_called_too_expensive_because_of_the_cap():
    big_pool = pool.plan_today(SCAN, {"balance": 9000.0, "deposited_month": 3000.0}, {**CFG, "monthly_cap": 3000}, set())
    assert big_pool["status"] == "buy"                                                     # the money is already there


def test_an_extended_stock_is_never_the_buy_pick():
    ext = buy("RUN", 500, 90, extended=True)
    ok = buy("STEADY", 400, 60)
    p = pool.plan_today({"regime": {}, "buys": [ext, ok]}, {"balance": 6000.0}, CFG, set())
    assert p["status"] == "buy" and p["buy"]["idea"]["symbol"] == "STEADY"
    only_ext = pool.plan_today({"regime": {}, "buys": [ext]}, {"balance": 6000.0}, CFG, set())
    assert only_ext["status"] == "wait_dip" and only_ext["buy"] is None
    msg = notify.format_plan(only_ext, {"regime": {}, "buys": [ext]}, date(2026, 11, 30))
    assert "Wait for a dip" in msg and "BUY TODAY" not in msg


# ---------------------------------------------------------------- bot
def test_sold_zero_is_rejected_and_keeps_the_position(bot):
    bot.handle("bought PVRINOX 5 at 1600", date(2026, 11, 30))
    assert "at least 1" in bot.handle("sold PVRINOX 0", date(2026, 12, 1))
    assert tracker.load()[0]["qty"] == 5


def test_pathological_whitespace_is_fast_and_long_messages_are_refused(bot):
    start = time.time()
    r = bot.handle("bought X 2" + " " * 150 + "z", date(2026, 11, 30))
    assert time.time() - start < 0.5 and "did not understand" in r
    assert "too long" in bot.handle("bought X 2" + " " * 5000 + "z", date(2026, 11, 30))
    start = time.time()
    for _ in range(50):
        bot.handle("sold " + "A" * 24 + " " + "1" * 6 + " at " + "9" * 9 + "x", date(2026, 11, 30))
    assert time.time() - start < 2


@pytest.mark.parametrize("msg", ["bought PVRINOX 1 at 1,679", "bought PVRINOX 1 @₹1679", "bought  PVRINOX   1   at   rs. 1679", "BOUGHT PVRINOX 1 AT INR 1679"])
def test_command_normalising_still_understands_real_world_spellings(bot, msg):
    assert "Recorded" in bot.handle(msg, date(2026, 11, 30))
    assert tracker.load()[0]["buy_price"] == 1679


def test_failed_offset_save_never_double_counts_a_purchase(bot, monkeypatch):
    monkeypatch.setattr(notify, "get_credentials", lambda: ("T", "42"))
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    vault.write_json(chatbot._offset_path(), 0)                                          # already initialised
    ups = [{"update_id": 20, "message": {"chat": {"id": 42}, "text": "bought PVRINOX 1 at 1679"}}]
    monkeypatch.setattr(chatbot, "_get_updates", lambda token, offset, timeout: ups)
    real = vault.write_json
    monkeypatch.setattr(chatbot.vault, "write_json", lambda *a, **k: (_ for _ in ()).throw(PermissionError("antivirus has the file")))
    assert chatbot.poll_once() == -1 and chatbot.poll_once() == -1                       # twice: still nothing was acted on
    assert tracker.load() == [] and sent == []
    monkeypatch.setattr(chatbot.vault, "write_json", real)
    assert chatbot.poll_once() == 1 and tracker.load()[0]["qty"] == 1 and len(sent) == 1  # once the save works: exactly one purchase


def test_listener_backs_off_when_telegram_is_unreachable_and_heartbeat_stays_stale(bot, monkeypatch):
    sleeps = []
    monkeypatch.setattr(chatbot.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: -1)
    chatbot._beat_path().write_text("0")
    stamp = chatbot._beat_path().stat().st_mtime
    chatbot.listen(max_loops=6)
    assert sleeps == [10, 20, 40, 60, 60, 60]                                             # growing, capped at a minute
    assert chatbot._beat_path().stat().st_mtime >= stamp                                  # only the initial touch, none per failure
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: 0)
    sleeps.clear()
    chatbot.listen(max_loops=3)
    assert sleeps == []                                                                   # healthy polling does not sleep


# ---------------------------------------------------------------- importer + freshness
def test_old_file_in_downloads_does_not_make_the_data_look_fresh(home, monkeypatch, tmp_path):
    old = tmp_path / "Stocks_Holdings_Statement_1.xlsx"
    old.write_bytes(b"x")
    ten_days_ago = time.time() - 10 * 86400
    import os
    os.utime(old, (ten_days_ago, ten_days_ago))
    monkeypatch.setattr(portfolio, "find_latest_exports", lambda folder=None, max_age_days=14: {"stock_holdings": old})
    stub = {"updated": None, "sources": {"stock_holdings": "2026-11-29"}, "stocks": [1], "mfs": []}
    monkeypatch.setattr(portfolio, "import_files", lambda files: (portfolio.save(stub), {"imported": [{"file": "x", "type": "stock_holdings", "rows": 1}],
                                                                                         "errors": [], "portfolio": stub})[1])
    res = portfolio.import_latest()
    pf = portfolio.load()
    assert pf["sources"]["stock_holdings"] == datetime.fromtimestamp(ten_days_ago).date().isoformat()
    age = portfolio.data_age_days(pf, datetime.fromtimestamp(time.time()).date())
    assert age == 10 and res["file_dates"]["stock_holdings"] == pf["sources"]["stock_holdings"]
    assert "10 days old" in guide.stale_note(pf, datetime.fromtimestamp(time.time()).date())


def test_unreadable_report_is_reported_not_silently_dropped(home, monkeypatch, tmp_path):
    locked = tmp_path / "Stocks_Holdings_Statement_2.xlsx"
    locked.mkdir()                                                                         # reading a directory raises OSError
    monkeypatch.setattr(portfolio, "find_latest_exports", lambda folder=None, max_age_days=14: {"stock_holdings": locked})
    res = portfolio.import_latest()
    assert res["imported"] == [] and res["errors"] and "could not be read" in res["errors"][0]["error"]
    assert "stock_holdings" in res["missing"] and res["found"] == []


def test_import_reply_warns_when_holdings_file_is_old(home, monkeypatch):
    monkeypatch.setattr(market, "now_ist", lambda: datetime(2026, 11, 30, 10, 0, tzinfo=market.IST))
    fake = {"imported": [{"file": "a", "type": "stock_holdings", "rows": 3}], "errors": [], "portfolio": {"stocks": [1, 2, 3], "mfs": []},
            "found": ["stock_holdings"], "missing": ["mf_holdings"], "file_dates": {"stock_holdings": "2026-11-20"}}
    monkeypatch.setattr(portfolio, "import_latest", lambda: fake)
    r = chatbot.handle("import", date(2026, 11, 30))
    assert "more than 3 days ago" in r and "Stocks holdings" in r


# ---------------------------------------------------------------- idea block wording
def test_idea_block_uses_exact_groww_prices_and_does_not_say_closes_below():
    b = buy("XYZ", 1679.37, 80)
    txt = "\n".join(notify._idea_block(b, 1))
    assert "closes below" not in txt and "Stop-loss: sell if it falls to" in txt
    import re
    for amount in re.findall(r"₹([\d,]+\.\d+)", txt):
        assert round(float(amount.replace(",", "")) / 0.05) * 0.05 == pytest.approx(float(amount.replace(",", "")), abs=1e-6), amount
