"""GitHub-side listener for 'hi' / 'send today' when your PC is off. Standard library ONLY (runs before anything is installed).

Every ~15 minutes a workflow runs this. It looks at the newest messages sent to your bot and, if one from YOUR chat means
"send me an update", it replies "on it" and tells the workflow to run the full update.

It deliberately does NOT acknowledge (delete) messages on Telegram, so commands meant for the PC listener
(`bought X`, `sold X`, `import`...) stay queued until the PC is on. A small state file (restored by the workflow's cache)
remembers the last message already handled, so one "hi" triggers exactly one update.
"""
from __future__ import annotations
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .intents import is_pc_command, is_send_intent

API = "https://api.telegram.org"
MAX_AGE_S = 2 * 3600       # ignore anything older than this: it is not a request for NOW


def _call(token: str, method: str, params: dict | None = None, post: bool = False):
    url = f"{API}/bot{token}/{method}"
    data = None
    if post:
        data = urllib.parse.urlencode(params or {}).encode()
    elif params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=20) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None            # includes HTTP 409: the PC listener is polling right now and will answer by itself


def _load(path: Path) -> int:
    try:
        return int(json.loads(path.read_text()).get("last_id", 0))
    except Exception:
        return 0


def check(token: str, chat_id: str, state_path: Path, now: float | None = None, call=None) -> dict:
    call = call or _call
    now = time.time() if now is None else now
    last = _load(state_path)
    r = call(token, "getUpdates", {"timeout": 0, "offset": -10})
    if not r or not r.get("ok"):
        return {"run": False, "seen": 0, "error": True}
    newest, run, seen, pc_note = last, False, 0, False
    for u in r.get("result", []):
        uid = int(u.get("update_id", 0))
        if uid <= last:
            continue
        seen += 1
        newest = max(newest, uid)
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(chat_id) or not m.get("text"):
            continue                                   # anyone else's message is ignored silently
        if now - float(m.get("date") or 0) > MAX_AGE_S:
            continue
        if is_send_intent(m["text"]):
            run = True
        elif is_pc_command(m["text"]):
            pc_note = True
    try:
        state_path.write_text(json.dumps({"last_id": newest}))
    except OSError:
        pass
    if pc_note and not run:
        call(token, "sendMessage", {"chat_id": chat_id, "text": "📥 I got that, but it can only be done on your PC (it needs your Downloads folder and your records). "
                                    "It waits here and runs by itself once your PC is on and the bot is running (messages are kept for 24 hours). "
                                    "For an update right now, send: hi"}, post=True)
    if run:
        call(token, "sendMessage", {"chat_id": chat_id, "text": "⏳ Got it. Preparing your update with live prices: about 2-4 minutes."}, post=True)
    return {"run": run, "seen": seen, "error": False, "pc_note": pc_note}


def main() -> int:
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    out = os.environ.get("GITHUB_OUTPUT")
    run = False
    if token and chat:
        res = check(token, chat, Path(os.environ.get("POLL_STATE", "poll_state.json")))
        run = res["run"]
        print(f"new messages seen: {res['seen']}; update requested: {run}" + ("; Telegram busy/unreachable, skipping" if res["error"] else ""))
    else:
        print("Telegram secrets are not set.")
    if out:
        with open(out, "a") as f:
            f.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
