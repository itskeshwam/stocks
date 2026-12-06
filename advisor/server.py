"""FastAPI app: private dashboard + JSON API. Binds to localhost; see security.py."""
from __future__ import annotations
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import analysis, lookup as lk, notify, portfolio as pfm, scanner, security, vault
from .config import DEFAULT_SETTINGS, PKG_DIR, data_dir
from .scanner import _clean

WEB = PKG_DIR / "web"
COOKIE = "sa_session"
guard = security.Guard()
app = FastAPI(title="Stock Advisor", docs_url=None, redoc_url=None, openapi_url=None)

_state = {"scan": {"running": False, "progress": 0.0, "error": None, "started": None}, "pf_cache": None}
_lock = threading.Lock()


# ------------------------------------------------------------------ settings
def settings_path() -> Path:
    return data_dir() / "settings.sav"


def get_settings() -> dict:
    return {**DEFAULT_SETTINGS, **(vault.read_json(settings_path(), {}) or {})}


class SettingsIn(BaseModel):
    capital: float = Field(0, ge=0, le=1e9)
    risk_per_trade_pct: float = Field(1.0, gt=0, le=5)
    max_position_pct: float = Field(15.0, gt=0, le=100)
    max_precious_metals_pct: float = Field(15.0, ge=0, le=100)
    min_daily_turnover_cr: float = Field(2.0, ge=0, le=1000)


class LoginIn(BaseModel):
    password: str = Field(..., max_length=200)


def J(obj, status=200) -> JSONResponse:
    return JSONResponse(_clean(obj), status_code=status, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ middleware
@app.middleware("http")
async def hardening(request: Request, call_next):
    host = request.headers.get("host")
    if not security.host_allowed(host):
        return Response("Bad host", status_code=400)
    path = request.url.path
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get(security.CSRF_HEADER) != security.CSRF_VALUE or not security.origin_ok(request.headers.get("origin"), host):
            return JSONResponse({"error": "Blocked (CSRF check)"}, status_code=403)
    if path.startswith("/api/") and path not in ("/api/login", "/api/health"):
        local_ok = security.local_open() and security.is_local_request(request.client.host if request.client else None, request.headers)
        if not local_ok and not guard.valid(request.cookies.get(COOKIE)):
            return JSONResponse({"error": "Not signed in"}, status_code=401, headers={"Cache-Control": "no-store"})
    resp = await call_next(request)
    for k, v in security.SECURITY_HEADERS.items():
        resp.headers[k] = v
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    local = request.client and request.client.host in ("127.0.0.1", "::1")
    return bool(local and request.headers.get("x-forwarded-proto") == "https")


# ------------------------------------------------------------------ auth
@app.get("/api/health")
def health():
    return {"ok": True, "password_set": security.password_is_set()}


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    if not security.password_is_set():
        return J({"error": "No password set yet. Run setup.bat (or: python -m advisor set-password)."}, 400)
    ip = request.client.host if request.client else "?"
    wait = guard.locked(ip)
    if wait:
        return J({"error": f"Too many attempts. Try again in {wait // 60 + 1} min."}, 429)
    tok = guard.login(ip, body.password)
    if not tok:
        return J({"error": "Wrong password."}, 401)
    resp = J({"ok": True})
    resp.set_cookie(COOKIE, tok, httponly=True, samesite="strict", secure=_is_https(request), max_age=security.SESSION_TTL, path="/")
    return resp


@app.post("/api/logout")
def logout(request: Request):
    guard.logout(request.cookies.get(COOKIE))
    resp = J({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/api/me")
def me():
    return J({"ok": True})


# ------------------------------------------------------------------ data endpoints
@app.get("/api/lookup")
def api_lookup(q: str = "", price: float | None = None, qty: float | None = None):
    q2 = security.clean_query(q)
    if not q2:
        return J({"ok": False, "error": "Enter a stock name or NSE ticker (letters and numbers only)."}, 400)
    pf = pfm.load()
    if price is not None and not (0 < price < 1e7):
        return J({"ok": False, "error": "Buy price must be a positive number."}, 400)
    if qty is not None and not (0 < qty < 1e8):
        return J({"ok": False, "error": "Quantity must be a positive number."}, 400)
    return J(lk.lookup(q2, get_settings(), pf if pf.get("stocks") or pf.get("mfs") else None, price, qty))


@app.get("/api/scan")
def api_scan():
    s = scanner.load_scan()
    return J({"scan": s, "status": _state["scan"], "age_hours": scanner.scan_age_hours()})


def _scan_job():
    st = _state["scan"]
    try:
        scanner.run_scan(get_settings(), progress=lambda p: st.update(progress=round(p, 2)))
    except Exception as e:  # keep message generic
        st["error"] = f"Scan failed ({type(e).__name__}). Check your internet connection."
    finally:
        st["running"] = False
        st["progress"] = 1.0


@app.post("/api/scan/run")
def api_scan_run():
    with _lock:
        st = _state["scan"]
        if st["running"]:
            return J({"status": st})
        st.update(running=True, progress=0.0, error=None, started=time.time())
    threading.Thread(target=_scan_job, daemon=True).start()
    return J({"status": _state["scan"]})


@app.get("/api/portfolio")
def api_portfolio(refresh: int = 0):
    pf = pfm.load()
    summ = pfm.summary(pf)
    if not summ["has_data"]:
        return J({"summary": summ, "analysis": None})
    key = pf.get("updated")
    c = _state["pf_cache"]
    if not refresh and c and c["key"] == key and time.time() - c["t"] < 600:
        return J({"summary": summ, "analysis": c["data"]})
    res = analysis.analyze_portfolio(pf, get_settings(), scanner.load_scan())
    _state["pf_cache"] = {"key": key, "t": time.time(), "data": res}
    return J({"summary": summ, "analysis": res})


@app.post("/api/portfolio/upload")
async def api_upload(files: list[UploadFile] = File(...)):
    if len(files) > 8:
        raise HTTPException(400, "Too many files.")
    batch = []
    for f in files:
        content = await f.read(pfm.MAX_FILE_BYTES + 1)
        batch.append((f.filename or "file.xlsx", content))
    res = pfm.import_files(batch)
    _state["pf_cache"] = None
    return J({"imported": res["imported"], "errors": res["errors"], "summary": pfm.summary(res["portfolio"])})


@app.post("/api/portfolio/clear")
def api_clear():
    p = pfm.portfolio_path()
    if p.exists():
        p.unlink()
    _state["pf_cache"] = None
    return J({"ok": True})


@app.get("/api/settings")
def api_get_settings():
    s = get_settings()
    s["telegram_configured"] = notify.configured()
    return J(s)


@app.post("/api/settings")
def api_set_settings(body: SettingsIn):
    s = {**get_settings(), **body.model_dump()}
    vault.write_json(settings_path(), s)
    _state["pf_cache"] = None
    return J({"ok": True})


@app.post("/api/notify/test")
def api_notify_test():
    ok = notify.send("✅ Stock Advisor test message. Alerts are working.")
    return J({"ok": ok, "error": None if ok else "Telegram is not configured or unreachable."})


@app.get("/api/backtest")
def api_backtest():
    p = PKG_DIR / "backtest_report.json"
    import json
    rep = json.loads(p.read_text()) if p.exists() else None
    cal = PKG_DIR / "calibration.json"
    return J({"report": rep, "calibration": json.loads(cal.read_text()) if cal.exists() else None})


# ------------------------------------------------------------------ static
@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str):
    allowed = {"app.js": "text/javascript", "style.css": "text/css", "icon.svg": "image/svg+xml", "manifest.webmanifest": "application/manifest+json"}
    if name not in allowed:
        raise HTTPException(404)
    return FileResponse(WEB / name, media_type=allowed[name], headers={"Cache-Control": "no-cache"})
