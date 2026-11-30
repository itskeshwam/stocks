"""The double-click launcher, the one-click `start` command and the 'already sent today' guard."""
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from advisor import __main__ as cli, chatbot, market, notify, vault
from advisor.config import data_dir
from tests.test_morning import buy


# ------------------------------------------------------------------ the .vbs file
def test_launcher_text_runs_hidden_and_starts_the_right_command():
    txt = cli.launcher_vbs(Path(r"C:\proj\.venv\Scripts\pythonw.exe"), Path(r"C:\proj"))
    assert 'sh.Run """C:\\proj\\.venv\\Scripts\\pythonw.exe"" -m advisor start", 0, False' in txt        # window style 0 = hidden, don't wait
    assert 'sh.CurrentDirectory = "C:\\proj"' in txt and "sh.Popup" in txt and ", 6," in txt             # a 6-second notice, then it closes
    assert txt.count('"""') == 1 and "\r\n" in txt                                                       # correctly doubled quotes, VBS line ends


def test_launcher_is_written_to_the_requested_folder(tmp_path, capsys):
    assert cli.main(["launcher", "--folder", str(tmp_path)]) == 0
    f = tmp_path / cli.LAUNCHER_NAME
    assert f.exists() and "-m advisor start" in f.read_text(encoding="ascii")
    assert "Double-click" in capsys.readouterr().out


# ------------------------------------------------------------------ one-click start
@pytest.fixture
def starter(monkeypatch, home):
    calls = {"alerts": 0, "spawn": 0}
    monkeypatch.setattr(cli, "cmd_alerts", lambda a: calls.__setitem__("alerts", calls["alerts"] + 1) or 0)
    monkeypatch.setattr(cli, "_spawn_listener", lambda: calls.__setitem__("spawn", calls["spawn"] + 1) or True)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    return calls


def test_start_launches_listener_when_missing_and_sends_the_morning_message(starter, monkeypatch):
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: False)
    assert cli.main(["start"]) == 0
    assert starter == {"alerts": 1, "spawn": 1}
    assert not (data_dir() / "start.lock").exists()                                       # lock released afterwards


def test_start_does_not_start_a_second_listener(starter, monkeypatch):
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    assert cli.main(["start"]) == 0
    assert starter == {"alerts": 1, "spawn": 0}


def test_a_second_click_while_the_first_is_still_working_does_nothing(starter, monkeypatch, capsys):
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    (data_dir() / "start.lock").write_text("busy")                                        # the first click's lock
    assert cli.main(["start"]) == 0
    assert starter["alerts"] == 0 and "Already starting" in capsys.readouterr().out


def test_a_stale_lock_from_a_crashed_run_does_not_block_forever(starter, monkeypatch):
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    lock = data_dir() / "start.lock"
    lock.write_text("old")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert cli.main(["start"]) == 0 and starter["alerts"] == 1


def test_a_failure_inside_start_still_releases_the_lock(starter, monkeypatch):
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    monkeypatch.setattr(cli, "cmd_alerts", lambda a: (_ for _ in ()).throw(RuntimeError("network")))
    with pytest.raises(RuntimeError):
        cli.main(["start"])
    assert not (data_dir() / "start.lock").exists()


def test_a_second_listener_refuses_to_start(home, monkeypatch, capsys):
    monkeypatch.setattr(notify, "get_credentials", lambda: ("T", "42"))
    monkeypatch.setattr(chatbot, "listener_alive", lambda max_age_s=150: True)
    monkeypatch.setattr(chatbot, "listen", lambda *a, **k: pytest.fail("two listeners would fight over the same messages"))
    assert cli.main(["listen"]) == 0 and "already running" in capsys.readouterr().out


# ------------------------------------------------------------------ never send the morning message twice in a day
def test_morning_message_is_sent_once_per_day(home, monkeypatch, capsys):
    from advisor import portfolio
    scan = {"regime": {"label": "Mixed"}, "buys": [buy("AAA", 400, 70), buy("BBB", 300, 60), buy("CCC", 200, 50)]}
    monkeypatch.setattr(market, "market_status", lambda *a, **k: (True, "trading day"))
    monkeypatch.setattr(market, "now_ist", lambda: datetime(2026, 12, 1, 12, 5, tzinfo=market.IST))   # opened the laptop at noon
    monkeypatch.setattr(cli, "_fresh_scan", lambda cfg: scan)
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: 0)
    monkeypatch.setattr(portfolio, "load", lambda: {})
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or True)
    monkeypatch.setattr(notify, "configured", lambda: True)
    assert cli.main(["alerts"]) == 0 and len(sent) == 1                                    # catch-up run at 12:05 sends it
    assert cli.main(["alerts"]) == 0 and len(sent) == 1                                    # the desktop click afterwards: nothing more
    assert "already sent" in capsys.readouterr().out
    assert cli.main(["alerts", "--force"]) == 0 and len(sent) == 2                          # explicit --force still works


def test_failed_send_does_not_mark_the_day_as_done(home, monkeypatch):
    from advisor import portfolio
    scan = {"regime": {"label": "Mixed"}, "buys": [buy("AAA", 400, 70)]}
    monkeypatch.setattr(market, "market_status", lambda *a, **k: (True, "trading day"))
    monkeypatch.setattr(market, "now_ist", lambda: datetime(2026, 12, 1, 12, 5, tzinfo=market.IST))
    monkeypatch.setattr(cli, "_fresh_scan", lambda cfg: scan)
    monkeypatch.setattr(chatbot, "poll_once", lambda timeout=0: 0)
    monkeypatch.setattr(portfolio, "load", lambda: {})
    monkeypatch.setattr(notify, "configured", lambda: True)
    outcomes = iter([False, True])
    sent = []
    monkeypatch.setattr(notify, "send", lambda text, *a, **k: sent.append(text) or next(outcomes))
    assert cli.main(["alerts"]) == 1                                                       # Telegram unreachable: reports failure
    assert cli.main(["alerts"]) == 0 and len(sent) == 2                                    # the retry is NOT blocked by the guard
    assert vault.read_json(data_dir() / "morning_sent.sav", None) == "2026-12-01"


# ------------------------------------------------------------------ the hidden (pythonw) run must be able to print the rupee sign
def test_hidden_run_can_print_the_rupee_sign_without_crashing(monkeypatch, home):
    """Regression: under pythonw stdout is None; the replacement sink used cp1252 and crashed on the rupee sign before sending."""
    import sys
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._prepare_streams("alerts")
    print("Pool ₹1,500 · target ₹1,930")                  # would have raised UnicodeEncodeError
    cli._say("₹ ✅ 🆕")                                      # and the guarded printer never raises either
    sys.stdout.flush()


def test_say_never_raises_even_when_the_console_cannot_encode(monkeypatch):
    import io
    import sys
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict"))
    cli._say("₹1,500")                                       # cp1252 cannot encode this: swallowed, not fatal
