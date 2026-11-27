"""Telegram notifications. Token/chat id come from env vars (GitHub Actions) or the encrypted local vault."""
from __future__ import annotations
import html
import os
import time

import requests

from . import vault
from .config import data_dir

API = "https://api.telegram.org"


def _cfg_path():
    return data_dir() / "telegram.sav"


def get_credentials() -> tuple[str | None, str | None]:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat:
        return tok, chat
    c = vault.read_json(_cfg_path(), None) or {}
    return c.get("token"), c.get("chat_id")


def save_credentials(token: str, chat_id: str) -> None:
    vault.write_json(_cfg_path(), {"token": token, "chat_id": str(chat_id)})


def configured() -> bool:
    t, c = get_credentials()
    return bool(t and c)


def send(text: str, token: str | None = None, chat_id: str | None = None) -> bool:
    t, c = (token, chat_id) if token and chat_id else get_credentials()
    if not (t and c):
        return False
    for chunk in [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]:
        try:
            r = requests.post(f"{API}/bot{t}/sendMessage", timeout=20,
                              json={"chat_id": c, "text": chunk, "parse_mode": "HTML", "disable_web_page_preview": True})
            if not r.ok:
                return False
        except requests.RequestException:
            return False
    return True


def discover_chat_id(token: str, wait_s: int = 120) -> str | None:
    """After the user messages the bot once, read the chat id from getUpdates."""
    end = time.time() + wait_s
    while time.time() < end:
        try:
            r = requests.get(f"{API}/bot{token}/getUpdates", timeout=15).json()
            for u in reversed(r.get("result", [])):
                m = u.get("message") or u.get("channel_post")
                if m and m.get("chat", {}).get("id"):
                    return str(m["chat"]["id"])
        except requests.RequestException:
            pass
        time.sleep(3)
    return None


def esc(s) -> str:
    return html.escape(str(s))


def format_scan(scan: dict, k: int = 5) -> str:
    rg = scan.get("regime", {})
    lines = [f"<b>Daily market scan</b>", f"Market: <b>{esc(rg.get('label', '?'))}</b> (Nifty {esc(rg.get('nifty', '?'))}, {esc(rg.get('vs_200dma_pct', '?'))}% vs 200-day)"]
    if scan.get("breadth_above_200dma_pct") is not None:
        lines.append(f"Stocks above 200-day average: {scan['breadth_above_200dma_pct']:.0f}%")
    lines.append("")
    if not scan.get("buys"):
        lines.append("No strong buy setups today. Doing nothing is a valid position.")
    for b in scan.get("buys", [])[:k]:
        p = b["plan"]
        lines.append(f"<b>{esc(b['symbol'])}</b> - {esc(b['action'])} | score {b['score']:.0f} | confidence {b['confidence']['score']}%")
        lines.append(f"  Price {p['price']} | entry {p['entry_zone'][0]}-{p['entry_zone'][1]} | stop {p['stop_loss']} | target {p['target_1']}")
    lines += ["", "Research aid, not advice. Use the stop-loss."]
    return "\n".join(lines)


def format_alerts(alerts: list[dict]) -> str:
    out = ["<b>Portfolio alert</b>"]
    for a in alerts:
        out.append(f"{'🔴' if a['level'] == 'high' else '🟠'} <b>{esc(a['name'])}</b>: {esc(a['text'])}")
    out += ["", "Open the dashboard for details."]
    return "\n".join(out)
