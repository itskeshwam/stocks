"""Beginner step-by-step texts for the Groww app (Telegram HTML), and the weekend portfolio-refresh reminder.

The Groww wording here was researched on 2026-11-29 from Groww's own help pages and blog posts. Groww has no official
tap-by-tap page and changes its screens often, so every guide ends with a "match by meaning" note. Verified facts:
* stocks are bought with Buy -> Delivery (Intraday and MTF are different products: avoid them);
* a standing stop-loss on shares you hold is a GTT Order (valid 1 year), opened from the icon at the TOP-RIGHT of the sell screen;
* a sell GTT only runs if your holdings are verified (TPIN) on the trigger day, unless DDPI is active;
* "Invest now / One time" exists for mutual funds, not for stocks.
"""
from __future__ import annotations
import html
from datetime import date

from .config import DP_CHARGE_PER_SELL

UI_NOTE = ("<i>Groww changes its screens often. If a button is named a little differently, pick the closest match. "
           "If you are not sure what a screen is asking, stop and ask me instead of guessing.</i>")


def _e(x) -> str:
    return html.escape(str(x))


def _inr(x) -> str:
    try:
        return f"₹{float(x):,.0f}"
    except (TypeError, ValueError):
        return "?"


def _price(x) -> str:
    try:
        return f"₹{float(x):,.2f}".replace(".00", "")
    except (TypeError, ValueError):
        return "?"


inr, price = _inr, _price   # public names for other modules

TICK = 0.05   # NSE share prices move in steps of Rs 0.05: an order at any other price is rejected


def tick(x: float, up: bool) -> float:
    """Round an order price to the NSE tick: UP for a buy limit (so it still fills), DOWN for a stop-loss trigger or sell target."""
    n = round(float(x) / TICK, 6)
    n = -(-n // 1) if up else n // 1
    return round(n * TICK, 2)


def buy_steps(symbol: str | None, qty: int | None, limit: float | None, amount: float | None) -> list[str]:
    """Steps to buy one stock. With symbol=None the text is generic (the numbers come from the bot's message)."""
    s = _e(symbol) if symbol else "the stock"
    q = f"<b>{qty}</b>" if qty else "the quantity in my message"
    lim = f"<b>{_price(limit)}</b>" if limit else "the limit price in my message"
    amt = f"about <b>{_inr(amount)}</b>" if amount else "qty × price"
    ex = f"bought {_e(symbol)} {qty} at {limit:g}" if symbol and qty and limit else "bought SYMBOL QTY at PRICE"
    return [
        f"<b>📲 How to buy {s} on Groww (follow these taps)</b>",
        f"1. Open Groww → <b>Stocks</b> → search <b>{s if symbol else 'the stock'}</b> → open the stock page.",
        "2. Tap <b>Buy</b>.",
        "3. Make sure <b>Delivery</b> is selected. Not Intraday, not MTF (that one borrows money and charges interest).",
        f"4. Quantity: {q} (whole shares only).",
        f"5. Order type <b>Limit</b>, price {lim}. That is the most you will pay: if the market opens higher, "
        "the order just waits instead of overpaying.",
        f"6. Check the amount ({amt}) is in your Groww balance. Add money first if not. "
        "Keep the money in your Groww balance rather than paying each order through a UPI mandate, which can carry higher brokerage.",
        "7. Confirm with the Buy button.",
        "8. Check <b>Stocks → Orders</b>: it should say Executed. The shares show in your Holdings once settled, often by the next trading day.",
        f"9. Reply to me here: <code>{ex}</code> (use the price you actually paid) so I can watch your stop-loss.",
    ]


def stoploss_steps(symbol: str | None, qty: int | None, stop: float | None) -> list[str]:
    s = _e(symbol) if symbol else "your stock"
    q = f"<b>{qty}</b>" if qty else "the number of shares you hold"
    trig = f"<b>{_price(tick(stop, up=False))}</b>" if stop else "the stop-loss price from my message"
    return [
        f"<b>🛑 Stop-loss for {s}: set it AFTER the shares appear in Holdings</b>",
        f"1. Open <b>{s}</b> (from Holdings or search) → <b>Sell</b>, with <b>Delivery</b> selected.",
        "2. Tap the icon at the <b>top-right</b> of that screen → <b>GTT Order</b>.",
        f"3. Quantity {q}. Trigger price {trig}. Leave the limit price empty: it then sells at market when the trigger is hit.",
        "4. Confirm. It stays active for 1 year. To see, change or cancel it: <b>Stocks → Orders → GTT Orders</b>.",
        "⚠️ A sell order only runs if Groww has verified your holdings: tap <b>Verify Holdings</b> on the Groww home screen "
        "(<i>Verify using TPIN &amp; OTP</i>) on days it asks, or activate <b>DDPI</b> once (Profile → Account Details → Sell authorization) "
        "so you never need to. Without one of these your stop-loss will not sell.",
        "⚠️ A stock split, bonus or dividend cancels a GTT: set it again afterwards. In a sharp gap-down the sale can happen below your trigger price.",
    ]


def ticket(b: dict, qty: int | None = None, limit: float | None = None) -> str:
    """One-line order ticket for an idea that is NOT being bought today."""
    p = b.get("plan", {})
    z = p.get("entry_zone") or [p.get("price"), p.get("price")]
    lim = limit if limit is not None else tick(z[1], up=True)
    q = f"Qty {qty} · " if qty else ""
    return (f"<b>{_e(b['symbol'])}</b> ({_e(b.get('name') or b['symbol'])}): {q}Limit {_price(lim)} · "
            f"Stop-loss (GTT trigger) {_price(tick(p['stop_loss'], up=False))} · Target {_price(tick(p['target_1'], up=False))}")


def generic_guide() -> str:
    """The /guide reply: the same steps with placeholders."""
    return "\n".join(buy_steps(None, None, None, None) + [""] + stoploss_steps(None, None, None) + ["", UI_NOTE])


def fee_note(amount: float) -> str:
    return (f"Groww takes about {_inr(DP_CHARGE_PER_SELL)} every time you SELL a stock (plus a few rupees of brokerage), "
            f"whatever the size: that is why one bigger buy beats many tiny ones.")


# ---------------------------------------------------------------- weekend refresh reminder
FILES = [
    ("stock_holdings", "Stocks → Holdings Statement", "Stocks_Holdings_Statement_...", "REQUIRED every week"),
    ("mf_holdings", "Mutual Funds → Holdings Statement", "Mutual_Funds_<id>_<dates>", "REQUIRED every week"),
    ("stock_orders", "Stocks → Order History (01-04-2020 to today)", "Stocks_Order_History_...", "if you bought or sold this week"),
    ("mf_orders", "Mutual Funds → Order History (01-04-2019 to today)", "Mutual_Funds_Order_History_...", "if a SIP or purchase ran this week"),
    ("stock_pnl", "Stocks → P&amp;L Report (01-04-2019 to today)", "Stocks_PnL_Report_...", "once a month (tax details)"),
]


def _days_ago(iso: str | None, today: date) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return "never"
    n = (today - d).days
    return f"{d:%d %b} ({'today' if n == 0 else f'{n} day' + ('' if n == 1 else 's') + ' ago'})"


def weekend_reminder(pf: dict | None, today: date, second: bool = False) -> str:
    src = (pf or {}).get("sources", {}) if pf else {}
    out = [f"<b>📅 {'Reminder: ' if second else ''}Weekend portfolio refresh (about 2 minutes)</b>",
           "So I can check your real holdings, update your stop-losses and catch SELL signals, I need your latest Groww reports.", "",
           "<b>In the Groww app:</b> profile icon (top-right) → <b>Reports</b>, then download:"]
    for n, (kind, label, fname, when) in enumerate(FILES, 1):
        out.append(f"{n}. <b>{label}</b> — {when}")
        out.append(f"    file name starts with <code>{html.escape(fname)}</code> · last imported: {_days_ago(src.get(kind), today)}")
    out += ["", "<b>Then give them to me. Pick ONE way:</b>",
            "• <b>Easiest:</b> leave the files in your Downloads folder and reply here with <code>import</code>. I pick the newest file of each kind "
            "(your PC must be on).",
            "• Or open the dashboard (Desktop shortcut or run.bat) → <b>Portfolio</b> tab → upload the files.",
            "", "Files stay on your PC. Your name, PAN and phone number are removed while importing. Importing only files 1 and 2 is fine.",
            "", UI_NOTE]
    return "\n".join(out)


def stale_note(pf: dict | None, today: date, limit_days: int = 9) -> str:
    """A one-line nudge for the daily message when the Groww data has not been refreshed for a while."""
    from .portfolio import data_age_days
    n = data_age_days(pf, today)
    if n is None:
        return ""
    return f"🗓 Your Groww data is {n} days old: refresh it this weekend (I will send the steps)." if n > limit_days else ""


def help_text() -> str:
    return "\n".join([
        "<b>What you can tell me</b>",
        "<code>bought SYMBOL QTY at PRICE</code>: I track it and watch your stop-loss (example: <code>bought PVRINOX 2 at 1679</code>)",
        "<code>sold SYMBOL [QTY] [at PRICE]</code>: stop tracking it (example: <code>sold PVRINOX at 1750</code>)",
        "<code>positions</code>: what I am tracking and where your stop-loss should be",
        "<code>pool</code>: money saved for the next buy. <code>pool 3000</code> sets it. <code>daily 500</code> and <code>monthly 10000</code> change the plan",
        "<code>import</code>: load the newest Groww reports from your Downloads folder",
        "<code>guide</code>: the step-by-step Groww buying and stop-loss guide",
    ])
