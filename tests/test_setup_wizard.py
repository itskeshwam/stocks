"""Guided setup / Telegram connection flow (no network, no real console)."""
import pytest

from advisor import __main__ as cli, notify

GOOD_TOKEN = "123456789:AAH-abcdefghijklmnopqrstuvwxyz012345"


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._b = status, body if body is not None else {"ok": True, "result": {}}
        self.ok = status < 400

    def json(self):
        return self._b


def feed(monkeypatch, answers):
    """Script the answers the user would type, in order."""
    it = iter(answers)
    monkeypatch.setattr(cli, "_flush_input", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))


def test_clean_token_and_validation():
    assert notify.clean_token(f'  "{GOOD_TOKEN}"\r\n') == GOOD_TOKEN
    assert notify.clean_token("bot" + GOOD_TOKEN) == GOOD_TOKEN
    assert notify.token_looks_valid(GOOD_TOKEN)
    assert not notify.token_looks_valid("")
    assert not notify.token_looks_valid("hello")


def test_env_credentials_tolerate_trailing_newline(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GOOD_TOKEN + "\r\n")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1669691916\n")
    assert notify.get_credentials() == (GOOD_TOKEN, "1669691916")


def test_get_me_reports_bad_token(monkeypatch):
    monkeypatch.setattr(notify.requests, "get", lambda *a, **k: Resp(401, {"ok": False, "description": "Unauthorized"}))
    bot, err = notify.get_me(GOOD_TOKEN)
    assert bot is None and "token" in err.lower()


def test_discover_stops_immediately_on_rejected_token(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.requests, "get", lambda *a, **k: calls.append(1) or Resp(401, {"ok": False}))
    with pytest.raises(ValueError):
        notify.discover_chat_id(GOOD_TOKEN, wait_s=60)
    assert len(calls) == 1  # did not poll for minutes


def test_discover_finds_chat(monkeypatch):
    upd = {"ok": True, "result": [{"message": {"chat": {"id": 4242424242}}}]}
    monkeypatch.setattr(notify.requests, "get", lambda *a, **k: Resp(200, upd))
    assert notify.discover_chat_id(GOOD_TOKEN, wait_s=5) == "4242424242"


def test_send_records_reason(monkeypatch):
    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: Resp(400, {"ok": False, "description": "chat not found"}))
    assert notify.send("x", token="T", chat_id="C") is False
    assert "chat not found" in notify.last_error


def test_wizard_ignores_empty_enter_then_accepts_pasted_token(monkeypatch, home):
    """The reported bug: a stray Enter used to be taken as an (empty) token."""
    sent = []
    monkeypatch.setattr(notify, "get_me", lambda t: ({"username": "my_bot"}, ""))
    monkeypatch.setattr(notify, "discover_chat_id", lambda t, wait_s=30, on_wait=None: "777000111")
    monkeypatch.setattr(notify, "send", lambda text, token=None, chat_id=None: sent.append((token, chat_id)) or True)
    feed(monkeypatch, ["", GOOD_TOKEN, ""])  # stray Enter, token, Enter after messaging the bot
    assert cli._telegram_wizard() is True
    assert notify.get_credentials() == (GOOD_TOKEN, "777000111")
    assert sent == [(GOOD_TOKEN, "777000111")]


def test_wizard_accepts_manual_chat_id(monkeypatch, home):
    monkeypatch.setattr(notify, "get_me", lambda t: ({"username": "my_bot"}, ""))
    monkeypatch.setattr(notify, "send", lambda *a, **k: True)
    monkeypatch.setattr(notify, "discover_chat_id", lambda *a, **k: pytest.fail("must not poll when an ID is pasted"))
    feed(monkeypatch, [GOOD_TOKEN, "123456789"])
    assert cli._telegram_wizard() is True
    assert notify.get_credentials()[1] == "123456789"


def test_wizard_rejects_garbage_then_skip(monkeypatch, home):
    monkeypatch.setattr(notify, "get_me", lambda t: pytest.fail("garbage must not hit the network"))
    feed(monkeypatch, ["not a token", "skip"])
    assert cli._telegram_wizard() is False
    assert not notify.configured()


BUY = {"symbol": "ABC", "name": "Abc <Ltd>", "action": "BUY - strong signal", "score": 50, "confidence": {"score": 55},
       "reasons": {"positives": ["Above its 50-day average", "RSI 60"]},
       "plan": {"price": 1000.0, "entry_zone": [990.0, 1020.0], "entry_note": "Price is not extended", "stop_loss": 900.0,
                "risk_per_share": 100.0, "risk_pct": 10.0, "target_1": 1200.0, "target_2": 1350.0}}


def test_ideas_message_has_amount_stop_targets_and_horizon():
    scan = {"regime": {"label": "Uptrend", "nifty": 25000, "vs_200dma_pct": 4}, "buys": [BUY]}
    sized = [{"symbol": "ABC", "qty": 12, "amount": 12000, "max_loss": 1200}]
    msg = notify.format_ideas(scan, sized, budget=50000)
    assert "12 shares" in msg and "₹12,000" in msg
    assert "₹900" in msg and "₹1,200" in msg and "₹1,350" in msg   # stop and both targets
    assert "2-6 weeks" in msg and "not advice" in msg.lower()
    assert "<Ltd>" not in msg and "&lt;Ltd&gt;" in msg              # HTML-safe


def test_ideas_without_budget_explain_sizing_and_skip_held():
    scan = {"regime": {"label": "Uptrend"}, "buys": [BUY]}
    msg = notify.format_ideas(scan, None, budget=0)
    assert "advisor budget" in msg and "1% of capital" in msg
    assert "ABC" not in notify.format_ideas(scan, None, budget=0, held={"ABC"})


def test_ideas_wait_for_dip_when_extended():
    b = {**BUY, "plan": {**BUY["plan"], "entry_note": "Price looks extended - better to wait"}}
    msg = notify.format_ideas({"regime": {}, "buys": [b]}, [{"symbol": "ABC", "qty": 5, "amount": 5000, "max_loss": 500}], budget=9000)
    assert "only on a dip" in msg


def test_yes_no_defaults_and_retries(monkeypatch):
    feed(monkeypatch, ["", "maybe", "y"])
    assert cli._yes_no("q", default=False) is False
    assert cli._yes_no("q", default=False) is True
