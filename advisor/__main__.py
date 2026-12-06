"""Command line: python -m advisor <command>"""
from __future__ import annotations
import argparse
import getpass
import json
import sys
from datetime import date

from . import __version__


def cmd_set_password(a):
    from . import security
    while True:
        p1 = getpass.getpass("Choose a dashboard password (10+ characters): ")
        p2 = getpass.getpass("Repeat password: ")
        if p1 != p2:
            print("Passwords do not match.")
            continue
        try:
            security.set_password(p1)
            print("Password saved (stored as a salted scrypt hash, never in plain text).")
            return 0
        except ValueError as e:
            print(e)


def cmd_serve(a):
    import uvicorn
    from . import security
    if not security.password_is_set():
        print("No password set. Run:  python -m advisor set-password")
        return 1
    host = "127.0.0.1"  # never bind to 0.0.0.0: use Tailscale for phone access
    print(f"Stock Advisor running at http://127.0.0.1:{a.port}  (Ctrl+C to stop)")
    uvicorn.run("advisor.server:app", host=host, port=a.port, log_level="warning", server_header=False)
    return 0


def cmd_scan(a):
    from . import notify, scanner
    from .server import get_settings
    res = scanner.run_scan(get_settings() if not a.ci else None, log=print)
    print(f"Scanned {res['scored']} liquid stocks in {res['seconds']}s. Market: {res['regime'].get('label')}")
    for b in res["buys"][:10]:
        print(f"  {b['symbol']:<12} score {b['score']:>5.1f}  {b['action']:<14} conf {b['confidence']['score']}")
    if a.notify:
        ok = notify.send(notify.format_scan(res))
        print("Telegram:", "sent" if ok else "NOT sent (not configured?)")
    return 0


def cmd_alerts(a):
    from . import analysis, notify, portfolio, scanner, vault
    from .config import data_dir
    from .server import get_settings
    pf = portfolio.load()
    if not (pf.get("stocks") or pf.get("mfs")):
        print("No portfolio imported yet.")
        return 0
    res = analysis.analyze_portfolio(pf, get_settings(), scanner.load_scan(), with_news=False)
    state_p = data_dir() / "alerts_state.sav"
    state = vault.read_json(state_p, {}) or {}
    alerts, new_state = [], {}
    tiny = max(300.0, 0.01 * res["totals"]["value"])  # positions this small never justify a phone alert
    for it in res["stocks"] + res["mutual_funds"]:
        if it.get("value", 0) < tiny:
            continue
        v = it.get("verdict", {})
        key = it["name"]
        act = v.get("action", "")
        bad = act.startswith(("SELL", "EXIT")) or (act.startswith("TRIM") and v.get("urgency") != "low")
        new_state[key] = act if bad else ""
        if bad and state.get(key) != act:
            alerts.append({"name": it["name"], "level": v.get("urgency", "medium"), "text": f"{act}. {(v.get('why') or [''])[0][:160]}"})
    vault.write_json(state_p, new_state)
    if not alerts:
        print("No new alerts.")
        return 0
    msg = notify.format_alerts(alerts)
    print(msg)
    print("Telegram:", "sent" if notify.send(msg) else "NOT sent")
    return 0


def cmd_briefing(a):
    from . import briefing
    return briefing.run(ci=a.ci)


def cmd_export(a):
    from . import briefing
    print(briefing.export_for_github())
    print("This string contains your holdings (no name/PAN/phone). Keep the repo PRIVATE.")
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


def cmd_telegram(a):
    from . import notify
    print("1) In Telegram open @BotFather, send /newbot, follow the steps, copy the token it gives you.")
    token = getpass.getpass("2) Paste the bot token here (input hidden): ").strip()
    print("3) Now open your new bot in Telegram and send it any message (e.g. 'hi'). Waiting up to 2 minutes...")
    chat = notify.discover_chat_id(token)
    if not chat:
        print("Did not see a message. Try again.")
        return 1
    notify.save_credentials(token, chat)
    ok = notify.send("✅ Stock Advisor is connected. You will get daily scans and portfolio alerts here.")
    print("Test message:", "sent!" if ok else "failed")
    print("For the cloud daily scan, add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID as GitHub repository secrets (see README).")
    print(f"Your chat id is {chat}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="advisor", description=f"Stock Advisor {__version__} - research aid, not financial advice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("set-password").set_defaults(fn=cmd_set_password)
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8765); s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("scan"); s.add_argument("--notify", action="store_true"); s.add_argument("--ci", action="store_true", help="no local data"); s.set_defaults(fn=cmd_scan)
    sub.add_parser("alerts").set_defaults(fn=cmd_alerts)
    s = sub.add_parser("briefing"); s.add_argument("--ci", action="store_true"); s.set_defaults(fn=cmd_briefing)
    sub.add_parser("export-portfolio").set_defaults(fn=cmd_export)
    s = sub.add_parser("analyze"); s.add_argument("symbol"); s.set_defaults(fn=cmd_analyze)
    s = sub.add_parser("import"); s.add_argument("files", nargs="+"); s.set_defaults(fn=cmd_import)
    s = sub.add_parser("backtest"); s.add_argument("--limit", type=int, default=0); s.set_defaults(fn=cmd_backtest)
    sub.add_parser("telegram-setup").set_defaults(fn=cmd_telegram)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
