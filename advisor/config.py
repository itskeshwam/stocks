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
}

# Approximate Groww-style delivery costs (INR). Used only to show cost drag on tiny positions.
BROKERAGE_CAP = 20.0
BROKERAGE_PCT = 0.001
DP_CHARGE_PER_SELL = 16.0
STT_PCT = 0.001
OTHER_PCT = 0.0003
