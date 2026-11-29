"""Paths and settings. All personal data lives OUTSIDE the repo, in the user's profile."""
from __future__ import annotations
import os
from pathlib import Path

APP_NAME = "StockAdvisor"
PKG_DIR = Path(__file__).resolve().parent


def data_dir() -> Path:
    env = os.environ.get("STOCK_ADVISOR_HOME")
    if env:
        p = Path(env)
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(base) / APP_NAME
    else:
        p = Path.home() / ".stock_advisor"
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def cache_dir() -> Path:
    p = data_dir() / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


DEFAULT_SETTINGS = {
    "capital": 0,                # extra cash you plan to invest (INR); portfolio value is added automatically
    "risk_per_trade_pct": 1.0,   # % of total capital risked per new trade
    "max_position_pct": 15.0,    # max % of portfolio in one stock
    "max_precious_metals_pct": 15.0,  # gold+silver cap
    "min_confidence_to_alert": 60,
    "scan_universe": "nifty500",
    "min_daily_turnover_cr": 2.0,  # liquidity filter for ideas (INR crore / day)
    "telegram_enabled": False,
    "daily_budget": 500,         # INR you set aside each market day for stock buys (the "pool" grows by this)
    "monthly_cap": 10000,        # INR: the pool never takes in more than this per calendar month
    "max_cost_pct": 1.5,         # don't suggest a buy where broker/tax charges for buy+sell exceed this % of the amount
}

# Groww equity DELIVERY charges (INR), per groww.in/pricing as checked on 2026-11-29. Re-check them now and then: brokers change fees.
BROKERAGE_CAP = 20.0          # brokerage per executed order: the lower of Rs 20 or 0.1% of the order value...
BROKERAGE_PCT = 0.001
BROKERAGE_MIN = 5.0           # ...but never less than Rs 5
DP_BASE = 20.0                # depository charge on every SELL (Rs 3.50 depository + Rs 16.50 Groww), before GST
GST = 0.18                    # on brokerage, DP, exchange and SEBI charges
DP_CHARGE_PER_SELL = DP_BASE * (1 + GST)   # = Rs 23.60 per sell
STT_PCT = 0.001               # securities transaction tax, buy AND sell
EXCHANGE_PCT = 0.0000307      # NSE transaction charge, both sides
SEBI_PCT = 0.000001           # both sides
STAMP_PCT = 0.00015           # stamp duty, buy side only
