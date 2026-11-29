"""Telegram notifications. Token/chat id come from env vars (GitHub Actions) or the encrypted local vault."""
from __future__ import annotations
import html
import os
import re
import time

import requests

from . import vault
from .config import data_dir

API = "https://api.telegram.org"


def _cfg_path():
    return data_dir() / "telegram.sav"


def get_credentials() -> tuple[str | None, str | None]:
    # strip: secrets pasted into GitHub often carry a trailing newline, which turns the API URL into a 404
    tok = clean_token(os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if tok and chat:
        return tok, chat
    c = vault.read_json(_cfg_path(), None) or {}
    return c.get("token"), c.get("chat_id")


def save_credentials(token: str, chat_id: str) -> None:
    vault.write_json(_cfg_path(), {"token": token, "chat_id": str(chat_id)})


def configured() -> bool:
    t, c = get_credentials()
    return bool(t and c)


TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
CHAT_ID_RE = re.compile(r"^-?\d{5,}$")
last_error: str = ""   # human-readable reason the last send()/check failed


def clean_token(raw: str) -> str:
    """Tolerate pasted whitespace, quotes and a leading 'bot' prefix."""
    t = (raw or "").strip().strip("\"'<>").strip()
    if t.lower().startswith("bot") and ":" in t:
        t = t[3:]
    return t


def token_looks_valid(token: str) -> bool:
    return bool(TOKEN_RE.match(token or ""))


def send(text: str, token: str | None = None, chat_id: str | None = None) -> bool:
    global last_error
    t, c = (token, chat_id) if token and chat_id else get_credentials()
    if not (t and c):
        last_error = "Telegram is not configured (run setup.bat or: python -m advisor telegram-setup)."
        return False
    for chunk in [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]:
        try:
            r = requests.post(f"{API}/bot{t}/sendMessage", timeout=20,
                              json={"chat_id": c, "text": chunk, "parse_mode": "HTML", "disable_web_page_preview": True})
        except requests.RequestException as e:
            last_error = f"Could not reach Telegram ({type(e).__name__}). Check your internet connection."
            return False
        if not r.ok:
            try:
                desc = r.json().get("description", "")
            except ValueError:
                desc = ""
            last_error = f"Telegram refused the message (HTTP {r.status_code}): {desc}"
            return False
    last_error = ""
    return True


def get_me(token: str) -> tuple[dict | None, str]:
    """Check a bot token. Returns (bot_info, error_message)."""
    try:
        r = requests.get(f"{API}/bot{token}/getMe", timeout=15)
    except requests.RequestException as e:
        return None, f"Could not reach Telegram ({type(e).__name__}). Check your internet connection."
    try:
        j = r.json()
    except ValueError:
        return None, f"Unexpected reply from Telegram (HTTP {r.status_code})."
    if r.ok and j.get("ok"):
        return j.get("result") or {}, ""
    if r.status_code in (401, 404):
        return None, "Telegram does not recognise that token. Copy it again from @BotFather (looks like 123456789:ABC...)."
    return None, f"Telegram error: {j.get('description', r.status_code)}"


def discover_chat_id(token: str, wait_s: int = 120, on_wait=None) -> str | None:
    """After the user messages the bot once, read the chat id from getUpdates.

    Raises ValueError immediately if the token is rejected (instead of polling uselessly).
    """
    end = time.time() + wait_s
    while True:
        try:
            r = requests.get(f"{API}/bot{token}/getUpdates", timeout=15)
        except requests.RequestException:
            r = None  # transient network problem: keep trying until the deadline
        if r is not None:
            if r.status_code in (401, 404):
                raise ValueError("Telegram rejected the bot token.")
            try:
                updates = r.json().get("result", [])
            except ValueError:
                updates = []
            for u in reversed(updates):
                m = u.get("message") or u.get("edited_message") or u.get("channel_post")
                if m and m.get("chat", {}).get("id"):
                    return str(m["chat"]["id"])
        if time.time() >= end:
            return None
        if on_wait:
            on_wait()
        time.sleep(3)


def esc(s) -> str:
    return html.escape(str(s))


def inr(x) -> str:
    try:
        return f"₹{float(x):,.0f}"
    except (TypeError, ValueError):
        return "?"


def _market_line(scan: dict) -> list[str]:
    rg = scan.get("regime", {})
    lines = [f"Market: <b>{esc(rg.get('label', '?'))}</b> (Nifty {esc(rg.get('nifty', '?'))}, {esc(rg.get('vs_200dma_pct', '?'))}% vs 200-day)"]
    if scan.get("breadth_above_200dma_pct") is not None:
        lines.append(f"Stocks above 200-day average: {scan['breadth_above_200dma_pct']:.0f}%")
    if rg.get("bear"):
        lines.append("⚠️ The broad market is in a downtrend: go slowly, smaller sizes, or wait.")
    return lines


def _idea_block(b: dict, n: int, sized: dict | None = None) -> list[str]:
    """One buy idea: what, how much, when to enter, when to sell, how long to hold."""
    p = b.get("plan", {})
    z = p.get("entry_zone") or [p.get("price"), p.get("price")]
    price = p.get("price")
    wait = str(p.get("entry_note", "")).startswith("Price looks extended")
    out = [f"<b>{n}. {esc(b.get('name') or b['symbol'])}</b> ({esc(b['symbol'])}) - {esc(b.get('action', ''))}"]
    if sized:
        qty, amt = sized["qty"], sized["amount"]
        what = f"Buy about <b>{qty} share{'' if qty == 1 else 's'} ≈ {inr(amt)}</b>"
    else:
        what = "Buy"
    if wait:
        out.append(f"• {what} only on a dip to {inr(z[0])}-{inr(z[1])} (now {inr(price)}: a bit extended)")
    else:
        out.append(f"• {what} near {inr(price)} (zone {inr(z[0])}-{inr(z[1])})")
    risk_ps, risk_pct = p.get("risk_per_share"), p.get("risk_pct")
    loss = f" - max loss ≈ {inr(sized['max_loss'])}" if sized else (f" ({risk_pct}% below entry)" if risk_pct else "")
    out.append(f"• SELL if it closes below <b>{inr(p.get('stop_loss'))}</b>{loss}")
    t2 = f", the rest at {inr(p['target_2'])}" if p.get("target_2") else ""
    out.append(f"• Take profit: half at <b>{inr(p.get('target_1'))}</b>{t2}, then move the stop up to your entry price")
    out.append("• Hold: swing trade, about 2-6 weeks. If it hasn't moved after 6 weeks, review or exit")
    pos = (b.get("reasons") or {}).get("positives") or []
    if pos:
        out.append("• Why: " + esc("; ".join(pos[:2])))
    conf = (b.get("confidence") or {}).get("score")
    if conf is not None:
        out.append(f"• Conviction {conf}/100 (not a probability of profit)")
    if risk_ps and not sized:
        out.append(f"• Size rule: risk at most 1% of your money; shares = (1% of capital) ÷ {inr(risk_ps)}")
    return out


def format_ideas(scan: dict, sized_picks: list[dict] | None = None, budget: float = 0, held: set | None = None, k: int = 3,
                 extra_cash: float = 0) -> str:
    """Telegram 'what to buy, how much, when to sell' message.

    sized_picks: output of analysis.redeploy_ideas()['picks'] (quantities respecting the user's budget/risk limits).
    Without a budget we still show the ideas and the sizing rule.
    """
    by_sym = {b["symbol"]: b for b in scan.get("buys", [])}
    lines = ["<b>Today's trade ideas</b>"] + _market_line(scan)
    if budget > 0:
        src = "your extra cash" + (" + money freed by the EXIT/SELL suggestions" if extra_cash < budget else "")
        lines.append(f"Budget: {inr(budget)} ({src}). Suggested: at most 40% in single stocks, the rest in an index fund.")
        if extra_cash <= 0:
            lines.append("Have more to invest? Tell the app: python -m advisor budget 50000")
    lines.append("")
    n = 0
    if budget > 0 and sized_picks:
        for sp in sized_picks[:k]:
            b = by_sym.get(sp["symbol"])
            if b:
                n += 1
                lines += _idea_block(b, n, sp) + [""]
    elif budget <= 0:
        for b in scan.get("buys", []):
            if n >= k:
                break
            if held and b["symbol"] in held:
                continue
            n += 1
            lines += _idea_block(b, n) + [""]
        if n:
            lines.append("To get exact share counts, tell the app your investable cash: python -m advisor budget 50000")
            lines.append("")
    if not n:
        lines.append("No stock passes the filters for your budget and risk limits today. Doing nothing is a valid position.")
        lines.append("")
    lines.append("Research aid, not advice. No tool can guarantee profit. Always place the stop-loss.")
    return "\n".join(lines)


def format_scan(scan: dict, k: int = 3) -> str:
    lines = ["<b>Daily market scan</b>"] + _market_line(scan) + [""]
    if not scan.get("buys"):
        lines.append("No strong buy setups today. Doing nothing is a valid position.")
    for i, b in enumerate(scan.get("buys", [])[:k], 1):
        lines += _idea_block(b, i) + [""]
    lines.append("Research aid, not advice. Use the stop-loss.")
    return "\n".join(lines)


def format_alerts(alerts: list[dict]) -> str:
    out = ["<b>Portfolio alert</b>"]
    for a in alerts:
        out.append(f"{'🔴' if a['level'] == 'high' else '🟠'} <b>{esc(a['name'])}</b>: {esc(a['text'])}")
    out += ["", "Open the dashboard for details."]
    return "\n".join(out)
