"""Telegram notifications. Token/chat id come from env vars (GitHub Actions) or the encrypted local vault."""
from __future__ import annotations
import html
import os
import re
import time
from datetime import date

import requests

from . import guide, signals, vault
from .config import DP_CHARGE_PER_SELL, data_dir
from .market import now_ist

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


def split_message(text: str, limit: int = 3900) -> list[str]:
    """Split on line boundaries so an HTML tag (<b>...</b>) is never cut in half: Telegram rejects broken markup."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single absurdly long line: hard split (tags never span lines in our messages)
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def send(text: str, token: str | None = None, chat_id: str | None = None) -> bool:
    global last_error
    t, c = (token, chat_id) if token and chat_id else get_credentials()
    if not (t and c):
        last_error = "Telegram is not configured (run setup.bat or: python -m advisor telegram-setup)."
        return False
    for chunk in split_message(text) or [""]:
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


def _price_note(scan: dict, today: date) -> list[str]:
    """In the morning the prices are the last completed close: tell the reader to check the live price first."""
    dates = []
    for b in scan.get("buys", []):
        try:
            dates.append(date.fromisoformat(b.get("as_of", "")))
        except ValueError:
            pass
    if not dates or max(dates) >= today:
        return []
    d = max(dates)
    return [f"Prices are from the last close ({d:%a} {d.day} {d:%b}). Only buy if the live price is inside the entry zone; skip it if it gapped up."]


def _px(x, up: bool) -> str:
    """A price as typed into Groww: two decimals on the NSE Rs 0.05 grid (rounded up for entries, down for stops/targets)."""
    try:
        return guide.price(guide.tick(float(x), up=up))
    except (TypeError, ValueError):
        return "?"


def _idea_tag(symbol: str, first_seen: dict | None, today: date) -> str:
    """'NEW' for a first-time idea, otherwise how long it has been on the list (needs local history)."""
    if first_seen is None:
        return ""
    d = first_seen.get(symbol)
    try:
        days = (today - date.fromisoformat(d)).days if d else 0
    except ValueError:
        days = 0
    return " 🆕 new today" if days <= 0 else f" · on the list for {days} day{'' if days == 1 else 's'} (levels recalculated today)"


def _idea_block(b: dict, n: int, sized: dict | None = None, tag: str = "") -> list[str]:
    """One buy idea: what, how much, when to enter, when to sell, how long to hold."""
    p = b.get("plan", {})
    z = p.get("entry_zone") or [p.get("price"), p.get("price")]
    price = p.get("price")
    wait = str(p.get("entry_note", "")).startswith("Price looks extended")
    out = [f"<b>{n}. {esc(b.get('name') or b['symbol'])}</b> ({esc(b['symbol'])}) - {esc(b.get('action', ''))}{tag}"]
    if sized:
        qty, amt = sized["qty"], sized["amount"]
        what = f"Buy about <b>{qty} share{'' if qty == 1 else 's'} ≈ {inr(amt)}</b>"
    else:
        what = "Buy"
    lo, hi = _px(z[0], up=False), _px(z[1], up=True)      # the exact prices you would type into Groww (NSE Rs 0.05 grid)
    if wait:
        out.append(f"• {what} only on a dip to {lo}-{hi} (now {_px(price, up=True)}: a bit extended)")
    else:
        out.append(f"• {what} near {_px(price, up=True)} (zone {lo}-{hi})")
    risk_ps, risk_pct = p.get("risk_per_share"), p.get("risk_pct")
    loss = f" - max loss ≈ {inr(sized['max_loss'])}" if sized else (f" ({risk_pct}% below entry)" if risk_pct else "")
    out.append(f"• Stop-loss: sell if it falls to <b>{_px(p.get('stop_loss'), up=False)}</b>{loss}")
    t2 = f", the rest at {_px(p['target_2'], up=False)}" if p.get("target_2") else ""
    out.append(f"• Take profit: half at <b>{_px(p.get('target_1'), up=False)}</b>{t2}, then move the stop up to your entry price")
    out.append("• Hold: keep it while it stays above the stop-loss (usually 2-6 weeks). I tell you each morning to keep, raise the stop or sell")
    if sized and sized.get("est_cost") is not None:
        cp = sized.get("cost_pct")
        warn = " ⚠️ costs take a big bite out of a small position" if cp is not None and cp >= 1.5 else ""
        out.append(f"• Broker + tax costs ≈ {inr(sized['est_cost'])} for buy and sell ({cp}% of the amount){warn}")
    pos = (b.get("reasons") or {}).get("positives") or []
    if pos:
        out.append("• Why: " + esc("; ".join(pos[:2])))
    conf = (b.get("confidence") or {}).get("score")
    if conf is not None:
        out.append(f"• Conviction {conf}/100 (not a probability of profit)")
    if risk_ps and not sized:
        out.append(f"• Size rule: risk at most 1% of your money; shares = (1% of capital) ÷ {inr(risk_ps)}")
    return out


def _dated(prefix: str, today: date | None) -> str:
    today = today or now_ist().date()
    return f"<b>{prefix} - {today:%a} {today.day} {today:%b}</b>"


def choose_ideas(scan: dict, sized_picks: list[dict] | None, budget: float, held: set | None, k: int = 3) -> list[tuple[dict, dict | None]]:
    """The (scan entry, sizing) pairs to show today. With a budget: the sized picks; without: the top-ranked unheld stocks."""
    by_sym = {b["symbol"]: b for b in scan.get("buys", [])}
    if budget > 0:
        return [(by_sym[sp["symbol"]], sp) for sp in (sized_picks or [])[:k] if sp["symbol"] in by_sym]
    out = []
    for b in signals.rank_for_today(scan.get("buys", [])):
        if len(out) >= k:
            break
        if not (held and b["symbol"] in held):
            out.append((b, None))
    return out


def format_ideas(scan: dict, sized_picks: list[dict] | None = None, budget: float = 0, held: set | None = None, k: int = 3,
                 extra_cash: float = 0, first_seen: dict | None = None, today: date | None = None, freed: float = 0) -> str:
    """Telegram 'what to buy, how much, when to sell' message with k (default 3) ideas.

    sized_picks: output of analysis.redeploy_ideas()['picks'] (quantities respecting the user's budget/risk limits).
    Without a budget we still show the ideas and the sizing rule.
    first_seen: {symbol: ISO date it was first suggested}; adds a "new today" / "on the list for N days" tag.
    """
    today = today or now_ist().date()
    lines = [_dated(f"Today's {k} stock ideas", today)] + _market_line(scan) + _price_note(scan, today)
    if budget > 0:
        src = " + ".join(x for x in ("your extra cash" if extra_cash > 0 else "", "money freed by the EXIT/SELL suggestions" if freed > 0 else "") if x)
        lines.append(f"Budget: {inr(budget)}" + (f" ({src})" if src else "") + ". Suggested: at most 40% in single stocks, the rest in an index fund.")
        if extra_cash <= 0:
            lines.append("Have more to invest? Tell the app: python -m advisor budget 50000")
    lines.append("")
    chosen = choose_ideas(scan, sized_picks, budget, held, k)
    n = len(chosen)
    for i, (b, sp) in enumerate(chosen, 1):
        lines += _idea_block(b, i, sp, _idea_tag(b["symbol"], first_seen, today)) + [""]
    if budget > 0 and n > 1:
        total = sum((sp or {}).get("amount") or 0 for _, sp in chosen)
        lines += [f"Buying all {n} would use about {inr(total)} of your {inr(budget)}.", ""]
    elif budget <= 0 and n:
        lines += ["To get exact share counts, tell the app your investable cash: python -m advisor budget 50000", ""]
    if not n:
        lines.append("No stock passes the filters for your budget and risk limits today. Doing nothing is a valid position.")
        lines.append("")
    elif n < k:
        lines.append(f"Only {n} of {k}: no other stock passes the quality filters or fits your budget today. Fewer ideas beats forcing bad ones.")
        lines.append("")
    lines.append("Research aid, not advice. No tool can guarantee profit. Always place the stop-loss.")
    return "\n".join(lines)


def _why(b: dict, n: int = 1) -> str:
    pos = (b.get("reasons") or {}).get("positives") or []
    return esc("; ".join(pos[:n])) if pos else ""


def _market_short(scan: dict, today: date) -> str:
    """One line: market mood and the 'prices are last close' reminder."""
    rg = scan.get("regime", {})
    mood = esc(rg.get("label", "?"))
    nifty = f" (Nifty {esc(rg.get('nifty'))})" if rg.get("nifty") not in (None, "?") else ""
    dates = []
    for b in scan.get("buys", []):
        try:
            dates.append(date.fromisoformat(b.get("as_of", "")))
        except ValueError:
            pass
    stale = bool(dates) and max(dates) < today
    note = (f"Prices = last close ({max(dates):%a %d %b}): check the live price first." if stale else "")
    warn = " ⚠️ market is falling: go slow." if rg.get("bear") else ""
    return f"Market: {mood}{nifty}.{warn} {note}".strip()


def _pick_line(b: dict, n: int, tag: str = "") -> str:
    """One pick on one line: what to buy near, target, stop-loss (all prices exactly as typed into Groww)."""
    p = b.get("plan", {})
    z = p.get("entry_zone") or [p.get("price"), p.get("price")]
    close, lo, hi = _px(p.get("price"), up=True), _px(z[0], up=False), _px(z[1], up=True)
    if signals.is_extended(b):
        buy = f"wait for a dip to {lo}-{hi} (last close {close})"
    else:
        buy = f"buy around {close} (pay no more than {hi})"
    live = (b.get("live") or {}).get("text")
    return (f"{n}. <b>{esc(b['symbol'])}</b> - {buy} · target {_px(p.get('target_1'), up=False)} · "
            f"stop-loss {_px(p.get('stop_loss'), up=False)}{tag}" + (f"\n    {esc(live)}" if live else ""))


def _new_tag(symbol: str, first_seen: dict | None, today: date) -> str:
    if first_seen is None:
        return ""
    d = first_seen.get(symbol)
    try:
        return " 🆕" if not d or (today - date.fromisoformat(d)).days <= 0 else ""
    except ValueError:
        return ""


def _pool_line(plan: dict) -> list[str]:
    """One or two lines: what to do with the pool today."""
    bal, st, nx = plan["balance"], plan["status"], plan.get("next")
    if st == "no_ideas":
        return ["No stock passes the filters today. Doing nothing is fine."]
    if st == "buy":
        buy = plan["buy"]
        s = buy["idea"]["symbol"]
        out = [f"✅ <b>BUY TODAY: {esc(s)} × {buy['qty']}</b> at limit {guide.price(buy['limit'])} (≈ {inr(buy['amount'])} of your {inr(bal)} pool, fees ≈ {buy['cost_pct']}%)."]
        top = plan["ideas"][0] if plan["ideas"] else None
        if top is not None and top["symbol"] != s:
            out.append(f"({esc(top['symbol'])} ranks higher but 1 share would cost too much in fees at your pool size.)")
        return out
    if st == "wait_dip":
        return [f"💰 Pool {inr(bal)} · no buy today: picks have run up. Wait for a dip."]
    if st == "too_expensive":
        return [f"💰 Pool {inr(bal)} · no buy today: picks are too big for your monthly limit."]
    # saving
    if not nx:
        return [f"💰 Pool {inr(bal)} · no buy today, keep saving."]
    d = nx["days"]
    when = ("set a daily amount: reply <code>daily 500</code>" if d is None else
            f"about {d} more market day{'' if d == 1 else 's'}" + (" (next month: limit reached)" if nx.get("capped") else "") if d else "almost there")
    return [f"💰 Pool {inr(bal)} · no buy today. Next buy ≈ {inr(nx['amount'])} ({nx['qty']} × {esc(nx['idea']['symbol'])}), {when}.",
            f"(Groww charges ≈ {inr(DP_CHARGE_PER_SELL)} per sale, so tiny buys lose to fees.)"]


def _note(plan: dict | None = None) -> list[str]:
    """The short how-to: stop-loss on Groww, reporting the buy."""
    buy = (plan or {}).get("buy")
    if buy:
        s, q = esc(buy["idea"]["symbol"]), buy["qty"]
        stop = _px(buy["idea"]["plan"]["stop_loss"], up=False)
        return [f"NOTE: after the buy shows in Holdings: your stock → Sell → top-right icon → <b>GTT Order</b> → trigger {stop} = auto stop-loss "
                "(needs TPIN/DDPI verification).",
                f"Then reply <code>bought {s} {q} at {buy['limit']:g}</code> so I track it and tell you when the target is hit. Send <code>guide</code> for full steps."]
    return ["NOTE: after buying: your stock → Sell → top-right icon → <b>GTT Order</b> → trigger = the stop-loss price (auto sell). "
            "Reply <code>bought SYMBOL QTY at PRICE</code> and I track it and say when the target is hit. Send <code>guide</code> for full steps."]


def format_plan(plan: dict, scan: dict, today: date | None = None, first_seen: dict | None = None) -> str:
    """The short daily message: 3 picks (one line each), the pool in one line, a 2-line NOTE.

    plan: pool.plan_today() output.
    """
    today = today or now_ist().date()
    lines = [f"<b>Today's stock picks - {today:%a} {today.day} {today:%b}</b>", _market_short(scan, today), ""]
    for i, b in enumerate(plan["ideas"], 1):
        lines.append(_pick_line(b, i, _new_tag(b["symbol"], first_seen, today)))
    if plan["ideas"]:
        lines.append("")
    lines += _pool_line(plan) + [""] + _note(plan) + ["Not advice. Always use the stop-loss."]
    return "\n".join(lines)


def pool_cost_pct(amount: float) -> float:
    from .analysis import round_trip_cost
    return 100 * round_trip_cost(amount) / amount if amount else 100.0


def format_scan(scan: dict, k: int = 3, today: date | None = None) -> str:
    """Generic daily picks from the cloud job: no portfolio, no pool. Same short layout."""
    today = today or now_ist().date()
    buys = signals.rank_for_today(scan.get("buys", []))[:k]
    lines = [f"<b>Today's stock picks - {today:%a} {today.day} {today:%b}</b>", _market_short(scan, today), ""]
    if not buys:
        lines.append("No strong picks today. Doing nothing is fine.")
    for i, b in enumerate(buys, 1):
        lines.append(_pick_line(b, i))
    lines += ["", *_note(), "General picks, not personalised. Not advice. Always use the stop-loss."]
    return "\n".join(lines)


def format_alerts(alerts: list[dict]) -> str:
    out = ["<b>Sell alerts</b>"]
    for a in alerts:
        out.append(f"{'🔴' if a['level'] == 'high' else '🟠'} <b>{esc(a['name'])}</b>: {esc(a['text'])}")
    return "\n".join(out)
