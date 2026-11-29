"""Pool, Groww guide, Telegram replies, tracked stops, weekend reminder, report pickup."""
import os
import time
from datetime import date, datetime

import pandas as pd
import pytest

from advisor import __main__ as cli, analysis as an, chatbot, data, guide, notify, pool, portfolio, tracker, vault
from tests.conftest import make_prices
from tests.test_morning import buy

CFG = {**an.DEFAULT_SETTINGS}  # daily 500, monthly cap 10,000, max cost 1.5%


# ------------------------------------------------------------------ Groww charges
def test_round_trip_cost_matches_groww_published_rates():
    table = {100: 35.62, 500: 36.51, 1000: 37.62, 2500: 40.96, 5000: 46.52, 10000: 69.45}
    for amount, cost in table.items():
        assert an.round_trip_cost(amount) == pytest.approx(cost, abs=0.02)
    assert pool.min_buy_amount(1.5) == 2800
    assert pool.cost_pct(500) > 7 and pool.cost_pct(2800) <= 1.5          # why tiny buys are a bad idea


# ------------------------------------------------------------------ pool accrual
def test_pool_adds_daily_once_and_skips_weekends(home):
    st, add = pool.accrue(CFG, date(2026, 11, 30))                         # Monday: first run counts today
    assert add == 500 and st["balance"] == 500
    assert pool.accrue(CFG, date(2026, 11, 30))[1] == 0                    # same day again: nothing
    assert pool.accrue(CFG, date(2026, 12, 1))[1] == 500                   # Tuesday
    assert pool.accrue(CFG, date(2026, 12, 5))[1] == 1500                  # Saturday: Wed, Thu, Fri were market days
    assert pool.accrue(CFG, date(2026, 12, 6))[1] == 0                     # Sunday: no market day since Saturday
    assert pool.accrue(CFG, date(2026, 12, 7))[1] == 500                   # Monday


def test_pool_catches_up_missed_weekdays_and_respects_monthly_cap(home):
    pool.accrue(CFG, date(2026, 11, 2))                                    # Monday: +500
    st, add = pool.accrue(CFG, date(2026, 11, 13))                         # PC off for 9 weekdays: every saved day is credited
    assert add == 4500 and st["deposited_month"] == 5000
    _, add2 = pool.accrue({**CFG, "monthly_cap": 5000}, date(2026, 11, 20))
    assert add2 == 0                                                       # cap reached: nothing more this month
    st, add3 = pool.accrue({**CFG, "monthly_cap": 5200}, date(2026, 11, 27))
    assert add3 == 200 and st["deposited_month"] == 5200                   # only the room left under a 5,200 cap


def test_pool_month_rollover_and_adjust_never_negative(home):
    pool.accrue(CFG, date(2026, 11, 30))
    st, _ = pool.accrue(CFG, date(2026, 12, 1))
    assert st["month"] == "2026-12" and st["deposited_month"] == 500
    assert pool.adjust(-99999)["balance"] == 0
    assert pool.set_balance(1234)["balance"] == 1234


# ------------------------------------------------------------------ today's plan
SCAN = {"regime": {}, "buys": [buy("AAA", 1679, 80), buy("BBB", 400, 70), buy("CCC", 300, 60), buy("DDD", 250, 50)]}


def test_plan_saving_when_pool_below_minimum():
    p = pool.plan_today(SCAN, {"balance": 1000.0}, CFG, set())
    assert p["status"] == "saving" and p["buy"] is None
    assert [b["symbol"] for b in p["ideas"]] == ["AAA", "BBB", "CCC"]                # 3 ideas to watch
    nx = p["next"]                                                                    # the cheapest acceptable purchase among them
    assert nx["idea"]["symbol"] == "BBB" and nx["qty"] == 7 and nx["amount"] >= 2800 and p["days_to_go"] == 4
    assert pool.cost_pct(nx["amount"]) <= 1.5


def test_plan_tells_what_it_is_waiting_for_when_one_share_costs_too_much_in_fees():
    """Real case: 3,000 saved, shares cost 1,698 / 2,329 / 4,122. One share of any would cost >1.5% in charges."""
    scan = {"regime": {}, "buys": [buy("PVR", 1679, 80), buy("EMC", 2284, 70), buy("ACU", 4040, 60)]}
    p = pool.plan_today(scan, {"balance": 3000.0}, CFG, set())
    assert p["status"] == "saving" and p["next"]["amount"] > 3000 and p["next"]["qty"] >= 2 and p["days_to_go"] >= 1
    msg = notify.format_plan(p, {**scan, "regime": {}}, date(2026, 11, 30))
    assert "no buy today" in msg and "more market day" in msg and "Next buy" in msg


def test_plan_buys_one_stock_with_a_limit_price_and_sensible_fees():
    p = pool.plan_today(SCAN, {"balance": 5000.0}, CFG, set())
    b = p["buy"]
    assert p["status"] == "buy" and b["idea"]["symbol"] == "AAA" and b["qty"] == 2 and b["limit"] >= 1679
    assert b["amount"] <= 5000 and b["cost_pct"] <= 1.5 and b["max_loss"] > 0


def test_top_idea_is_skipped_when_one_share_would_cost_too_much_in_fees():
    """With 3,000 saved, one 1,679 share costs ~2.4% in fixed Groww charges: buy the next idea that fits instead."""
    p = pool.plan_today(SCAN, {"balance": 3000.0}, CFG, set())
    assert p["status"] == "buy" and p["buy"]["idea"]["symbol"] == "BBB" and p["buy"]["cost_pct"] <= 1.5
    scan = {**SCAN, "regime": {}}
    assert "AAA ranks higher" in notify.format_plan(p, scan, date(2026, 11, 30))


def test_plan_skips_held_and_reports_too_expensive_or_empty():
    assert pool.plan_today(SCAN, {"balance": 3000.0}, CFG, {"AAA"})["buy"]["idea"]["symbol"] == "BBB"
    pricey = {"regime": {}, "buys": [buy("BIG", 90000, 90)]}
    assert pool.plan_today(pricey, {"balance": 3000.0}, CFG, set())["status"] == "too_expensive"
    assert pool.plan_today(SCAN, {"balance": 3000.0}, CFG, {"AAA", "BBB", "CCC", "DDD"})["status"] == "no_ideas"


# ------------------------------------------------------------------ Groww guide wording
def test_guide_uses_verified_groww_labels_and_never_the_wrong_ones():
    text = "\n".join(guide.buy_steps("PVRINOX", 2, 1698, 3396) + guide.stoploss_steps("PVRINOX", 2, 1554))
    for must in ("Stocks", "Buy", "Delivery", "Limit", "GTT Order", "top-right", "Orders", "GTT Orders", "Verify Holdings", "DDPI"):
        assert must in text, must
    for banned in ("Invest now", "One time", "left corner", "one-time"):
        assert banned.lower() not in text.lower(), banned
    assert "bought PVRINOX 2 at 1698" in text                                         # the reply the bot understands
    assert "AFTER the shares appear in Holdings" in text
    assert "Intraday" in text and "MTF" in text                                       # warns off the wrong products


def test_order_prices_sit_on_the_nse_tick_grid():
    assert guide.tick(1697.92, up=True) == 1697.95 and guide.tick(1553.63, up=False) == 1553.60
    assert guide.tick(100.0, up=True) == 100.0 and guide.tick(100.0, up=False) == 100.0
    p = pool.plan_today(SCAN, {"balance": 5000.0}, CFG, set())
    assert round(p["buy"]["limit"] / 0.05) * 0.05 == pytest.approx(p["buy"]["limit"])
    t = guide.ticket(SCAN["buys"][0])
    assert "Limit ₹1,7" in t and not any(x in t for x in ("1,553.63", "1,697.92"))
    assert "₹" in guide.stoploss_steps("X", 1, 1553.63)[3] and "1,553.6" in guide.stoploss_steps("X", 1, 1553.63)[3]


def test_generic_guide_has_no_made_up_numbers():
    g = guide.generic_guide()
    assert "the quantity in my message" in g and "₹100" not in g and guide.UI_NOTE in g


def test_daily_message_is_short_with_one_line_per_pick_and_a_two_line_note():
    scan = {**SCAN, "regime": {"label": "Mixed", "nifty": 25607}}
    buy_day = notify.format_plan(pool.plan_today(scan, {"balance": 5000.0, "deposited_month": 5000}, CFG, set()), scan, date(2026, 11, 30))
    wait_day = notify.format_plan(pool.plan_today(scan, {"balance": 1000.0, "deposited_month": 1000}, CFG, set()), scan, date(2026, 11, 30))
    for msg in (buy_day, wait_day):
        assert len(msg) < 1300 and len(msg.splitlines()) <= 14, msg                   # the whole message fits one screen
        picks = [ln for ln in msg.splitlines() if ln[:2] in ("1.", "2.", "3.")]
        assert len(picks) == 3 and all("· target" in ln and "· stop-loss" in ln for ln in picks)
        assert "NOTE:" in msg and "GTT Order" in msg and "guide" in msg and "How to buy" not in msg   # full steps only on request
    assert "BUY TODAY: AAA × 2" in buy_day and "limit ₹1,7" in buy_day and "bought AAA 2 at" in buy_day
    assert "no buy today" in wait_day and "4 more market days" in wait_day and "≈ ₹2,856" in wait_day


def test_pick_line_reads_like_a_plain_sentence():
    b = buy("XYZ", 127, 80)
    ln = notify._pick_line(b, 1)
    assert ln.startswith("1. <b>XYZ</b> - buy around ₹127 (pay no more than ₹") and "· target ₹" in ln and "· stop-loss ₹" in ln
    ext = notify._pick_line(buy("RUN", 500, 90, extended=True), 2)
    assert "wait for a dip to" in ext and "last close ₹500" in ext


# ------------------------------------------------------------------ Telegram replies
@pytest.fixture
def bot(monkeypatch, home):
    monkeypatch.setattr(chatbot, "_last_close", lambda s: 1700.0 if s == "PVRINOX" else None)
    monkeypatch.setattr(tracker, "plan_for", lambda s, scan=None: {"stop": 1554.0, "target1": 1930.0, "target2": 2118.0, "price": 1700.0})
    pool.set_balance(3000)
    return chatbot


def test_bought_is_tracked_and_comes_out_of_the_pool(bot):
    r = bot.handle("bought PVRINOX 1 at 1679", date(2026, 11, 30))
    assert "Tracking" in r and "1,554" in r and "GTT Order" in r
    assert tracker.load()[0]["qty"] == 1 and pool.load()["balance"] == pytest.approx(3000 - 1679)


@pytest.mark.parametrize("msg", ["bought pvrinox 1 at 1679", "Bought PVRINOX 1 @ 1679", "/bought PVRINOX 1 1679", "buy PVRINOX 1 at ₹1679", "bought PVRINOX.NS 1 at rs 1679"])
def test_bought_accepts_natural_spellings(bot, msg):
    assert "Tracking" in bot.handle(msg, date(2026, 11, 30))


def test_bought_rejects_typos_and_unknown_symbols(bot):
    assert "far from" in bot.handle("bought PVRINOX 1 at 16790", date(2026, 11, 30))
    assert "could not find prices" in bot.handle("bought NOSUCH 1 at 10", date(2026, 11, 30))
    assert tracker.load() == [] and pool.load()["balance"] == 3000
    assert "did not understand" in bot.handle("bought", date(2026, 11, 30))


def test_bought_without_price_uses_latest_close_and_says_so(bot):
    r = bot.handle("bought PVRINOX 1", date(2026, 11, 30))
    assert "used the latest" in r and tracker.load()[0]["buy_price"] == 1700.0


def test_sold_removes_and_reports_profit(bot):
    bot.handle("bought PVRINOX 2 at 1600", date(2026, 11, 30))
    r = bot.handle("sold PVRINOX 2 at 1700", date(2026, 12, 1))
    assert "Removed" in r and "+₹200" in r and "GTT" in r and tracker.load() == []
    assert "not tracking" in bot.handle("sold PVRINOX", date(2026, 12, 1))


def test_pool_commands_and_command_suffix(bot):
    assert "Pool set" in bot.handle("pool 4000", date(2026, 11, 30)) and pool.load()["balance"] == 4000
    assert "₹4,000" in bot.handle("/pool@MyBot", date(2026, 11, 30))
    assert "₹800 each market day" in bot.handle("daily 800", date(2026, 11, 30))
    assert "at most ₹12,000 a month" in bot.handle("monthly 12000", date(2026, 11, 30))
    assert "did not understand" in bot.handle("what?", date(2026, 11, 30))
    assert "bought SYMBOL QTY at PRICE" in bot.handle("help", date(2026, 11, 30)) or "bought SYMBOL" in bot.handle("help", date(2026, 11, 30))


def test_only_the_owner_is_obeyed_and_replies_are_sent(bot, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    ups = [{"update_id": 5, "message": {"chat": {"id": 111}, "text": "pool 1"}},          # a stranger
           {"update_id": 6, "message": {"chat": {"id": 42}, "text": "pool 2500"}},        # the owner
           {"update_id": 7, "message": {"chat": {"id": 42}, "sticker": {}}}]              # no text: ignored
    assert chatbot.process_updates(ups, "42", date(2026, 11, 30)) == 8
    assert len(sent) == 1 and pool.load()["balance"] == 2500


def test_a_crashing_handler_does_not_kill_the_listener(bot, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    monkeypatch.setattr(chatbot, "handle", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert chatbot.process_updates([{"update_id": 1, "message": {"chat": {"id": 42}, "text": "x"}}], "42") == 2
    assert "went wrong" in sent[0]


def test_first_poll_skips_old_backlog_then_answers_new_messages(bot, monkeypatch):
    monkeypatch.setattr(notify, "get_credentials", lambda: ("T", "42"))
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    queue = [[{"update_id": 10, "message": {"chat": {"id": 42}, "text": "hi"}}],           # old "hi" from setup day
             [{"update_id": 11, "message": {"chat": {"id": 42}, "text": "pool"}}]]
    monkeypatch.setattr(chatbot, "_get_updates", lambda token, offset, timeout: queue.pop(0) if queue else [])
    assert chatbot.poll_once() == 0 and sent == []                                        # backlog skipped
    assert chatbot.poll_once() == 1 and len(sent) == 1                                    # a real command is answered


# ------------------------------------------------------------------ tracked stocks
def frames(monkeypatch, df):
    bench = make_prices(seed=99)
    monkeypatch.setattr(tracker, "_frames", lambda syms: ({s: s + ".NS" for s in syms}, {s + ".NS": df for s in syms} | {data.BENCH: bench}, bench["Close"]))


def pos(df, stop, **kw):
    return {"symbol": "AAA", "qty": 2, "buy_price": float(df["Close"].iloc[-30]), "bought": str(df.index[-30].date()), "stop": stop,
            "initial_stop": stop, "target1": None, "target2": None, "high": float(df["Close"].iloc[-30]), "target_alerted": False, **kw}


def test_trailing_stop_only_moves_up_and_is_reported(monkeypatch):
    df = make_prices(drift=0.004, vol=0.006, seed=11)
    frames(monkeypatch, df)
    res, upd = tracker.review([pos(df, stop=1.0)])
    assert res[0]["status"] == "HOLD" and res[0]["raised"] and upd[0]["stop"] > 1.0 and upd[0]["stop"] < float(df["Close"].iloc[-1])
    first = upd[0]["stop"]
    res2, upd2 = tracker.review(upd)                                                       # same data again: no change, never lower
    assert upd2[0]["stop"] >= first and not res2[0]["raised"]
    assert "Raise stop-loss" in "\n".join(tracker.format_review(res))


def test_stop_hit_means_sell_and_target_is_announced_once(monkeypatch):
    df = make_prices(drift=0.003, vol=0.006, seed=12)
    frames(monkeypatch, df)
    last = float(df["Close"].iloc[-1])
    res, _ = tracker.review([pos(df, stop=last * 1.1)])
    assert res[0]["status"] == "SELL" and "SELL now" in tracker.format_review(res)[0]
    res, upd = tracker.review([pos(df, stop=1.0, target1=last * 0.9, qty=10)])
    msg = tracker.format_review(res)[0]
    assert res[0]["status"] == "TARGET" and "Sell half" in msg and "GTT → Modify" in msg and "qty 5" in msg
    res2, _ = tracker.review(upd)
    assert res2[0]["status"] != "TARGET"                                                   # not repeated every day


def test_no_price_data_is_reported_not_fatal(monkeypatch):
    monkeypatch.setattr(tracker, "_frames", lambda syms: ({s: s + ".NS" for s in syms}, {}, None))
    res, upd = tracker.review([{"symbol": "AAA", "qty": 1, "buy_price": 10.0, "bought": "2026-11-01", "stop": 9.0}])
    assert res[0]["status"] == "NO_DATA" and upd and "no prices" in tracker.format_review(res)[0]


def test_corrupt_tracker_file_is_ignored(home):
    vault.write_json(tracker._path(), [{"symbol": "A"}, "junk", {"symbol": "B", "qty": "x", "buy_price": 1, "bought": "x"}])
    assert tracker.load() == []


# ------------------------------------------------------------------ weekend reminder + file pickup
def test_weekend_reminder_names_every_file_and_the_two_ways_to_send(home):
    pf = {"updated": "2026-11-24T10:00:00+00:00", "sources": {"stock_holdings": "2026-11-24", "mf_holdings": "2026-11-24"}, "stocks": [1]}
    msg = guide.weekend_reminder(pf, date(2026, 11, 28))                                # a Saturday
    for must in ("Holdings Statement", "Order History", "P&amp;L Report", "needed every week", "only if you bought or sold",
                 "once a month", "profile icon", "reply <code>import</code>", "Portfolio tab", "4 days ago", "never"):
        assert must in msg, must
    assert len(msg) < 900 and len(msg.splitlines()) <= 10                                 # short
    assert guide.weekend_reminder(pf, date(2026, 11, 29), second=True).startswith("<b>📅 Reminder:")


def _run_remind(monkeypatch, capsys, today, updated, last=None, args=("remind",)):
    from advisor import market
    monkeypatch.setattr(market, "now_ist", lambda: datetime(today.year, today.month, today.day, 10, 0, tzinfo=market.IST))
    monkeypatch.setattr(portfolio, "load", lambda: {"updated": updated, "sources": {}, "stocks": [1]} if updated else {})
    if last:
        from advisor.config import data_dir
        vault.write_json(data_dir() / "reminded.sav", last)
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    rc = cli.main(list(args))
    return rc, sent, capsys.readouterr().out


def test_reminder_sent_on_saturday_when_data_is_stale_and_again_sunday_only_if_not_imported(monkeypatch, capsys, home):
    rc, sent, _ = _run_remind(monkeypatch, capsys, date(2026, 11, 28), "2026-11-20T10:00:00+00:00")        # Saturday, 8 days old
    assert rc == 0 and len(sent) == 1 and "Reminder:" not in sent[0]
    rc, sent, _ = _run_remind(monkeypatch, capsys, date(2026, 11, 29), "2026-11-20T10:00:00+00:00")        # Sunday, still stale
    assert len(sent) == 1 and "Reminder:" in sent[0]
    rc, sent, out = _run_remind(monkeypatch, capsys, date(2026, 11, 29), "2026-11-28T08:00:00+00:00")      # imported on Saturday
    assert sent == [] and "no reminder needed" in out


def test_reminder_not_sent_on_weekdays_or_twice_a_day(monkeypatch, capsys, home):
    _, sent, out = _run_remind(monkeypatch, capsys, date(2026, 11, 30), "2026-11-01T10:00:00+00:00")        # Monday
    assert sent == [] and "weekend" in out
    _, sent, _ = _run_remind(monkeypatch, capsys, date(2026, 11, 28), "2026-11-01T10:00:00+00:00", last="2026-11-28")
    assert sent == []


def test_latest_groww_reports_are_picked_by_name_and_recency(tmp_path):
    def touch(name, age_days):
        p = tmp_path / name
        p.write_bytes(b"x")
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
    touch("Stocks_Holdings_Statement_111_26-11-2026.xlsx", 5)
    touch("Stocks_Holdings_Statement_111_20-11-2026.xlsx", 9)                          # older duplicate: ignored
    touch("Mutual_Funds_111_27-11-2026_27-11-2026.xlsx", 1)
    touch("Mutual_Funds_Order_History_01-04-2019_27-11-2026.xlsx", 1)
    touch("Stocks_PnL_Report_111_x.xlsx", 40)                                          # too old
    touch("budget 2026.xlsx", 0)                                                       # not a Groww report
    found = portfolio.find_latest_exports(tmp_path)
    assert set(found) == {"stock_holdings", "mf_holdings", "mf_orders"}
    assert found["stock_holdings"].name.endswith("26-11-2026.xlsx")
    assert found["mf_holdings"].name.startswith("Mutual_Funds_111") and "Order" not in found["mf_holdings"].name


def test_stale_data_note_only_when_old():
    pf = {"updated": "2026-11-10T10:00:00+00:00"}
    assert "19 days old" in guide.stale_note(pf, date(2026, 11, 29)) and guide.stale_note(pf, date(2026, 11, 14)) == ""
