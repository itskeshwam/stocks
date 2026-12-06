import json
import time
from pathlib import Path
import pytest
from advisor import chatbot, cloudpoll, intents, live, notify


@pytest.mark.parametrize("text", ["hi", "Hi", "HELLO", "send", "send today", "Send today's", "send todays", "/today", "today", "update", "now", "plan", "refresh", "Hey!"])
def test_send_intents_accepted(text):
    assert intents.is_send_intent(text)


@pytest.mark.parametrize("text", ["bought PVRINOX 2 at 1679", "sold PVRINOX", "pool 3000", "import", "help", "/start", "", "x" * 50, "hi there how are you doing today my friend",
                                  "guide", "positions", "daily 500"])
def test_other_messages_never_trigger_an_update(text):
    assert not intents.is_send_intent(text)


def test_start_command_still_shows_help_not_an_update(monkeypatch):
    called = []
    monkeypatch.setattr(chatbot, "_do_update", lambda: called.append(1) or "")
    assert "What you can tell me" in chatbot.handle("/start")
    assert not called
    chatbot.handle("hi")
    assert called


# ---------------------------------------------------------------- live check
ZONE = (980.0, 1000.0)


def test_live_classify():
    assert live.classify(1000, ZONE, 1000.02)["status"] == "same"
    r = live.classify(1000, ZONE, 1080)
    assert r["status"] == "ran_up" and "do not chase" in r["text"] and "8.0% above your limit" in r["text"]
    assert live.classify(1000, ZONE, 1003)["status"] == "in_zone"      # within 0.5% above the top of the zone still fine
    assert live.classify(1000, ZONE, 985)["status"] == "in_zone"
    d = live.classify(1000, ZONE, 940)
    assert d["status"] == "dipped" and "news" in d["text"]


def test_annotate_is_safe():
    ideas = [{"symbol": "A", "plan": {"price": 100, "entry_zone": [98, 100]}}, {"symbol": "B", "plan": {}}, {"symbol": "C", "plan": {"price": 50, "entry_zone": [49, 50]}}]
    n = live.annotate(ideas, price_fn=lambda s: {"A": 110.0, "C": None}.get(s))
    assert n == 1 and ideas[0]["live"]["status"] == "ran_up" and "live" not in ideas[1] and "live" not in ideas[2]
    assert live.annotate(ideas, price_fn=lambda s: 1 / 0) == 0          # a failing data source never breaks the message


def test_pick_line_shows_live_note():
    b = {"symbol": "RAN", "plan": {"price": 1000, "entry_zone": [980, 1000], "stop_loss": 900, "target_1": 1200, "entry_note": "ok"},
         "live": live.classify(1000, ZONE, 1080)}
    line = notify._pick_line(b, 1)
    assert "RAN" in line and "do not chase" in line
    b.pop("live")
    assert "NOW" not in notify._pick_line(b, 1)


# ---------------------------------------------------------------- cloud poller
CHAT, NOW = "42", 1_800_000_000.0


def _upd(uid, text, chat=CHAT, age=60):
    return {"update_id": uid, "message": {"chat": {"id": int(chat)}, "text": text, "date": NOW - age}}


def _fake(updates, log):
    def call(token, method, params=None, post=False):
        log.append((method, params))
        return {"ok": True, "result": updates} if method == "getUpdates" else {"ok": True}
    return call


def test_poll_triggers_once_per_hi(tmp_path):
    st, log = tmp_path / "s.json", []
    r = cloudpoll.check("T", CHAT, st, NOW, _fake([_upd(10, "hi")], log))
    assert r["run"] and any(m == "sendMessage" and "Got it" in p["text"] for m, p in log)
    log.clear()
    r2 = cloudpoll.check("T", CHAT, st, NOW + 900, _fake([_upd(10, "hi")], log))       # next poll sees the same message
    assert not r2["run"] and not any(m == "sendMessage" for m, _ in log)
    r3 = cloudpoll.check("T", CHAT, st, NOW + 1800, _fake([_upd(10, "hi"), _upd(11, "send today")], log))
    assert r3["run"]


def test_poll_ignores_strangers_old_and_other_commands(tmp_path):
    ups = [_upd(1, "hi", chat="999"), _upd(2, "hi", age=3 * 3600), _upd(3, "bought PVRINOX 2 at 1679"), _upd(4, "pool 3000")]
    r = cloudpoll.check("T", CHAT, tmp_path / "s.json", NOW, _fake(ups, []))
    assert not r["run"]


def test_poll_never_acknowledges_updates_so_pc_commands_stay_queued(tmp_path):
    log = []
    cloudpoll.check("T", CHAT, tmp_path / "s.json", NOW, _fake([_upd(5, "bought X 1 at 10")], log))
    getu = [p for m, p in log if m == "getUpdates"]
    assert getu and all(p["offset"] < 0 for p in getu), "a positive offset would delete the PC's pending commands"


def test_poll_survives_telegram_errors_and_missing_state(tmp_path):
    r = cloudpoll.check("T", CHAT, tmp_path / "s.json", NOW, lambda *a, **k: None)
    assert r == {"run": False, "seen": 0, "error": True}
    (tmp_path / "bad.json").write_text("{not json")
    assert cloudpoll.check("T", CHAT, tmp_path / "bad.json", NOW, _fake([_upd(1, "hi")], []))["run"]


def test_poll_main_writes_github_output(tmp_path, monkeypatch):
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out)); monkeypatch.setenv("POLL_STATE", str(tmp_path / "s.json"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", " tok\n"); monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setattr(cloudpoll, "_call", _fake([_upd(1, "hi")], []))
    monkeypatch.setattr(cloudpoll.time, "time", lambda: NOW)
    assert cloudpoll.main() == 0 and "run=true" in out.read_text()
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert cloudpoll.main() == 0 and "run=false" in out.read_text()


def test_poller_imports_only_stdlib():
    import ast
    stdlib = {"__future__", "json", "os", "sys", "time", "urllib", "pathlib"}
    for f in ("advisor/cloudpoll.py", "advisor/intents.py"):
        tree = ast.parse(Path(f).read_text())
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                assert all(a.name.split(".")[0] in stdlib | {"re"} for a in n.names), f
            if isinstance(n, ast.ImportFrom) and n.level == 0:
                assert n.module.split(".")[0] in stdlib | {"re"}, f
    assert "import" not in Path("advisor/__init__.py").read_text().replace('"""', "").replace("Local Stock Advisor", "")


# ---------------------------------------------------------------- PC listener
def test_pc_listener_runs_update_and_sends_no_extra_reply(monkeypatch):
    import argparse
    sent, calls = [], []
    monkeypatch.setattr(notify, "send", lambda m, *a, **k: sent.append(m) or True)
    from advisor import __main__ as cli
    monkeypatch.setattr(cli, "cmd_alerts", lambda ns: calls.append(ns) or 0)
    nxt = chatbot.process_updates([{"update_id": 7, "message": {"chat": {"id": 42}, "text": "hi", "date": time.time()}}], "42")
    assert nxt == 8 and len(calls) == 1
    ns = calls[0]
    assert ns.force and ns.all_alerts and ns.on_demand and not ns.dry_run
    assert len(sent) == 1 and "On it" in sent[0]          # only the acknowledgement; the update itself is sent by cmd_alerts


def test_pc_listener_skips_stale_hi_already_answered_by_cloud(monkeypatch):
    sent, calls = [], []
    monkeypatch.setattr(notify, "send", lambda m, *a, **k: sent.append(m) or True)
    monkeypatch.setattr(chatbot, "_do_update", lambda: calls.append(1) or "")
    chatbot.process_updates([{"update_id": 1, "message": {"chat": {"id": 42}, "text": "hi", "date": time.time() - 3 * 3600}},
                             {"update_id": 2, "message": {"chat": {"id": 42}, "text": "pool", "date": time.time() - 3 * 3600}}], "42")
    assert not calls, "an old 'hi' must not trigger a second update"
    assert any("Pool" in m for m in sent), "but other old commands are still answered"


def test_pc_listener_ignores_strangers(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda m, *a, **k: sent.append(m) or True)
    chatbot.process_updates([{"update_id": 1, "message": {"chat": {"id": 999}, "text": "hi", "date": time.time()}}], "42")
    assert not sent


# ---------------------------------------------------------------- natural phrases, restart, import hint
@pytest.mark.parametrize("text", ["hi bot", "Hello!", "hey there", "send me todays report", "send me today's recommendations", "what are todays picks",
                                  "any ideas", "please send update", "good morning", "morning update", "Hi 👋", "give me the brief"])
def test_natural_phrases_trigger_an_update(text):
    assert intents.is_send_intent(text), text


@pytest.mark.parametrize("text", ["bought pvrinox", "bought pvrinox 1 at 1679", "buy PVRINOX 2", "sold pvrinox today", "pool 3000", "daily 500",
                                  "import", "help me", "guide", "positions", "hi i bought 2 shares of tcs today", "ok", "thanks", "7"])
def test_commands_and_chatter_do_not_trigger_an_update(text):
    assert not intents.is_send_intent(text), text


def test_unknown_message_reply_mentions_hi():
    r = chatbot.handle("what is love")
    assert "did not understand" in r and "<code>hi</code>" in r and "<code>import</code>" in r


def test_import_hint_only_on_windows_and_only_after_import(monkeypatch):
    from advisor import briefing
    calls = []
    monkeypatch.setattr(briefing, "export_for_github", lambda: calls.append(1) or "ok")
    monkeypatch.setattr(chatbot, "_repo_url", lambda: "https://github.com/me/stocks")
    assert chatbot._cloud_copy_hint([], windows=True) == [] and not calls
    assert chatbot._cloud_copy_hint(["Stocks holdings"], windows=False) == [] and not calls
    out = "\n".join(chatbot._cloud_copy_hint(["Stocks holdings"], windows=True))
    assert calls and "https://github.com/me/stocks/settings/secrets/actions" in out and "PORTFOLIO_DATA" in out
    monkeypatch.setattr(briefing, "export_for_github", lambda: (_ for _ in ()).throw(RuntimeError("no clipboard")))
    assert chatbot._cloud_copy_hint(["x"], windows=True) == []        # a clipboard problem never breaks the import reply


def test_listener_restarts_itself_when_new_code_is_copied_in(monkeypatch, home):
    from advisor import __main__ as cli
    stamps = iter([100.0, 100.0, 200.0, 200.0, 200.0])
    monkeypatch.setattr(chatbot, "code_stamp", lambda: next(stamps))
    spawned, polled = [], []
    monkeypatch.setattr(cli, "_spawn_listener", lambda: spawned.append(1) or True)
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: polled.append(1) or 0)
    chatbot.listen(max_loops=10)
    assert spawned == [1], "exactly one replacement is started"
    assert len(polled) == 1, "the old process stops polling right after handing over"
    assert not chatbot._beat_path().exists(), "heartbeat removed so the new listener does not think the old one is alive"


def test_listener_keeps_running_if_it_cannot_restart(monkeypatch, home):
    from advisor import __main__ as cli
    stamps = iter([100.0, 200.0, 200.0, 200.0, 200.0, 200.0, 200.0])
    monkeypatch.setattr(chatbot, "code_stamp", lambda: next(stamps))
    monkeypatch.setattr(cli, "_spawn_listener", lambda: False)
    polled = []
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: polled.append(1) or 0)
    chatbot.listen(max_loops=3)
    assert len(polled) == 3 and chatbot.listener_alive()


def test_pc_only_commands_get_one_clear_note_from_the_cloud(tmp_path):
    st, log = tmp_path / "s.json", []
    r = cloudpoll.check("T", CHAT, st, NOW, _fake([_upd(1, "import")], log))
    assert not r["run"] and r["pc_note"]
    notes = [p["text"] for m, p in log if m == "sendMessage"]
    assert len(notes) == 1 and "only be done on your PC" in notes[0] and "hi" in notes[0]
    log.clear()
    cloudpoll.check("T", CHAT, st, NOW + 900, _fake([_upd(1, "import")], log))
    assert not any(m == "sendMessage" for m, _ in log), "the same message is never answered twice"
    assert intents.is_pc_command("bought PVRINOX 2 at 1679") and intents.is_pc_command("Import") and not intents.is_pc_command("hi") and not intents.is_pc_command("pool 3000")
    # strangers and old messages get no note
    log.clear()
    cloudpoll.check("T", CHAT, tmp_path / "t.json", NOW, _fake([_upd(5, "import", chat="999"), _upd(6, "import", age=3 * 3600)], log))
    assert not any(m == "sendMessage" for m, _ in log)
    # and the cloud still never acknowledges (deletes) the message: the PC bot must be able to run it later
    assert all(p["offset"] < 0 for m, p in log if m == "getUpdates")


# ---------------------------------------------------------------- doctor
def test_doctor_reports_each_problem_in_plain_words(monkeypatch, capsys):
    from advisor import __main__ as cli, portfolio
    monkeypatch.setattr(notify, "get_credentials", lambda: (None, None))
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: False)
    rc = cli.cmd_doctor(None)
    out = capsys.readouterr().out
    assert rc == 1
    assert "Telegram is not connected" in out and "setup.bat" in out
    assert "bot is NOT running" in out and "bot.bat" in out
    assert "No portfolio imported yet" in out


def test_doctor_all_good(monkeypatch, capsys):
    from advisor import __main__ as cli, portfolio
    from tests import fixtures as fx
    portfolio.import_files([(k, fn()) for k, fn in fx.ALL.items()])
    monkeypatch.setattr(notify, "get_credentials", lambda: ("T", "42"))
    monkeypatch.setattr(notify, "get_me", lambda t: ({"username": "my_bot"}, ""))
    monkeypatch.setattr(notify, "send", lambda m, *a, **k: True)
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    monkeypatch.setattr(chatbot, "_get_updates", lambda t, o, to: [])
    assert cli.cmd_doctor(None) == 0
    out = capsys.readouterr().out
    assert "@my_bot" in out and "listening" in out and "Everything looks good" in out and "PROBLEM" not in out


def test_doctor_bad_token_and_send_failure(monkeypatch, capsys):
    from advisor import __main__ as cli
    monkeypatch.setattr(notify, "get_credentials", lambda: ("T", "42"))
    monkeypatch.setattr(notify, "get_me", lambda t: (None, "Telegram does not recognise that token."))
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    monkeypatch.setattr(chatbot, "_get_updates", lambda t, o, to: None)
    assert cli.cmd_doctor(None) == 1
    assert "rejected the bot" in capsys.readouterr().out
