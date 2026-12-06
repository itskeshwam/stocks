"""Command line: python -m advisor <command>"""
from __future__ import annotations
import argparse
import getpass
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import date, datetime
from pathlib import Path

from . import __version__

TASK_NAME = "StockAdvisorAlerts"
ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- console helpers
def _flush_input() -> None:
    """Throw away keystrokes already waiting in the console.

    The classic bug: `choice` in a .bat file reads only "Y" and leaves the Enter key in the
    buffer, so the next prompt instantly receives an empty line and moves on before the user
    can paste anything.
    """
    try:
        if os.name == "nt":
            import msvcrt
            while msvcrt.kbhit():
                msvcrt.getwch()
        elif sys.stdin and sys.stdin.isatty():
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:
        pass


def _ask(prompt: str) -> str:
    _flush_input()
    return input(prompt).strip()


def _yes_no(question: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        a = _ask(f"{question} [{hint}]: ").lower()
        if not a:
            return default
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        print("  Please type y or n.")


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _is_our_app(port: int) -> bool:
    import requests
    try:
        r = requests.get(f"http://127.0.0.1:{port}/api/health", timeout=2)
        return r.ok and "password_set" in r.json()
    except (requests.RequestException, ValueError):
        return False


# ---------------------------------------------------------------- password
def _prompt_new_password() -> None:
    from . import security
    print("Choose a dashboard password (at least 10 characters).")
    print("Typing is hidden. To paste: right-click in this window (or Ctrl+V / Ctrl+Shift+V).")
    while True:
        _flush_input()
        p1 = getpass.getpass("  New password: ")
        p2 = getpass.getpass("  Repeat password: ")
        if p1 != p2:
            print("  Passwords do not match, try again.")
            continue
        try:
            security.set_password(p1)
        except ValueError as e:
            print(f"  {e}")
            continue
        print("  Password saved (salted scrypt hash, never stored in plain text).")
        return


def cmd_no_password(a):
    from . import security
    security.set_local_open(not a.off)
    if a.off:
        print("Password is required again.")
    else:
        print("No password needed when you open the dashboard on THIS computer (http://localhost:8765). This is the normal setting.")
        print("Phone / network access still needs a password: set one with set-password if you ever use it.")
    return 0


def cmd_set_password(a):
    from . import security
    if security.password_is_set() and not _yes_no("A password is already set. Replace it?", default=False):
        print("Kept the existing password.")
        return 0
    _prompt_new_password()
    return 0


# ---------------------------------------------------------------- telegram
def _telegram_wizard() -> bool:
    """Interactive Telegram connection. Returns True when a working connection was saved."""
    from . import notify
    print("  1) In Telegram, open @BotFather, send  /newbot  and follow the steps.")
    print("     It finally shows a token that looks like  123456789:AAH-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
    bot = None
    token = ""
    for _ in range(4):
        raw = _ask("  2) Paste the token here and press Enter (type 'skip' to cancel): ")
        if raw.lower() in ("skip", "s", "q"):
            return False
        token = notify.clean_token(raw)
        if not token:
            print("     Nothing was entered. Right-click in this window to paste, then press Enter.")
            continue
        if not notify.token_looks_valid(token):
            print("     That does not look like a bot token (expected digits, a colon, then ~35 letters/numbers).")
            continue
        bot, err = notify.get_me(token)
        if bot:
            break
        print(f"     {err}")
    if not bot:
        print("  Could not verify a token. Run setup.bat again whenever you are ready.")
        return False

    uname = bot.get("username") or "your_bot"
    print(f"     Token accepted: your bot is @{uname}")
    print(f"  3) Open  https://t.me/{uname}  in Telegram, press START, and send any message (for example: hi).")
    chat = None
    for _ in range(4):
        ans = _ask("     When you have sent it, press Enter here (or paste your numeric chat ID, or 'skip'): ")
        if ans.lower() in ("skip", "s", "q"):
            return False
        if ans:
            if notify.CHAT_ID_RE.match(ans):
                chat = ans
                break
            print("     A chat ID is a number such as 123456789. Leave it empty and press Enter to auto-detect instead.")
            continue
        print("     Looking for your message", end="", flush=True)
        try:
            chat = notify.discover_chat_id(token, wait_s=30, on_wait=lambda: print(".", end="", flush=True))
        except ValueError as e:
            print(f"\n     {e}")
            return False
        print()
        if chat:
            break
        print(f"     No message found yet. Make sure you opened @{uname}, pressed START and sent a message, then try again.")
    if not chat:
        print("  Could not detect your chat ID. Tip: message @userinfobot in Telegram to see your ID, then run setup.bat again.")
        return False

    notify.save_credentials(token, chat)
    if notify.send("✅ Stock Advisor is connected. You will get daily scans and portfolio alerts here.", token, chat):
        print("  Test message sent - check Telegram!")
    else:
        print(f"  Saved, but the test message failed: {notify.last_error}")
    print()
    print("  Optional (daily scan while your PC is off): add these two GitHub repository secrets")
    print("  (Settings > Secrets and variables > Actions):")
    print("     TELEGRAM_BOT_TOKEN = the token you pasted")
    print(f"     TELEGRAM_CHAT_ID   = {chat}")
    return True


def cmd_telegram(a):
    try:
        ok = _telegram_wizard()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
        return 1
    return 0 if ok else 1


# ---------------------------------------------------------------- windows extras (scheduled task, shortcut)
def _powershell(script: str, **env) -> tuple[bool, str]:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                           capture_output=True, text=True, timeout=60, env={**os.environ, **env})
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def _task_exists() -> bool:
    if os.name != "nt":
        return False
    try:
        return subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


MORNING_IST = "09:20"  # just after the 09:15 NSE open, so a market holiday can be detected from live data


def _local_time_for_ist(hhmm: str) -> tuple[str, bool]:
    """Convert an India-time HH:MM to this PC's local HH:MM. Second value: True if it falls on a different calendar day."""
    from .market import IST
    h, m = (int(x) for x in hhmm.split(":"))
    ist = datetime.now(IST).replace(hour=h, minute=m, second=0, microsecond=0)
    loc = ist.astimezone()
    return loc.strftime("%H:%M"), loc.date() != ist.date()


WEEKEND_TASK = "StockAdvisorWeekend"
LISTENER_TASK = "StockAdvisorListener"
WEEKEND_IST = "10:00"  # Saturday and Sunday: refresh reminder


def _register_task(name: str, args: str, trigger: str, settings: str) -> tuple[bool, str]:
    """Create/replace a Windows scheduled task that runs `pythonw -m advisor <args>` hidden. trigger/settings are PowerShell snippets."""
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    script = (
        f"$a=New-ScheduledTaskAction -Execute $env:SA_EXE -Argument '-m advisor {args}' -WorkingDirectory $env:SA_DIR;"
        "$at=[datetime]::ParseExact($env:SA_TIME,'HH:mm',[Globalization.CultureInfo]::InvariantCulture);"
        f"$t={trigger};"
        f"$s={settings};"
        f"Register-ScheduledTask -TaskName '{name}' -Action $a -Trigger $t -Settings $s -Force -ErrorAction Stop | Out-Null"
    )
    local = _local_time_for_ist(WEEKEND_IST)[0]
    return _powershell(script, SA_EXE=str(exe), SA_DIR=str(ROOT), SA_TIME=local)


_BASE = "New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries"


def _create_task(at_ist: str = MORNING_IST) -> tuple[bool, str]:
    """The weekday morning message."""
    local, _ = _local_time_for_ist(at_ist)
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    script = (
        "$a=New-ScheduledTaskAction -Execute $env:SA_EXE -Argument '-m advisor alerts' -WorkingDirectory $env:SA_DIR;"
        "$at=[datetime]::ParseExact($env:SA_TIME,'HH:mm',[Globalization.CultureInfo]::InvariantCulture);"
        "$t=New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $at;"
        f"$s={_BASE} -ExecutionTimeLimit (New-TimeSpan -Hours 1);"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $s -Force -ErrorAction Stop | Out-Null"
    )
    return _powershell(script, SA_EXE=str(exe), SA_DIR=str(ROOT), SA_TIME=local)


def _create_weekend_task() -> tuple[bool, str]:
    """Saturday and Sunday reminder to refresh the Groww reports."""
    return _register_task(WEEKEND_TASK, "remind", "New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday,Sunday -At $at",
                          f"{_BASE} -ExecutionTimeLimit (New-TimeSpan -Minutes 30)")


def _create_listener_task() -> tuple[bool, str]:
    """Start the Telegram listener (instant replies) at logon and keep it running."""
    return _register_task(LISTENER_TASK, "listen", "New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME",
                          f"{_BASE} -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) "
                          "-MultipleInstances IgnoreNew")


def _delete_task(name: str) -> bool:
    r = subprocess.run(["schtasks", "/Delete", "/TN", name, "/F"], capture_output=True, text=True)
    return r.returncode == 0


def cmd_schedule(a):
    if os.name != "nt":
        print("Scheduling is only built in for Windows. On other systems use cron: 50 3 * * 1-5  python -m advisor alerts")
        return 1
    if a.remove:
        gone = [n for n in (TASK_NAME, WEEKEND_TASK, LISTENER_TASK) if _delete_task(n)]
        print(f"Removed: {', '.join(gone)}." if gone else "Nothing to remove.")
        return 0
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", a.time):
        print("Time must look like 09:20 (24-hour, India time).")
        return 1
    local, crossed = _local_time_for_ist(a.time)
    ok, msg = _create_task(a.time)
    if not ok:
        print(f"Could not create the task: {msg}")
        return 1
    print(f"Scheduled: Mon-Fri at {a.time} India time (= {local} on this PC). If the PC is off then, it runs when it next starts.")
    wl = _local_time_for_ist(WEEKEND_IST)[0]
    ok, msg = _create_weekend_task()
    print(f"Scheduled: Sat+Sun at {WEEKEND_IST} India time (= {wl} on this PC): reminder to send your latest Groww reports."
          if ok else f"Could not create the weekend reminder: {msg}")
    ok, msg = _create_listener_task()
    print("Scheduled: the Telegram listener starts when you log in (instant replies to 'bought ...', 'pool', 'import')."
          if ok else f"Could not create the listener task: {msg}")
    if crossed:
        print("Warning: this PC's time zone puts that on a different calendar day, so the Mon-Fri days may be off by one.")
    return 0


def _create_shortcut() -> tuple[bool, str]:
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$w=New-Object -ComObject WScript.Shell;"
        "$l=$w.CreateShortcut((Join-Path $d 'Stock Advisor.lnk'));"
        "$l.TargetPath=$env:SA_BAT;$l.WorkingDirectory=$env:SA_DIR;$l.IconLocation='shell32.dll,13';$l.Save()"
    )
    return _powershell(script, SA_BAT=str(ROOT / "run.bat"), SA_DIR=str(ROOT))


# ---------------------------------------------------------------- guided setup
def cmd_setup(a):
    from . import notify, security
    try:
        print("--- Step 1: dashboard password ---")
        print("  Not needed: the dashboard only opens on this PC. (To require one anyway: set-password, then no-password --off.)")

        print("\n--- Step 2: Telegram alerts (optional) ---")
        if notify.configured():
            print("  Telegram is already connected.")
            if _yes_no("  Connect a different bot?", default=False):
                _telegram_wizard()
        elif _yes_no("  Connect Telegram alerts now?", default=True):
            _telegram_wizard()
        else:
            print("  Skipped. You can do this later with setup.bat.")

        if os.name == "nt":
            print("\n--- Step 3: morning ideas + portfolio check (optional) ---")
            if _task_exists():
                print("  The weekday morning message is already scheduled (change it with: python -m advisor schedule --time 09:20).")
            elif _yes_no(f"  Send today's 3 stock ideas + portfolio alerts at {MORNING_IST} on market days (runs when this PC is on)?", default=True):
                ok, msg = _create_task()
                print("  Scheduled task created." if ok else f"  Could not create it: {msg}")

            print("\n--- Step 4: desktop shortcut (optional) ---")
            if _yes_no("  Add a 'Stock Advisor' shortcut to your Desktop?", default=True):
                ok, msg = _create_shortcut()
                print("  Dashboard shortcut added." if ok else f"  Could not create it: {msg}")
                cmd_launcher(argparse.Namespace(folder=None))   # 'Stock Advisor - Start.vbs': one double-click starts everything hidden
    except (KeyboardInterrupt, EOFError):
        print("\nSetup interrupted. Run setup.bat again to continue; finished steps are skipped.")
        return 1
    return 0


# ---------------------------------------------------------------- server
def _open_when_ready(url: str, port: int) -> None:
    for _ in range(120):
        if _port_open(port):
            webbrowser.open(url)
            return
        time.sleep(0.5)


def cmd_serve(a):
    import uvicorn
    from . import security
    url = f"http://localhost:{a.port}"
    if _port_open(a.port):
        if _is_our_app(a.port):
            print(f"Stock Advisor is already running - opening {url}")
            if not a.no_browser:
                webbrowser.open(url)
            return 0
        print(f"Port {a.port} is used by another program. Close it, or run:  python -m advisor serve --port {a.port + 1}")
        return 1
    if not security.password_is_set() and not security.local_open():
        if not sys.stdin or not sys.stdin.isatty():
            print("No password set. Run setup.bat (or: python -m advisor set-password)")
            return 1
        print("First, choose a password for your dashboard.")
        try:
            _prompt_new_password()
        except (KeyboardInterrupt, EOFError):
            return 1
    host = "127.0.0.1"  # never bind to 0.0.0.0: use Tailscale for phone access
    print(f"Stock Advisor running at {url}  (leave this window open; Ctrl+C to stop)")
    if not a.no_browser:
        threading.Thread(target=_open_when_ready, args=(url, a.port), daemon=True).start()
    uvicorn.run("advisor.server:app", host=host, port=a.port, log_level="warning", server_header=False)
    return 0


# ---------------------------------------------------------------- reports
def _market_gate(force: bool) -> bool:
    """True if a morning message may be sent today. Weekends and NSE holidays are skipped unless --force."""
    from . import market
    ok, why = market.market_status(probe=not force, wait=not force)   # --force never waits or probes
    if ok:
        return True
    if force:
        print(f"Note: {why} - sending anyway because of --force.")
        return True
    print(f"Nothing sent: {why}. (Run with --force to send anyway.)")
    return False


def cmd_scan(a):
    from . import notify, scanner
    from .server import get_settings
    if a.notify and not _market_gate(a.force):
        return 0
    res = scanner.run_scan(get_settings() if not a.ci else None, log=print)
    print(f"Scanned {res['scored']} liquid stocks in {res['seconds']}s. Market: {res['regime'].get('label')}")
    for b in res["buys"][:10]:
        print(f"  {b['symbol']:<12} score {b['score']:>5.1f}  {b['action']:<14} conf {b['confidence']['score']}")
    if a.notify:
        ok = notify.send(notify.format_scan(res))
        print("Telegram:", "sent" if ok else f"NOT sent ({notify.last_error})")
        if not ok and a.ci and notify.configured():
            return 1  # secrets exist but are wrong: turn the GitHub Action red so it gets noticed
    return 0


def _fresh_scan(settings: dict, max_age_h: float = 20):
    """Reuse a recent scan, otherwise run a new one; fall back to the old one if the network fails."""
    from . import market, scanner
    scan, age = scanner.load_scan(), scanner.scan_age_hours()
    stale = scan is None or age is None or age > max_age_h
    if not stale:
        # a scan made mid-session (or before the last close) is built on an older bar than the newest completed day
        bars = []
        for b in scan.get("buys", []):
            try:
                bars.append(datetime.fromisoformat(b["as_of"]).date())
            except (KeyError, TypeError, ValueError):
                pass
        stale = bool(bars) and max(bars) < market.last_completed_session()
    if stale:
        print("Refreshing the market scan (a few minutes)...")
        try:
            scan = scanner.run_scan(settings, log=print)
        except Exception as e:
            print(f"Scan failed ({type(e).__name__}); using the previous one." if scan else f"Scan failed ({type(e).__name__}).")
    return scan


def _say(text: str) -> None:
    """Show a message on the console if there is one. Never let a printing problem stop the Telegram message."""
    try:
        print(text)
    except (UnicodeEncodeError, OSError, ValueError):
        pass


def _short(text: str, n: int) -> str:
    """Trim to n characters at a sentence or word boundary (never mid-word)."""
    text = (text or "").strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    end = max(cut.rfind(". "), cut.rfind("; "))
    if end > n * 0.5:
        return cut[:end + 1]
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"


def cmd_budget(a):
    from . import vault
    from .server import get_settings, settings_path
    s = get_settings()
    if a.amount is None:
        print(f"Investable cash: Rs {s['capital']:,.0f}  (set it with: python -m advisor budget 50000)")
        return 0
    if not 0 <= a.amount <= 1e9:
        print("Enter an amount between 0 and 1,000,000,000.")
        return 1
    vault.write_json(settings_path(), {**s, "capital": float(a.amount)})
    print(f"Saved. Extra cash available to invest: Rs {a.amount:,.0f}")
    return 0


SEEN_GAP_DAYS = 5     # an idea absent longer than this counts as new again (covers a long weekend plus a holiday)
SEEN_KEEP_DAYS = 30


def _read_seen(path) -> dict:
    """The idea history as {symbol: {"first": iso, "last": iso}}; anything malformed is ignored, never fatal."""
    from . import vault
    try:
        raw = vault.read_json(path, {})
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for sym, h in raw.items():
        try:
            datetime.fromisoformat(h["first"])
            datetime.fromisoformat(h["last"])
            out[str(sym)] = {"first": h["first"], "last": h["last"]}
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _first_seen(path, today) -> dict[str, str]:
    """{symbol: ISO date first suggested}, only for ideas seen within the last SEEN_GAP_DAYS days."""
    return {s: h["first"] for s, h in _read_seen(path).items()
            if (today - datetime.fromisoformat(h["last"]).date()).days <= SEEN_GAP_DAYS}


def _save_seen(path, symbols, today) -> None:
    from . import vault
    hist = _read_seen(path)
    seen = _first_seen(path, today)
    for s in symbols:
        hist[s] = {"first": seen.get(s, today.isoformat()), "last": today.isoformat()}
    hist = {s: h for s, h in hist.items() if (today - datetime.fromisoformat(h["last"]).date()).days <= SEEN_KEEP_DAYS}
    vault.write_json(path, hist)


def cmd_alerts(a):
    """The morning message: sell alerts, tracked buys, the pool and today's 3 ideas with ONE guided buy."""
    from . import analysis, chatbot, guide, market, notify, pool, portfolio, tracker, vault
    from .config import data_dir
    from .server import get_settings
    if not _market_gate(a.force):
        return 0
    today = market.now_ist().date()
    cfg = get_settings()
    sent_p = data_dir() / "morning_sent.sav"
    if not a.force and not a.dry_run:
        try:
            if vault.read_json(sent_p, None) == today.isoformat():
                print("Today's message was already sent, so nothing more is sent (use --force to send again).")
                return 0
        except (OSError, ValueError):
            pass
    if not a.dry_run and not chatbot.listener_alive():
        try:
            chatbot.poll_once()          # answer replies queued since yesterday (a running `listen` does this instantly)
        except Exception as e:
            print(f"(could not read Telegram replies: {type(e).__name__})")
    pf = portfolio.load()
    has_pf = bool(pf.get("stocks") or pf.get("mfs"))
    seen_p = data_dir() / "ideas_seen.sav"
    state_p = data_dir() / "alerts_state.sav"
    scan = _fresh_scan(cfg)

    # 1. sell alerts for what is in the imported Groww portfolio
    alerts, new_state, held = [], {}, set()
    if has_pf:
        res = analysis.analyze_portfolio(pf, cfg, scan, with_news=False)
        held = {i["symbol"] for i in res["stocks"] if i.get("symbol")}
        state = vault.read_json(state_p, {}) or {}
        tiny = max(300.0, 0.01 * res["totals"]["value"])  # positions this small never justify a phone alert
        for it in res["stocks"] + res["mutual_funds"]:
            if it.get("value", 0) < tiny:
                continue
            v = it.get("verdict", {})
            key = it["name"]
            act = v.get("action", "")
            bad = act.startswith(("SELL", "EXIT")) or (act.startswith("TRIM") and v.get("urgency") != "low")
            new_state[key] = act if bad else ""
            if bad and (getattr(a, "all_alerts", False) or state.get(key) != act):
                alerts.append({"name": it["name"], "level": v.get("urgency", "medium"), "text": f"{act}. {_short((v.get('why') or [''])[0], 90)}"})
    parts = []
    if alerts:
        parts.append(notify.format_alerts(alerts))

    # 2. stocks you told me you bought (dropped once they appear in the imported Groww holdings)
    tracked = [p for p in tracker.load() if p["symbol"] not in held]
    updated = tracked
    if tracked:
        try:
            results, updated = tracker.review(tracked)
            parts.append("\n".join(["<b>Your tracked stocks</b>"] + tracker.format_review(results)))
        except Exception as e:
            print(f"(could not review tracked stocks: {type(e).__name__})")

    # 3. the pool and today's ideas
    shown = []
    # the pool grows every market day, whether or not today's scan has ideas, so no saved day is ever lost
    state_pool, _ = pool.accrue(cfg, today, persist=not a.dry_run)
    if scan and scan.get("buys") and not a.no_ideas:
        plan = pool.plan_today(scan, state_pool, cfg, held | {p["symbol"] for p in tracked})
        try:
            from . import live
            live.annotate(plan["ideas"])      # the message is built on the last close: say if the price has already run up
        except Exception:
            pass
        shown = [b["symbol"] for b in plan["ideas"]]
        parts.append(notify.format_plan(plan, scan, today, _first_seen(seen_p, today)))
    note = guide.stale_note(pf if has_pf else None, today)
    if note and parts:
        parts.append(note)
    if not parts:
        if not a.dry_run:
            vault.write_json(state_p, new_state)
        if getattr(a, "on_demand", False) and not a.dry_run:
            notify.send("✅ Nothing needs your attention right now: no sell alerts, no tracked stocks to review and no strong ideas today.")
        print("Nothing to send today.")
        return 0
    msg = "\n\n".join(parts)
    _say(msg)
    if a.dry_run:
        print("\n(dry run: nothing was sent and nothing was remembered)")
        return 0
    sent = notify.send(msg)
    print("Telegram:", "sent" if sent else f"NOT sent ({notify.last_error})")
    if sent:
        vault.write_json(sent_p, today.isoformat())   # so a second click or a catch-up run today does not send it again
    if sent or not notify.configured():
        vault.write_json(state_p, new_state)  # only remember what was actually delivered
        # re-read: a `bought`/`sold` reply may have arrived while this ran. Merge only what the review changed.
        tracker.save(tracker.merge_review(tracker.load(), updated, drop=held))
        if shown:
            _save_seen(seen_p, shown, today)
    return 0 if sent else 1


def cmd_remind(a):
    """Weekend Telegram reminder with the exact Groww reports to download. Skipped if the portfolio was refreshed recently."""
    from . import guide, market, notify, portfolio, vault
    from .config import data_dir
    today = market.now_ist().date()
    if today.weekday() < 5 and not a.force:
        print("The weekend reminder is only sent on Saturday and Sunday (use --force to send anyway).")
        return 0
    pf = portfolio.load()
    has_pf = bool(pf.get("stocks") or pf.get("mfs"))
    age = portfolio.data_age_days(pf, today)
    age = 999 if age is None else age
    state_p = data_dir() / "reminded.sav"
    try:
        last = vault.read_json(state_p, None)
    except (OSError, ValueError):
        last = None
    if not a.force:
        if age <= 3:
            print(f"Your Groww data is only {age} day(s) old: no reminder needed.")
            return 0
        if last == today.isoformat():
            print("Already reminded today.")
            return 0
    second = isinstance(last, str) and last != today.isoformat() and (today - date.fromisoformat(last)).days <= 2
    msg = guide.weekend_reminder(pf if has_pf else None, today, second=second)
    _say(msg)
    if a.dry_run:
        print("\n(dry run: nothing was sent)")
        return 0
    sent = notify.send(msg)
    print("Telegram:", "sent" if sent else f"NOT sent ({notify.last_error})")
    if sent:
        vault.write_json(state_p, today.isoformat())
    return 0 if sent else 1


def cmd_listen(a):
    from . import chatbot, notify
    if not notify.configured():
        print("Telegram is not set up yet. Run setup.bat first.")
        return 1
    if chatbot.listener_alive():
        print("The Telegram listener is already running: nothing to do.")   # two listeners would fight over the same messages
        return 0
    print("Listening for your Telegram messages (Ctrl+C to stop). Try sending the bot: help")
    chatbot.listen()
    return 0


def _spawn_listener() -> bool:
    """Start `listen` as a detached, hidden background process that survives this command ending."""
    if os.name != "nt":
        return False
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    try:
        from .config import data_dir
        log_path = data_dir() / "listener.log"
        try:
            if log_path.exists() and log_path.stat().st_size > 200_000:
                log_path.unlink()
        except OSError:
            pass
        log = open(log_path, "ab")                        # whatever the hidden bot prints or crashes with ends up here
        flags = 0x00000008 | 0x00000200 | 0x08000000     # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        subprocess.Popen([str(exe), "-m", "advisor", "listen"], cwd=str(ROOT), creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        return True
    except OSError:
        return False


START_LOCK_SECONDS = 15 * 60


def cmd_start(a):
    """One click: make sure the Telegram listener runs, then send today's morning message unless it was already sent.

    Safe to click as often as you like: a second click while the first is still working, or after today's message,
    does nothing.
    """
    from . import chatbot
    from .config import data_dir
    lock = data_dir() / "start.lock"
    try:
        if time.time() - lock.stat().st_mtime < START_LOCK_SECONDS:
            print("Already starting (another click is still working). Nothing to do.")
            return 0
    except OSError:
        pass
    try:
        lock.write_text(str(time.time()))
    except OSError:
        pass
    try:
        if not chatbot.listener_alive():
            if _spawn_listener():
                print("Started the Telegram listener.")
                time.sleep(4)                       # let it write its first heartbeat before the morning job looks for it
        else:
            print("The Telegram listener is already running.")
        return cmd_alerts(argparse.Namespace(force=False, dry_run=False, no_ideas=False))
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


LAUNCHER_NAME = "Stock Advisor - Start.vbs"


def launcher_vbs(pythonw: Path, root: Path) -> str:
    """The text of the Desktop launcher: same idea as a KeepAwake.vbs. Double-click, a small notice, everything runs hidden."""
    return (
        "' Stock Advisor: double-click to start everything in the background (no windows).\r\n"
        "' It starts the Telegram listener and sends today's message if it has not been sent yet.\r\n"
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'sh.CurrentDirectory = "{root}"\r\n'
        f'sh.Run """{pythonw}"" -m advisor start", 0, False\r\n'
        'sh.Popup "Stock Advisor is running in the background." & vbCrLf & "Today\'s message arrives in Telegram in a few minutes.", 6, "Stock Advisor", 64\r\n'
    )


def desktop_dir() -> Path:
    ok, out = _powershell("[Environment]::GetFolderPath('Desktop')")
    return Path(out.strip()) if ok and out.strip() else Path.home() / "Desktop"


def cmd_launcher(a):
    """Create 'Stock Advisor - Start.vbs' on your Desktop (OneDrive-redirected Desktops are handled)."""
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    target = (Path(a.folder) if a.folder else desktop_dir()) / LAUNCHER_NAME
    try:
        target.write_text(launcher_vbs(exe, ROOT), encoding="ascii", errors="replace", newline="")
    except OSError as e:
        print(f"Could not write {target}: {e}")
        return 1
    print(f"Created: {target}\nDouble-click it any time to start Stock Advisor in the background.")
    return 0


def cmd_import_latest(a):
    from . import portfolio
    res = portfolio.import_latest()
    print(json.dumps({"imported": res["imported"], "errors": res["errors"], "not_found": res["missing"]}, indent=1))
    return 0 if res["imported"] and not res["errors"] else 1


def cmd_briefing(a):
    from . import briefing
    return briefing.run(ci=a.ci, live=a.live)


def cmd_export(a):
    from . import briefing
    print(briefing.export_for_github())
    print("This string contains your holdings (no name/PAN/phone). Keep the GitHub repo PRIVATE.")
    return 0


def cmd_doctor(a):
    """Plain-English check of the Telegram bot: what works, what does not, what to do."""
    from . import chatbot, notify, portfolio
    from .config import data_dir
    problems = []

    def ok(msg):
        print(f"  OK       {msg}")

    def bad(msg, fix):
        print(f"  PROBLEM  {msg}")
        print(f"           -> {fix}")
        problems.append(msg)

    print("Checking your Stock Advisor...\n")
    token, chat = notify.get_credentials()
    if not (token and chat):
        bad("Telegram is not connected on this PC.", "double-click setup.bat and say Yes to the Telegram step (you need the bot token from @BotFather).")
    else:
        me, err = notify.get_me(token)
        if me is None:
            bad(f"Telegram rejected the bot: {err}", "run setup.bat again and paste the token from @BotFather.")
        else:
            ok(f"Telegram bot found: @{me.get('username', '?')}")
            if notify.send("✅ Doctor test: sending works. If you see this on your phone, the bot can talk to you."):
                ok("A test message was just sent: look at your phone now.")
            else:
                bad(f"Could not send a message ({notify.last_error}).", "check the chat id: run setup.bat and connect Telegram again.")
    if chatbot.listener_alive():
        ok("The bot is running on this PC and is listening for your messages.")
    else:
        bad("The bot is NOT running on this PC, so nobody answers when you send hi.",
            "double-click bot.bat and leave that black window open (it shows any error). The hidden version log is in: " + str(data_dir() / "listener.log"))
    if token and chat:
        pend = chatbot._get_updates(token, None, 0)
        if pend is None:
            print("  NOTE     Telegram did not answer the 'waiting messages' check. Another program may be reading your bot (the bot on this PC, or the GitHub job). That is fine.")
        else:
            ok(f"{len(pend)} message(s) are waiting for the bot to read.")
    log = data_dir() / "listener.log"
    if log.exists() and log.stat().st_size:
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:]
        print("\n  Last lines the hidden bot wrote:")
        for line in tail:
            print("    " + line[:160])
    pf = portfolio.load()
    ok(f"Portfolio imported: {len(pf.get('stocks', []))} stocks, {len(pf.get('mfs', []))} funds.") if (pf.get("stocks") or pf.get("mfs")) else bad(
        "No portfolio imported yet.", "open run.bat, Portfolio tab, choose your 5 Groww reports, Import.")
    print()
    if problems:
        print(f"{len(problems)} thing(s) to fix: see the lines marked PROBLEM above.")
        return 1
    print("Everything looks good. Send your bot:  hi")
    return 0


def cmd_analyze(a):
    from . import lookup
    r = lookup.lookup(a.symbol)
    if not r.get("ok"):
        print(r.get("error"))
        return 1
    an = r["analysis"]
    print(f"{r['name']} ({r['symbol']})  price {an['price']}  as of {an['as_of']}")
    print(f"  {r['verdict']}\n  action {an['action']}  score {an['score']}  confidence {an['confidence']['score']}")
    p = an["plan"]
    print(f"  entry {p['entry_zone']}  stop {p['stop_loss']}  targets {p['target_1']} / {p['target_2']}")
    for x in an["reasons"]["positives"]:
        print("   +", x)
    for x in an["reasons"]["negatives"]:
        print("   -", x)
    if r.get("expectation"):
        print("  ", r["expectation"])
    return 0


def cmd_import(a):
    from . import portfolio
    files = []
    for f in a.files:
        with open(f, "rb") as fh:
            files.append((f, fh.read()))
    res = portfolio.import_files(files)
    print(json.dumps({"imported": res["imported"], "errors": res["errors"]}, indent=1))
    return 0 if not res["errors"] else 1


def cmd_backtest(a):
    from . import backtest, data
    u = data.load_universe()
    syms = [s + ".NS" for s in u["Symbol"]][: a.limit or None]
    r = backtest.run(syms, "7y", save=True)
    print(json.dumps(r["simulation"].get("out_of_sample", {}), indent=1))
    return 0


# ---------------------------------------------------------------- entry
def _prepare_streams(cmd: str) -> None:
    """Make output safe: no crashes on emoji in legacy consoles, and no lost errors under pythonw."""
    for name in ("stdout", "stderr"):
        s = getattr(sys, name)
        if s is not None and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(errors="replace")
            except (OSError, ValueError):
                pass
    if sys.stderr is None or sys.stdout is None:  # started by the scheduled task (pythonw): keep tracebacks
        try:
            from .config import data_dir
            log = data_dir() / "alerts.log"
            mode = "w" if log.exists() and log.stat().st_size > 512 * 1024 else "a"
            err = open(log, mode, encoding="utf-8", buffering=1)
            err.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {cmd} ===\n")
            sys.stderr = sys.stderr or err
            # never write holdings to a plain-text log. UTF-8: the default text encoding here is cp1252, which cannot
            # print the rupee sign and used to crash the morning job BEFORE it reached Telegram.
            sys.stdout = sys.stdout or open(os.devnull, "w", encoding="utf-8", errors="replace")
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog="advisor", description=f"Stock Advisor {__version__} - research aid, not financial advice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="guided first-time setup").set_defaults(fn=cmd_setup)
    sub.add_parser("set-password").set_defaults(fn=cmd_set_password)
    s = sub.add_parser("no-password", help="no login on this computer's own browser (phone/network access still needs a password)")
    s.add_argument("--off", action="store_true", help="require the password again")
    s.set_defaults(fn=cmd_no_password)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("scan")
    s.add_argument("--notify", action="store_true")
    s.add_argument("--ci", action="store_true", help="no local data")
    s.add_argument("--force", action="store_true", help="with --notify: send even on a weekend or market holiday")
    s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("alerts", help="send sell alerts + today's 3 stock ideas to Telegram (market days only)")
    s.add_argument("--no-ideas", action="store_true", help="only send sell alerts")
    s.add_argument("--force", action="store_true", help="send even on a weekend or market holiday")
    s.add_argument("--dry-run", action="store_true", help="show the message but do not send or remember anything")
    s.set_defaults(fn=cmd_alerts)
    s = sub.add_parser("remind", help="weekend reminder: which Groww reports to download and how to send them")
    s.add_argument("--force", action="store_true", help="send even on a weekday or when the data is fresh")
    s.add_argument("--dry-run", action="store_true", help="show the message but do not send")
    s.set_defaults(fn=cmd_remind)
    sub.add_parser("listen", help="answer your Telegram messages instantly (bought/sold/pool/import/guide)").set_defaults(fn=cmd_listen)
    sub.add_parser("start", help="one click: start the listener and send today's message if not sent yet").set_defaults(fn=cmd_start)
    s = sub.add_parser("launcher", help="create the 'Stock Advisor - Start.vbs' double-click file on your Desktop")
    s.add_argument("--folder", help="put it here instead of the Desktop")
    s.set_defaults(fn=cmd_launcher)
    sub.add_parser("import-latest", help="import the newest Groww reports found in your Downloads folder").set_defaults(fn=cmd_import_latest)
    s = sub.add_parser("schedule", help="set when the morning message is sent (Windows)")
    s.add_argument("--time", default=MORNING_IST, help="India time, 24h HH:MM (default 09:20)")
    s.add_argument("--remove", action="store_true", help="delete the scheduled task")
    s.set_defaults(fn=cmd_schedule)
    s = sub.add_parser("budget", help="show or set the extra cash you can invest (INR)")
    s.add_argument("amount", nargs="?", type=float)
    s.set_defaults(fn=cmd_budget)
    s = sub.add_parser("briefing", help="cloud morning/on-demand message (market, your portfolio from PORTFOLIO_DATA, live-checked ideas)")
    s.add_argument("--ci", action="store_true", help="running on GitHub: read the portfolio only from the PORTFOLIO_DATA secret")
    s.add_argument("--live", action="store_true", help="on-demand update with live prices")
    s.set_defaults(fn=cmd_briefing)
    sub.add_parser("export-portfolio", help="copy your holdings (no name/PAN/phone) as the GitHub secret PORTFOLIO_DATA").set_defaults(fn=cmd_export)
    sub.add_parser("doctor", help="check the Telegram bot and tell me what is wrong, in plain words").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("analyze")
    s.add_argument("symbol")
    s.set_defaults(fn=cmd_analyze)
    s = sub.add_parser("import")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("backtest")
    s.add_argument("--limit", type=int, default=0)
    s.set_defaults(fn=cmd_backtest)
    sub.add_parser("telegram-setup").set_defaults(fn=cmd_telegram)
    a = ap.parse_args(argv)
    _prepare_streams(a.cmd)
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
