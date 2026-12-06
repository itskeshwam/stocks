"""Market data access with on-disk caching (free sources only).

* Prices:        Yahoo Finance via yfinance
* Mutual funds:  api.mfapi.in (AMFI NAVs)
* Universe:      NSE Nifty 500 list (bundled fallback)
* News:          Google News RSS + small finance lexicon
"""
from __future__ import annotations
import io
import json
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from datetime import time as time_
from pathlib import Path

import pandas as pd
import requests

from .config import PKG_DIR, cache_dir

UA = {"User-Agent": "Mozilla/5.0 (StockAdvisor local tool)"}
TIMEOUT = 25
BENCH = "^NSEI"


def _fresh(path: Path, max_age_s: float) -> bool:
    return path.exists() and (time.time() - path.stat().st_mtime) < max_age_s


def _safe(sym: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", sym)


# ------------------------------------------------------------------ prices
def to_yahoo(symbol: str) -> str:
    s = symbol.strip().upper()
    if s.startswith("^") or "." in s or s.endswith("=X") or s.endswith("=F"):
        return s
    return s + ".NS"


def _norm_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(-1) if df.columns.nlevels == 2 and "Close" in df.columns.get_level_values(-1) else df.columns.get_level_values(0)
    keep = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in df.columns]
    df = df[keep].dropna(subset=["Close"])
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df[~df.index.duplicated(keep="last")].sort_index()


IST = timezone(timedelta(hours=5, minutes=30))
OPEN_T, CLOSE_T, SETTLED_T = time_(9, 15), time_(15, 30), time_(15, 45)


def now_ist() -> datetime:
    return datetime.now(IST)


def market_open(now: datetime | None = None) -> bool:
    now = now or now_ist()
    return now.weekday() < 5 and OPEN_T <= now.time() < CLOSE_T


def last_settled(now: datetime | None = None) -> datetime:
    """Most recent moment (15:45 IST on a weekday) after which the day's FINAL prices exist."""
    now = now or now_ist()
    d = now.date()
    for _ in range(10):
        t = datetime.combine(d, SETTLED_T, IST)
        if d.weekday() < 5 and t <= now:
            return t
        d -= timedelta(days=1)
    return now - timedelta(days=1)


def price_cache_ok(path: Path, now: datetime | None = None) -> bool:
    """Cache is usable if (market open) it is < 10 min old, or (market closed) it was fetched AFTER the last close.
    This avoids showing a mid-session partial candle as if it were the final close."""
    if not path.exists():
        return False
    now = now or now_ist()
    m = datetime.fromtimestamp(path.stat().st_mtime, IST)
    if market_open(now):
        return (now - m).total_seconds() < 10 * 60
    return m >= last_settled(now)


def drop_partial_bar(df: pd.DataFrame | None, now: datetime | None = None) -> pd.DataFrame | None:
    """Remove today's unfinished daily bar while the Indian market is open.

    Yahoo returns a partial bar for today from the 09:15 open until the day settles. Scoring it would feed a
    tiny volume and an intraday price into signals that were calibrated on COMPLETED days, so the morning scan
    works from the last completed close instead.
    """
    if df is None or df.empty:
        return df
    ist = now if now is not None else datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)  # `now` = India wall-clock time
    if ist.weekday() < 5 and (9, 15) <= (ist.hour, ist.minute) < (15, 45) and pd.Timestamp(df.index[-1]).date() == ist.date():
        return df.iloc[:-1]
    return df


def get_prices(symbols: list[str], period: str = "2y", force: bool = False) -> dict[str, pd.DataFrame]:
    """Return {yahoo_symbol: OHLCV DataFrame}. Missing/failed symbols are simply absent."""
    import yfinance as yf
    out: dict[str, pd.DataFrame] = {}
    todo: list[str] = []
    for s in dict.fromkeys(symbols):
        p = cache_dir() / f"px_{_safe(s)}_{period}.csv"
        if not force and price_cache_ok(p):
            try:
                out[s] = pd.read_csv(p, index_col=0, parse_dates=True)
                continue
            except Exception:
                pass
        todo.append(s)
    for i in range(0, len(todo), 80):
        chunk = todo[i:i + 80]
        raw = None
        for attempt in range(3):
            try:
                raw = yf.download(chunk, period=period, interval="1d", auto_adjust=True, group_by="ticker",
                                  progress=False, threads=True, timeout=30)
                if raw is not None and len(raw):
                    break
            except Exception:
                pass
            time.sleep(1.5 * (attempt + 1))
        if raw is None or raw.empty:
            continue
        for s in chunk:
            try:
                sub = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = _norm_ohlcv(sub)
                if len(df) >= 5:
                    out[s] = df
                    df.to_csv(cache_dir() / f"px_{_safe(s)}_{period}.csv")
            except Exception:
                continue
    # fall back to stale cache when offline
    for s in todo:
        if s not in out:
            p = cache_dir() / f"px_{_safe(s)}_{period}.csv"
            if p.exists():
                try:
                    out[s] = pd.read_csv(p, index_col=0, parse_dates=True)
                except Exception:
                    pass
    return out


def get_benchmark(period: str = "2y") -> pd.Series | None:
    d = get_prices([BENCH], period)
    return d[BENCH]["Close"] if BENCH in d else None


def market_regime(bench: pd.DataFrame | None = None) -> dict:
    """Is the broad market (Nifty 50) in an uptrend?"""
    if bench is None:
        d = get_prices([BENCH], "2y")
        bench = d.get(BENCH)
    if bench is None or len(bench) < 210:
        return {"known": False, "bear": False, "label": "Unknown", "note": "Could not load Nifty 50 data."}
    c = bench["Close"]
    s50, s200 = c.rolling(50).mean().iloc[-1], c.rolling(200).mean().iloc[-1]
    last = float(c.iloc[-1])
    dd = last / float(c.rolling(252, min_periods=100).max().iloc[-1]) - 1
    if last > s200 and s50 > s200:
        label, bear = "Bullish", False
    elif last < s200 and s50 < s200:
        label, bear = "Bearish", True
    else:
        label, bear = "Mixed", False
    note = {"Bullish": "Broad market is in an uptrend: buy signals have better odds.",
            "Bearish": "Broad market is in a downtrend: be selective, use smaller positions.",
            "Mixed": "Market trend is unclear: favour only high-confidence setups."}[label]
    return {"known": True, "label": label, "bear": bear, "nifty": round(last, 1),
            "vs_200dma_pct": round(100 * (last / s200 - 1), 1), "drawdown_from_high_pct": round(100 * dd, 1), "note": note}


# ------------------------------------------------------------------ universe
def load_universe(name: str = "nifty500") -> pd.DataFrame:
    """DataFrame[Company Name, Industry, Symbol, ISIN Code]."""
    cache = cache_dir() / "nifty500list.csv"
    text = None
    if _fresh(cache, 7 * 86400):
        text = cache.read_text(encoding="utf-8", errors="ignore")
    else:
        for url in ("https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
                    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"):
            try:
                r = requests.get(url, headers=UA, timeout=TIMEOUT)
                if r.ok and "Symbol" in r.text[:200]:
                    text = r.text
                    cache.write_text(text, encoding="utf-8")
                    break
            except Exception:
                continue
    if text is None:
        fb = PKG_DIR / "nifty500_fallback.csv"
        text = fb.read_text(encoding="utf-8") if fb.exists() else "Company Name,Industry,Symbol,Series,ISIN Code\n"
    df = pd.read_csv(io.StringIO(text))
    df = df.rename(columns=str.strip)
    return df[["Company Name", "Industry", "Symbol", "ISIN Code"]].dropna(subset=["Symbol"]).reset_index(drop=True)


def find_symbol(query: str) -> list[dict]:
    """Resolve a user typed name/ticker to candidates. Tries the universe, then Yahoo search."""
    q = query.strip()
    if not q:
        return []
    u = load_universe()
    up = q.upper()
    hits = u[(u["Symbol"].str.upper() == up)]
    if hits.empty:
        hits = u[u["Company Name"].str.upper().str.contains(re.escape(up), na=False) | u["Symbol"].str.upper().str.startswith(up)]
    res = [{"symbol": r.Symbol, "name": r._1, "yahoo": r.Symbol + ".NS"} for r in hits.head(8).rename(columns={"Company Name": "_1"}).itertuples()]
    if res:
        return res
    try:
        r = requests.get("https://query2.finance.yahoo.com/v1/finance/search",
                         params={"q": q, "quotesCount": 8, "newsCount": 0}, headers=UA, timeout=TIMEOUT)
        for it in r.json().get("quotes", []):
            sym = it.get("symbol", "")
            if sym.endswith((".NS", ".BO")) or it.get("quoteType") in ("EQUITY", "ETF"):
                res.append({"symbol": sym.split(".")[0], "name": it.get("shortname") or it.get("longname") or sym, "yahoo": sym})
    except Exception:
        pass
    return res[:8]


# ------------------------------------------------------------------ fundamentals
def _num(x):
    try:
        v = float(x)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except Exception:
        return None


def get_fundamentals(yahoo_symbol: str) -> dict | None:
    """Light fundamentals score in [-1, 1] with reasons. None if unavailable (never blocks analysis)."""
    p = cache_dir() / f"fund_{_safe(yahoo_symbol)}.json"
    if _fresh(p, 3 * 86400):
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    try:
        import yfinance as yf
        info = yf.Ticker(yahoo_symbol).info or {}
    except Exception:
        return None
    if not info or info.get("quoteType") not in ("EQUITY", None):
        return None
    res = score_fundamentals(info)
    if res:
        p.write_text(json.dumps(res))
    return res


def score_fundamentals(info: dict) -> dict | None:
    pe, roe = _num(info.get("trailingPE")), _num(info.get("returnOnEquity"))
    de, eg = _num(info.get("debtToEquity")), _num(info.get("earningsGrowth"))
    rg, pm = _num(info.get("revenueGrowth")), _num(info.get("profitMargins"))
    if all(v is None for v in (pe, roe, de, eg, rg, pm)):
        return None
    pos, neg, pts, n = [], [], 0.0, 0
    if roe is not None:
        n += 1
        if roe >= 0.15: pts += 1; pos.append(f"Return on equity {roe*100:.0f}% (efficient business)")
        elif roe < 0.05: pts -= 1; neg.append(f"Low return on equity ({roe*100:.0f}%)")
    if de is not None:
        n += 1
        if de < 60: pts += 0.6; pos.append("Low debt")
        elif de > 200: pts -= 1; neg.append(f"High debt (debt/equity {de:.0f}%)")
    if eg is not None:
        n += 1
        if eg > 0.10: pts += 1; pos.append(f"Earnings growing {eg*100:.0f}% year on year")
        elif eg < -0.10: pts -= 1; neg.append(f"Earnings shrinking {abs(eg)*100:.0f}%")
    if rg is not None:
        n += 1
        if rg > 0.08: pts += 0.6; pos.append(f"Revenue growing {rg*100:.0f}%")
        elif rg < 0: pts -= 0.6; neg.append("Revenue is falling")
    if pm is not None:
        n += 1
        if pm > 0.10: pts += 0.6
        elif pm < 0: pts -= 1; neg.append("Company is loss-making")
    if pe is not None:
        n += 1
        if pe < 0: pts -= 0.5
        elif pe > 80: pts -= 0.7; neg.append(f"Very expensive valuation (P/E {pe:.0f})")
        elif pe < 25: pts += 0.4; pos.append(f"Reasonable valuation (P/E {pe:.0f})")
    score = max(-1.0, min(1.0, pts / max(n, 1)))
    return {"score": round(score, 2), "positives": pos, "negatives": neg, "pe": pe, "roe": roe, "sector": info.get("sector")}


# ------------------------------------------------------------------ news sentiment
POS_WORDS = {"surge", "surges", "rally", "rallies", "jump", "jumps", "soar", "soars", "gain", "gains", "beat", "beats",
             "upgrade", "upgrades", "record", "profit", "growth", "strong", "bullish", "outperform", "buy", "wins",
             "order", "approval", "dividend", "bonus", "expansion", "rise", "rises", "high"}
NEG_WORDS = {"fall", "falls", "plunge", "plunges", "slump", "crash", "drop", "drops", "loss", "losses", "miss", "misses",
             "downgrade", "downgrades", "fraud", "probe", "ban", "penalty", "bearish", "underperform", "sell", "weak",
             "default", "debt", "decline", "declines", "cut", "cuts", "lawsuit", "resigns", "raid", "scam", "low"}


def sentiment_of(titles: list[str]) -> float:
    if not titles:
        return 0.0
    tot = 0.0
    for t in titles:
        w = re.findall(r"[a-z]+", t.lower())
        p = sum(x in POS_WORDS for x in w)
        n = sum(x in NEG_WORDS for x in w)
        if p + n:
            tot += (p - n) / (p + n)
    return max(-1.0, min(1.0, tot / len(titles) * 1.5))


def get_news(query: str, limit: int = 12) -> dict | None:
    p = cache_dir() / f"news_{_safe(query)}.json"
    if _fresh(p, 3 * 3600):
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    try:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": f"{query} stock when:14d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        r = requests.get(url, headers=UA, timeout=TIMEOUT, allow_redirects=True)
        root = ET.fromstring(r.content)  # nosec - Google RSS, small
        titles = [(i.findtext("title") or "").rsplit(" - ", 1)[0] for i in root.iter("item")][:limit]
    except Exception:
        return None
    res = {"score": round(sentiment_of(titles), 2), "count": len(titles), "headlines": titles}
    p.write_text(json.dumps(res))
    return res


# ------------------------------------------------------------------ mutual funds (mfapi.in)
def mf_search(name: str) -> list[dict]:
    try:
        r = requests.get("https://api.mfapi.in/mf/search", params={"q": name}, timeout=TIMEOUT)
        return r.json() if r.ok else []
    except Exception:
        return []


def _tokens(s: str) -> set[str]:
    s = s.lower().replace("fund of fund", "fof").replace("etf fof", "etf fof")
    return set(re.findall(r"[a-z0-9]+", s)) - {"fund", "plan", "option", "the", "of", "and"}


def resolve_mf(scheme_name: str) -> dict | None:
    """Find the AMFI scheme code for a Groww scheme name (prefers Direct + Growth)."""
    p = cache_dir() / f"mfcode_{_safe(scheme_name)}.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    want = _tokens(scheme_name)
    best, best_s = None, 0.0
    queries = [scheme_name, " ".join(scheme_name.split()[:4]), " ".join(scheme_name.split()[:2])]
    seen = {}
    for q in queries:
        for c in mf_search(q):
            seen[c["schemeCode"]] = c["schemeName"]
        if len(seen) > 3:
            pass
    for code, nm in seen.items():
        t = _tokens(nm)
        if "direct" not in t or "growth" not in t or "idcw" in t or "dividend" in t:
            continue
        s = len(want & t) / max(len(want | t), 1)
        if s > best_s:
            best, best_s = {"code": code, "name": nm, "match": round(s, 2)}, s
    if best and best_s >= 0.5:
        p.write_text(json.dumps(best))
        return best
    return None


def mf_nav_history(code: int | str) -> pd.DataFrame | None:
    p = cache_dir() / f"mfnav_{code}.csv"
    if _fresh(p, 6 * 3600):
        try:
            return pd.read_csv(p, index_col=0, parse_dates=True)
        except Exception:
            pass
    try:
        r = requests.get(f"https://api.mfapi.in/mf/{code}", timeout=TIMEOUT)
        data = r.json().get("data", [])
        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["date"], format="%d-%m-%Y")
        df["Close"] = df["nav"].astype(float)
        df = df.set_index("date").sort_index()[["Close"]]
        df.to_csv(p)
        return df
    except Exception:
        if p.exists():
            return pd.read_csv(p, index_col=0, parse_dates=True)
        return None


# ------------------------------------------------------------------ price verification
def _bhav_path(d) -> Path:
    return cache_dir() / f"bhav_{d:%Y%m%d}.csv"


def official_closes(max_back: int = 7) -> dict | None:
    """Latest NSE end-of-day closes {'date': date, 'close': {SYMBOL: price}} from the exchange's own bhavcopy."""
    d = now_ist().date()
    for _ in range(max_back):
        if d.weekday() < 5:
            p = _bhav_path(d)
            text = None
            if p.exists():
                text = p.read_text(encoding="utf-8", errors="ignore")
            else:
                try:
                    r = requests.get(f"https://archives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv",
                                     headers=UA, timeout=TIMEOUT)
                    if r.ok and "CLOSE_PRICE" in r.text[:400]:
                        df = pd.read_csv(io.StringIO(r.text))
                        df.columns = [c.strip() for c in df.columns]
                        df = df[df["SERIES"].astype(str).str.strip() == "EQ"][["SYMBOL", "CLOSE_PRICE"]]
                        text = df.to_csv(index=False)
                        p.write_text(text, encoding="utf-8")
                except Exception:
                    text = None
            if text:
                df = pd.read_csv(io.StringIO(text))
                df["CLOSE_PRICE"] = pd.to_numeric(df["CLOSE_PRICE"], errors="coerce")
                return {"date": d, "close": dict(zip(df["SYMBOL"].str.strip(), df["CLOSE_PRICE"]))}
        d -= timedelta(days=1)
    return None


def verify_price(symbol: str, price: float, price_date, official: dict | None = None) -> dict:
    """Compare our price with NSE's official close for the same day. Never raises."""
    pdate = pd.Timestamp(price_date).date()
    live = market_open() and pdate >= now_ist().date()
    base = {"price": round(float(price), 2), "date": str(pdate), "source": "Yahoo Finance"}
    if live:
        return {**base, "status": "live", "text": f"Live price, delayed up to ~15 min. Last bar is today ({pdate:%d %b}); the official close comes after 3:30 PM."}
    off = official if official is not None else official_closes()
    if not off or symbol not in off["close"]:
        return {**base, "status": "unverified", "text": f"Last close, {pdate:%d %b %Y}. Could not cross-check with NSE (index/ETF/MF or NSE unreachable)."}
    if off["date"] != pdate:
        return {**base, "status": "unverified", "text": f"Last close, {pdate:%d %b %Y} (NSE file is for {off['date']:%d %b})."}
    nse = float(off["close"][symbol])
    diff = 100 * (float(price) / nse - 1)
    if abs(diff) <= 0.3:
        return {**base, "status": "verified", "nse_close": round(nse, 2), "diff_pct": round(diff, 2),
                "text": f"Last close, {pdate:%d %b %Y}. Matches NSE's official close (₹{nse:.2f})."}
    return {**base, "status": "mismatch", "nse_close": round(nse, 2), "diff_pct": round(diff, 2),
            "text": f"WARNING: our price ₹{price:.2f} differs from NSE's official close ₹{nse:.2f} ({diff:+.1f}%). Trust NSE/Groww and refresh."}
