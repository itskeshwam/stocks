# Stock Advisor (private, runs on your computer)

Research tool for Indian stocks and mutual funds. It scans the Nifty 500, scores any stock you type, and reviews **your own Groww portfolio** (what to hold, trim, exit, and where to redirect SIPs). Dashboard works on your phone through a private network.

> **Not investment advice. No tool can guarantee profit.** See "How good is it?" below.

## Your routine (read this first)
**One time**
1. Put the newest code on your PC: double-click **`update.bat`** (or download https://github.com/itskeshwam/stocks/archive/refs/heads/main.zip, unzip, copy over your folder). It restarts the Telegram bot for you. From then on the bot restarts itself whenever you update.
2. Add the cloud secrets at https://github.com/itskeshwam/stocks/settings/secrets/actions → *New repository secret*: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (and `PORTFOLIO_DATA`, see below). Then open https://github.com/itskeshwam/stocks/actions → **Morning briefing** → *Run workflow* once to test.

**Every day: nothing.** A message arrives at **8:30 AM IST** (Mon-Fri). Any time you want a fresh one, send your bot **`hi`** (or `today`, `send today's`, `update`): about a minute if your PC is on, roughly 15-25 minutes if it is off. It tells you what to do with your holdings and which ideas are still worth buying at the *live* price.

**Every Saturday (2 minutes):** in Groww download the 5 reports (Profile → Reports), then EITHER double-click **`run.bat`** → *Portfolio* tab → *Choose files* → select the 5 reports → *Import*, OR just send the bot **`import`**. It loads them from your Downloads folder and copies the cloud version to your clipboard; paste it into the secret `PORTFOLIO_DATA` when the bot's message tells you to (link included). You never have to open a website: the "dashboard" is optional.

*(The dashboard has **no password** on your own PC (this is the default now: just copy the new files and restart `run.bat`). Phone/network access would still need one. To bring the password back: `.venv\Scripts\python -m advisor no-password --off`. Forgot an old password? Double-click `reset-password.bat`, press `y`, choose a new one.)*

*(Optional dashboard: with the PC on, double-click `run.bat`; it opens http://localhost:8765, a private page that only works on that PC.)*

## 1. Install (Windows, once)
1. Download/clone this repo to your PC, double-click **`setup.bat`** (needs Python 3.11+; get it from python.org and tick "Add python.exe to PATH").
2. It installs everything, then asks a few yes/no questions: dashboard password (10+ characters), Telegram alerts, a daily portfolio check, and a Desktop shortcut. Every step is optional and **setup is safe to re-run**: finished steps are skipped, and a broken environment is rebuilt automatically.
3. Start the dashboard any time with **`run.bat`** or the Desktop shortcut. It opens http://localhost:8765 as soon as the server is ready. (If you run `run.bat` before setup, it starts setup for you.)

## 2. Import your Groww data (weekly)
In Groww: **Profile → Reports** and download these files. Each file only replaces its own part, so importing just 1 and 2 is a valid refresh:
1. **Stocks Holdings statement** and 2. **Mutual Funds Holdings statement**: every week (required)
3. **Stocks Order history** and 4. **Mutual Funds Order history**: when you bought/sold or a SIP ran
5. **Stocks P&L report**: once a month (tax details)

Then either reply **`import`** to your Telegram bot (it takes the newest file of each kind from your Downloads folder; PC must be on), run `python -m advisor import-latest`, or upload them on the dashboard's **Portfolio** tab.
**On Saturday at 10:00 IST (and again Sunday if still not done) the bot sends a reminder listing exactly these files**, unless you refreshed in the last 3 days.
Your name, PAN and phone number inside the files are discarded; nothing is stored in this folder.

## 3. Use it on your phone (private)
The server only listens on `127.0.0.1`. To reach it from your iPhone/Android securely:
1. Install **Tailscale** (free) on the PC *and* the phone, sign in with the same account.
2. `run.bat` publishes the dashboard to your tailnet automatically (`tailscale serve`). Run `tailscale serve status` to see your private `https://<pc-name>.<tailnet>.ts.net` address, open it on the phone and **Add to Home Screen**.
3. It works whenever the PC is on and awake. Never use Tailscale "Funnel" (that makes it public).
> Use your **personal** laptop for this. Work laptops are usually managed by your employer; keep your finances and a VPN off it.

## 4. Telegram alerts
`setup.bat` walks you through creating a bot (@BotFather), checks the token with Telegram, and detects your chat ID automatically (or you can paste the numeric ID yourself). The token is shown as you paste it so you can see it went in; type `skip` to cancel. Re-run just this part any time with `python -m advisor telegram-setup`.
* **Cloud morning message at 8:30 AM IST, Mon-Fri (works with your PC off):** a GitHub Actions job (`morning-briefing.yml`) sends the market mood, your portfolio and anything needing attention, and up to 3 affordable ideas. GitHub can start scheduled jobs a few minutes late. Add repo secrets: Settings → Secrets and variables → Actions → `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and optionally **`PORTFOLIO_DATA`** (double-click `export-portfolio.bat`, then paste the clipboard as the secret value; repeat after each Groww import). It holds holdings only (no name/PAN/phone), so **keep the repo Private**; the job never prints holdings in its log. Cost: roughly 70 of the ~2,000 free private-repo minutes a month.
* **Message the bot "hi" (or `today`, `send`, `send today's`, `update`) at any time to get a fresh update with LIVE prices.** Because the morning message is built on the last close, each idea is re-checked against the live price: *"✅ still inside the buy zone"*, *"⚠️ already 3% above your limit: do not chase it, wait for X-Y or skip"* or *"below the zone, check the news first"*. If your PC and its listener are on you get the reply in about a minute. If the PC is off, `telegram-listener.yml` checks for your message every 15 minutes on weekdays (06:30-19:30 IST) and answers within roughly 15-25 minutes, with your portfolio if `PORTFOLIO_DATA` is set. It never touches other commands: `bought`, `sold`, `import` wait for the PC. Only your own chat is obeyed.
* **One-click start:** double-click **`Stock Advisor - Start.vbs`** on your Desktop (made by `setup.bat`, or `python -m advisor launcher`). Like a keep-awake script it runs hidden: it starts the Telegram listener if needed and sends today's message unless it was already sent. Click it as often as you like, it never sends twice in a day. If you open your PC late (say 12 PM) you do not even need to click: Windows runs the missed 9:20 task as soon as the PC is on, and the listener starts at login.
* **Morning plan** (your PC, 9:20 AM IST on market days; change with `python -m advisor schedule --time 09:20`): sell alerts for your Groww holdings, a review of the stocks you told the bot you bought, your **pool**, today's **3 ideas** and, when the pool is big enough, **one guided buy**. Each idea carries a limit price, the stop-loss (GTT trigger) and a target, all on the NSE ₹0.05 price grid. Ideas you can buy now come before ones that need a dip, and each is tagged "new today" or "on the list for N days".
* **The pool** (default ₹500 per market day, ₹10,000 a month cap; change with `daily 500` / `monthly 10000` in the chat): money saved for one proper purchase. Groww charges about ₹24 on every *sell* plus brokerage, so a ₹500 buy loses ~7% to fees before the price moves, while ₹3,000+ keeps them near 1.5%. The bot tells you exactly what it is waiting for ("2 shares of X ≈ ₹3,400, about 1 more market day") and, on a buy day, sends the full Groww steps: **Stocks → search → Buy → Delivery → Limit price → confirm**, then the stop-loss as a **GTT Order** (top-right icon on the Sell screen) once the shares show in Holdings. Labels come from Groww's own help pages (checked 2026-11-29) and may change: the message says so.
* **Talk to the bot** (needs `python -m advisor listen`, started automatically at logon by `schedule`; otherwise the morning job reads your queued messages): `bought PVRINOX 2 at 1679` (it then tracks your stop-loss and says each morning to keep, raise the stop, take profit or sell), `sold PVRINOX`, `positions`, `pool`, `pool 3000`, `import`, `guide`, `help`. Only your own chat is obeyed.
* **Nothing is sent on weekends or NSE market holidays** (detected from live Nifty data after the 9:15 open). Prices in the morning message are the last completed close, so check the live price is inside the entry zone before buying. Force a send with `--force`; preview without sending with `python -m advisor alerts --force --dry-run`.
* **Dashboard budget** (`python -m advisor budget 50000`) still sizes the dashboard's idea cards; the Telegram plan uses the pool.

## 5. Where the prices come from (and how they are checked)
| Data | Source | Check |
|---|---|---|
| Stock prices | Yahoo Finance daily bars | Compared with **NSE's official end-of-day file**: in an audit of 198 random Nifty 500 stocks the closes matched NSE exactly in 198/198 cases. A mismatch above 0.3% is flagged in red. |
| Mutual fund NAV | AMFI via mfapi.in | NAVs are published once a day in the evening; the NAV date is shown. |
| Freshness | The cache is refreshed after every 3:45 PM close so a mid-session price is never shown as the final close. Live checks use Yahoo's live quote (delayed up to ~15 min). |  |
"Today" (one-day change) and "Total P&L" (since you bought) are different numbers: a stock can be red today and green overall. Both are shown, and on the Check-stock tab you can enter your buy price to see your own profit/loss and exit level.

## 6. Security model
| Layer | What it does |
|---|---|
| Network | Listens on localhost only. Phone access via Tailscale (WireGuard, end-to-end encrypted, HTTPS). No port is opened to the internet. |
| Login | Scrypt-hashed password, 5 tries → 15-minute lockout (plus a global limit), 12-hour sliding sessions, HttpOnly + SameSite=Strict cookie (Secure over HTTPS). |
| Web | Host-header allow-list (blocks DNS rebinding), CSRF header + Origin check, strict Content-Security-Policy (no inline scripts, no CDNs), no framing, `no-store` on API responses, no API docs exposed. |
| Data at rest | Portfolio, settings, tokens stored with **Windows DPAPI** (bound to your Windows login) outside the repo. `.gitignore` blocks `.xlsx`, `.env`, caches. |
| Uploads | `.xlsx` only, 5 MB, zip-bomb and macro checks, cell formulas never evaluated, PII dropped on import. |
| Privacy | Only public market data is fetched (Yahoo Finance, mfapi.in, Google News). Your holdings are never sent anywhere. |
| Repo | Keep the GitHub repo **private**. Workflows use least-privilege permissions. Pinned dependency versions. |

GitHub Pages is *not* used: private Pages needs paid GitHub Enterprise, and a public Pages site would expose your data.

## 7. How good is it? (honest)
The engine was back-tested on 499 Nifty 500 stocks over ~6 years. Using a strict train (≤2022) / validation (2023) / test (2024+) split, only a few signals held up: **12-month momentum, closeness to the 52-week high, trend and relative strength**. RSI, MACD, Bollinger and volume showed no stable edge, so they are shown as context but **not scored**.
* Top-signal stocks (score ≥ 45) were higher after 20 trading days **~53% of the time vs ~51% for all stocks** in the 2024+ test period (avg +1.8% vs +1.2%). That is a small tilt.
* Simulated trades with stops and costs earned about **+0.5% per trade** out of sample.
* Results are flattered by survivorship bias (today's index members only).
* So the realistic value is: avoid weak/falling holdings, limit concentration and losses, size positions sensibly, pick from strong-trend stocks. A friend's 8k profit on one stock is a lucky outcome, not something this tool can promise.
* The *conviction* score is **not** a probability. It rises only when the historical edge of that score bucket was large.

Re-run the study any time: `.venv\Scripts\python -m advisor backtest`.

## 8. Commands
```
python -m advisor setup | briefing [--live] | export-portfolio | serve [--port N] [--no-browser] | scan [--notify] | alerts [--no-ideas] [--force] [--dry-run] | remind [--force] [--dry-run] | listen | start | launcher | import-latest | schedule [--time HH:MM | --remove] | budget [amount] | analyze TCS | import file.xlsx ... | backtest | set-password | telegram-setup
python -m pytest        # 163 tests (needs: pip install -r requirements-dev.txt)
```
Troubleshooting: scheduled-alert errors are written to `%LOCALAPPDATA%\StockAdvisor\alerts.log`; a failed package install is saved to `setup.log`.
```text
```

## 9. Tax notes (approximate, verify with a professional)
Equity: short-term (<12 months) 20%, long-term 12.5% above ₹1.25 lakh/yr. Gold/silver fund-of-funds: gains taxed at slab rate if held <24 months. Capital losses offset capital gains and carry forward 8 years if you file on time.
