"""Telegram replies: you type short messages to your own bot and it tracks buys, keeps the pool and imports Groww reports.

Only messages from YOUR chat (the configured chat id) are obeyed; anything else is ignored silently.
Run `python -m advisor listen` for instant replies, or let the morning job read the queued messages (`poll_once`).
"""
from __future__ import annotations
import re
import time
from datetime import date
from pathlib import Path

import requests

from . import data, guide, intents, market, notify, pool, portfolio, scanner, tracker, vault
from .config import data_dir
from .notify import esc

MAX_MESSAGE = 200       # real commands are short; refuse anything longer before parsing
_NUM = r"(\d{1,9}(?:\.\d{1,4})?)"
# Messages are normalised first (see _normalise): single spaces, no currency signs or commas, '@' written as 'at'.
# The patterns below therefore need no optional whitespace, so they cannot backtrack badly.
BOUGHT = re.compile(rf"^/?(?:bought|buy) ([A-Za-z0-9&.\-]{{1,24}}) (\d{{1,6}})(?: (?:at )?{_NUM})?$", re.I)
SOLD = re.compile(rf"^/?(?:sold|sell) ([A-Za-z0-9&.\-]{{1,24}})(?: (\d{{1,6}}))?(?: at {_NUM})?$", re.I)
MONEY = re.compile(rf"^/?(pool|daily|monthly)(?: {_NUM})?$", re.I)
PRICE_TOLERANCE = 0.35   # a reported buy price more than 35% away from the market price is probably a typo


def _normalise(text: str) -> str:
    t = re.sub(r"[₹,]", "", text or "")
    t = re.sub(r"\b(?:rs\.?|inr)(?=\s|\d|$)", " ", t, flags=re.I)
    t = t.replace("@", " at ")
    return re.sub(r"\s+", " ", t).strip()


def _last_close(symbol: str) -> float | None:
    try:
        y = data.to_yahoo(symbol)
        df = data.drop_partial_bar(data.get_prices([y], "2y").get(y))
        return float(df["Close"].iloc[-1]) if df is not None and len(df) else None
    except Exception:
        return None


def _settings_update(**kv) -> None:
    from .server import get_settings, settings_path
    vault.write_json(settings_path(), {**get_settings(), **kv})


def _pool_text(today: date) -> str:
    from .server import get_settings
    cfg = get_settings()
    st = pool.load()                      # the saved balance; the daily top-up is added by the morning message
    need = pool.min_buy_amount(float(cfg["max_cost_pct"]))
    month = (f"{guide.inr(st['deposited_month'])} of {guide.inr(cfg['monthly_cap'])}" if cfg["monthly_cap"] > 0
             else f"{guide.inr(st['deposited_month'])}, no monthly limit")
    return (f"💰 Pool: <b>{guide.inr(st['balance'])}</b>. You add {guide.inr(cfg['daily_budget'])} each market day (this month {month}). "
            f"Smallest sensible buy: {guide.inr(need)}, so fixed Groww charges stay near {cfg['max_cost_pct']:g}%.")


def handle(text: str, today: date | None = None) -> str:
    """Turn one chat message into a reply (Telegram HTML)."""
    today = today or market.now_ist().date()
    t = (text or "").strip()
    if len(t) > MAX_MESSAGE:
        return "That message is too long for me. Please send a short command, for example <code>help</code>."
    if t.startswith("/"):                       # "/pool@MyBot 3000": drop the @MyBot suffix of the command word only
        first, _, rest = t.partition(" ")
        t = f"{first.split('@')[0]} {rest}".strip()
    t = _normalise(t)
    low = t.lower().lstrip("/").strip()
    if intents.is_send_intent(t):
        return _do_update()
    if low in ("start", "help", "?", "commands"):
        return guide.help_text()
    if low in ("guide", "steps", "howto", "how to"):
        return guide.generic_guide()
    if low == "import":
        return _do_import()
    if low in ("positions", "position", "holdings", "mystocks", "my stocks"):
        return _do_positions()
    m = MONEY.match(t)
    if m:
        return _do_money(m.group(1).lower(), m.group(2), today)
    m = BOUGHT.match(t)
    if m:
        return _do_bought(m, today)
    m = SOLD.match(t)
    if m:
        return _do_sold(m)
    return ("I did not understand that. Send <code>hi</code> for today's update, <code>import</code> to load new Groww reports, "
            "<code>bought PVRINOX 2 at 1679</code> after a purchase, or <code>help</code> for everything.")


STALE_SEND_SECONDS = 30 * 60   # an old "hi" (e.g. already answered by the cloud job while the PC was off) is not re-answered


def _do_update() -> str:
    """'hi' / 'send today': the full morning message, right now, with live prices. It sends itself; nothing more to reply."""
    notify.send("⏳ On it: live prices and your holdings. About 1-3 minutes.")
    import argparse
    from . import __main__ as cli      # imported late: __main__ imports this module
    try:
        cli.cmd_alerts(argparse.Namespace(force=True, dry_run=False, no_ideas=False, all_alerts=True, on_demand=True))
    except Exception as e:
        return f"Sorry, the update failed ({esc(type(e).__name__)}). Please try again in a minute."
    return ""


def _do_money(what: str, num: str | None, today: date) -> str:
    if num is None:
        return _pool_text(today)
    val = float(num)
    if what == "pool":
        pool.set_balance(val)
        return "✅ Pool set. " + _pool_text(today)
    if what == "daily":
        if not 0 <= val <= 1e6:
            return "Please send a daily amount between 0 and 1,000,000."
        _settings_update(daily_budget=val)
        return f"✅ I will add {guide.inr(val)} to the pool each market day. " + _pool_text(today)
    if not 0 <= val <= 1e8:
        return "Please send a monthly limit between 0 and 100,000,000."
    _settings_update(monthly_cap=val)
    return (f"✅ The pool will take in at most {guide.inr(val)} a month. " if val > 0 else "✅ No monthly limit on the pool. ") + _pool_text(today)


def _do_bought(m: re.Match, today: date) -> str:
    sym = tracker.clean_symbol(m.group(1))
    qty = int(m.group(2))
    if not sym or qty < 1:
        return "Please send it like this: <code>bought PVRINOX 2 at 1679</code> (NSE symbol, shares, price paid)."
    mkt = _last_close(sym)
    if mkt is None:
        return (f"I could not find prices for <b>{esc(sym)}</b>. Check the NSE symbol (for example PVRINOX, not PVR INOX) "
                "and send it again.")
    price = float(m.group(3)) if m.group(3) else mkt
    if abs(price / mkt - 1) > PRICE_TOLERANCE:
        return (f"{guide.inr(price)} is far from {esc(sym)}'s recent price of about {guide.inr(mkt)}. "
                "Please check the price you paid and send it again.")
    pos = tracker.add(sym, qty, price, today, scanner.load_scan())
    st = pool.adjust(-qty * price)
    stop = guide.price(guide.tick(pos["stop"], up=False))
    tgt = f", target {guide.price(guide.tick(pos['target1'], up=False))}" if pos.get("target1") else ""
    lines = [f"✅ Tracking <b>{esc(sym)}</b> × {pos['qty']} at {guide.price(pos['buy_price'])}. Stop-loss {stop}{tgt}. Pool {guide.inr(st['balance'])}."]
    if not m.group(3):
        lines.append(f"(No price given, so I used the latest {guide.price(mkt)}. Send the exact price if it differs.)")
    if pos["qty"] * pos["buy_price"] < 1000:
        lines.append(f"⚠️ Small position: selling costs ≈ {guide.inr(guide.DP_CHARGE_PER_SELL)}, so a GTT stop-loss saves little. Fine to just watch my daily messages.")
    else:
        lines.append(f"Next, once it shows in Holdings: your stock → Sell → top-right icon → <b>GTT Order</b> → trigger {stop} (needs TPIN/DDPI). Send <code>guide</code> for full steps.")
    return "\n".join(lines)


def _do_sold(m: re.Match) -> str:
    sym = tracker.clean_symbol(m.group(1))
    if not sym:
        return "Please send it like this: <code>sold PVRINOX</code> or <code>sold PVRINOX 2 at 1750</code>."
    qty = int(m.group(2)) if m.group(2) else None
    if qty is not None and qty < 1:
        return "The number of shares must be at least 1. Send <code>sold PVRINOX</code> to remove the whole position."
    gone = tracker.remove(sym, qty)
    if not gone:
        return f"I was not tracking <b>{esc(sym)}</b>, so there is nothing to remove."
    sold_q = min(qty, gone["qty"]) if qty else gone["qty"]
    px = float(m.group(3)) if m.group(3) else _last_close(sym)
    txt = f"✅ Removed <b>{esc(sym)}</b> ({sold_q} shares)."
    if px:
        pnl = (px - gone["buy_price"]) * sold_q
        txt += f" At {guide.price(px)}: {'+' if pnl >= 0 else '-'}{guide.inr(abs(pnl))} ({100 * (px / gone['buy_price'] - 1):+.1f}%) before charges."
    return txt + " Cancel its GTT (Stocks → Orders → GTT Orders). To add the money to your pool: <code>pool N</code>."


def _do_positions() -> str:
    pos = tracker.load()
    if not pos:
        return "I am not tracking any stocks yet. After you buy one, reply <code>bought SYMBOL QTY at PRICE</code>."
    results, updated = tracker.review(pos)
    tracker.save(updated)
    return "\n".join(["<b>Your tracked stocks</b>"] + tracker.format_review(results))


def _do_import() -> str:
    res = portfolio.import_latest()
    if not res["found"]:
        return ("I could not find any Groww reports from the last 14 days in your Downloads folder. "
                "Download them in Groww (Profile → Reports), then send <code>import</code> again.")
    names = {"stock_holdings": "Stocks holdings", "mf_holdings": "Mutual-fund holdings", "stock_orders": "Stock orders",
             "mf_orders": "Fund orders", "stock_pnl": "Stocks P&amp;L"}
    ok = [names[i["type"]] for i in res["imported"]]
    lines = [f"✅ Imported: {', '.join(ok) if ok else 'nothing'}."]
    for e in res["errors"]:
        lines.append(f"⚠️ {esc(e['file'])}: {esc(e['error'])}")
    miss = [names[k] for k in res["missing"]]
    if miss:
        lines.append(f"Not found (fine if you did not need them this week): {', '.join(miss)}.")
    today = market.now_ist().date()
    old = [names[k] for k in ("stock_holdings", "mf_holdings") if k in res.get("file_dates", {})
           and (today - date.fromisoformat(res["file_dates"][k])).days > 3]
    if old:
        lines.append(f"⚠️ {', '.join(old)} {'is' if len(old) == 1 else 'are'} from more than 3 days ago, so this is not fresh data. "
                     "Download new reports in Groww and send <code>import</code> again.")
    pf = res["portfolio"]
    lines.append(f"Your portfolio now has {len(pf.get('stocks', []))} stocks and {len(pf.get('mfs', []))} funds. Tomorrow's message will use it.")
    lines += _cloud_copy_hint(ok)
    return "\n".join(lines)


def _repo_url() -> str | None:
    """https://github.com/OWNER/REPO of this install (from git), or None."""
    try:
        import subprocess
        out = subprocess.run(["git", "config", "--get", "remote.origin.url"], cwd=str(Path(__file__).resolve().parent.parent),
                             capture_output=True, text=True, timeout=5).stdout.strip()
        m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?$", out)
        return f"https://github.com/{m.group(1)}" if m else None
    except Exception:
        return None


def _cloud_copy_hint(imported: list, windows: bool | None = None) -> list[str]:
    """After an import, put the cloud copy of the portfolio on the Windows clipboard so updating the GitHub secret is one paste."""
    import os
    if not imported or not (os.name == "nt" if windows is None else windows):
        return []
    try:
        from . import briefing
        briefing.export_for_github()                 # copies to the clipboard (Windows)
    except Exception:
        return []
    repo = _repo_url() or "https://github.com/YOUR-NAME/YOUR-REPO"
    return ["", "☁️ <b>One last step for the cloud message</b> (only if you use it): the new portfolio is copied on your PC clipboard. "
            f"Open {repo}/settings/secrets/actions, click <b>PORTFOLIO_DATA</b> → Update secret → paste → Update."]


# ---------------------------------------------------------------- receiving messages
def _offset_path():
    return data_dir() / "tg_offset.sav"


def _beat_path() -> Path:
    return data_dir() / "listener.beat"


def listener_alive(max_age_s: float = 150) -> bool:
    try:
        return time.time() - _beat_path().stat().st_mtime < max_age_s
    except OSError:
        return False


def _get_updates(token: str, offset: int | None, timeout: int) -> list[dict] | None:
    try:
        r = requests.get(f"{notify.API}/bot{token}/getUpdates", timeout=timeout + 15,
                         params={"timeout": timeout, **({"offset": offset} if offset else {})})
        if r.status_code in (401, 404):
            raise ValueError("Telegram rejected the bot token.")
        return r.json().get("result", []) if r.ok else None
    except requests.RequestException:
        return None


def process_updates(updates: list[dict], chat_id: str, today: date | None = None) -> int:
    """Answer every text message from the owner's chat. Returns the next update offset."""
    nxt = 0
    for u in updates:
        nxt = max(nxt, int(u.get("update_id", 0)) + 1)
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(chat_id) or not msg.get("text"):
            continue
        if intents.is_send_intent(msg["text"]) and time.time() - float(msg.get("date") or time.time()) > STALE_SEND_SECONDS:
            continue
        try:
            reply = handle(msg["text"], today)
        except Exception as e:  # never let one bad message stop the listener
            reply = f"Sorry, something went wrong ({esc(type(e).__name__)}). Please try again."
        if reply:
            notify.send(reply)
    return nxt


def poll_once(timeout: int = 0) -> int:
    """Read and answer queued messages once.

    Returns the number of updates handled, 0 if there was nothing (or Telegram is not set up), or -1 if Telegram could not
    be reached or the offset could not be saved (the caller should back off).
    The offset is saved BEFORE acting on the messages, so a crash or a failed save can never run the same
    'bought' twice and double-count your pool and shares (at worst a message is skipped, and you resend it).
    """
    token, chat = notify.get_credentials()
    if not (token and chat):
        return 0
    try:
        off = vault.read_json(_offset_path(), None)
    except (OSError, ValueError):
        off = None
    if not isinstance(off, int):
        # first ever poll: skip whatever was said before the bot was set up (0 = "initialised, nothing queued")
        ups = _get_updates(token, None, 0)
        if ups is None:
            return -1
        try:
            vault.write_json(_offset_path(), max((int(u.get("update_id", 0)) for u in ups), default=-1) + 1)
        except OSError:
            return -1
        return 0
    ups = _get_updates(token, off or None, timeout)
    if ups is None:
        return -1
    if not ups:
        return 0
    try:
        vault.write_json(_offset_path(), max(int(u.get("update_id", 0)) for u in ups) + 1)
    except OSError:
        return -1                     # could not record progress: do NOT act, the messages stay queued for the next try
    process_updates(ups, chat)
    return len(ups)


def code_stamp() -> float:
    """Newest modification time of the program files. Changes when you copy a newer version over this folder."""
    try:
        return max(p.stat().st_mtime for p in Path(__file__).resolve().parent.glob("*.py"))
    except (OSError, ValueError):
        return 0.0


def listen(max_loops: int | None = None) -> None:
    """Long-poll Telegram forever, answering instantly.

    A heartbeat file (touched only after a successful poll) tells the morning job not to compete for messages.
    Failures back off 10 s, 20 s, 40 s... up to 60 s instead of hammering Telegram.
    """
    n, fails = 0, 0
    started_with = code_stamp()
    try:
        _beat_path().write_text(str(time.time()))
    except OSError:
        pass
    while max_loops is None or n < max_loops:
        n += 1
        if code_stamp() > started_with + 1:        # new program files were copied in: restart with them so the bot is never out of date
            try:
                from . import __main__ as cli
                try:
                    _beat_path().unlink()              # first: the new process refuses to start while a heartbeat looks alive
                except OSError:
                    pass
                if cli._spawn_listener():
                    return
                _beat_path().write_text(str(time.time()))   # could not start a new one: stay alive
            except Exception:
                pass
            started_with = code_stamp()            # could not restart (not Windows?): keep running, do not retry every loop
        try:
            r = poll_once(timeout=50)
        except ValueError:
            time.sleep(300)           # token rejected: wait, maybe the user is re-running setup
            continue
        except Exception:
            r = -1
        if r < 0:
            fails += 1
            time.sleep(min(60, 5 * 2 ** min(fails, 4)))
        else:
            fails = 0
            try:
                _beat_path().write_text(str(time.time()))
            except OSError:
                pass
