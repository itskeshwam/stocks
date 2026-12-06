# Stock Advisor (private, runs on your computer)

Research tool for Indian stocks and mutual funds. It scans the Nifty 500, scores any stock you type, and reviews **your own Groww portfolio** (what to hold, trim, exit, and where to redirect SIPs). Dashboard works on your phone through a private network.

> **Not investment advice. No tool can guarantee profit.** See "How good is it?" below.

## 1. Install (Windows, once)
1. Download/clone this repo to your PC, double-click **`setup.bat`**.
2. It installs everything, asks for a dashboard password (10+ characters), and optionally sets up Telegram alerts and a daily check.
3. Start the dashboard any time with **`run.bat`** (opens http://localhost:8765).

## 2. Import your Groww data
In Groww: **Profile → Reports** and download these five files, then upload them together on the **Portfolio** tab:
Stocks Holdings statement · Mutual Funds Holdings statement · Stocks Order history · Mutual Funds Order history · Stocks P&L.
Re-import every few weeks. Your name, PAN and phone number inside the files are discarded; nothing is stored in this folder.

## 3. Use it on your phone (private)
The server only listens on `127.0.0.1`. To reach it from your iPhone/Android securely:
1. Install **Tailscale** (free) on the PC *and* the phone, sign in with the same account.
2. `run.bat` publishes the dashboard to your tailnet automatically (`tailscale serve`). Run `tailscale serve status` to see your private `https://<pc-name>.<tailnet>.ts.net` address, open it on the phone and **Add to Home Screen**.
3. It works whenever the PC is on and awake. Never use Tailscale "Funnel" (that makes it public).
> Use your **personal** laptop for this. Work laptops are usually managed by your employer; keep your finances and a VPN off it.

## 4. The 9 AM Telegram message (works with your laptop closed)
A GitHub Actions job (`.github/workflows/morning-briefing.yml`) runs at **9:00 AM IST, Monday-Friday** on GitHub's servers, so it does not depend on your laptop. It sends one message: market mood, your portfolio and anything needing attention, and 1-3 affordable ideas. (GitHub can start scheduled jobs a few minutes late, sometimes up to ~30 min at busy times. If a repo has no activity for 60 days GitHub pauses schedules: press "Run workflow" once to wake it.)
1. Run `setup.bat` → Telegram step (creates the bot and finds your chat id).
2. In GitHub: Settings → Secrets and variables → Actions → New repository secret: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
3. To include **your portfolio** in the message, double-click `export-portfolio.bat` (copies an encrypted-in-transit string to your clipboard) and save it as a third secret named `PORTFOLIO_DATA`. Re-do this whenever you re-import from Groww. It contains holdings only, no name/PAN/phone. **The repo must be Private** and the job never prints portfolio details to its log.
4. Test: Actions tab → "Morning briefing" → Run workflow.
No more messages at "laptop open": the old Windows scheduled task is removed by `setup.bat`. To remove it by hand: `Unregister-ScheduledTask -TaskName StockAdvisorAlerts -Confirm:$false` in PowerShell.

## 5. Security model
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

## 6. Where the prices come from (and how they are checked)
| Data | Source | Check |
|---|---|---|
| Stock prices | Yahoo Finance daily bars | Compared with **NSE's official end-of-day file**. In an audit of 198 random Nifty 500 stocks, closes matched NSE exactly in 198/198 cases. A mismatch >0.3% is flagged in red in the app. |
| Mutual fund NAV | AMFI via mfapi.in | NAVs are published once a day in the evening, so a fund's NAV date is shown. |
| Freshness | Cache is refreshed after each 3:45 PM close, so a mid-session price is never shown as the final close. |  |
Every price shows its date and whether it is "last close" or "live (delayed)". **"Today" (one-day change) and "Total P&L" (since you bought) are different numbers**: a stock can be red today and still be in profit overall, or the reverse. The app now shows both, and for any stock you type in you can add your buy price to see your own profit/loss and exit level.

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
python -m advisor serve | briefing | export-portfolio | scan | alerts | analyze TCS | import file.xlsx ... | backtest | set-password | telegram-setup
python -m pytest        # 63 tests
```

## 9. Tax notes (approximate, verify with a professional)
Equity: short-term (<12 months) 20%, long-term 12.5% above ₹1.25 lakh/yr. Gold/silver fund-of-funds: gains taxed at slab rate if held <24 months. Capital losses offset capital gains and carry forward 8 years if you file on time.
