"""Authentication & request hardening for the local dashboard.

Threat model: the server listens on 127.0.0.1 only. Phone access goes through Tailscale (private
WireGuard network, HTTPS via `tailscale serve`). On top of that the app has its own password,
rate limiting, CSRF + Host checks and strict headers, so a mistake in the network layer is not fatal.
"""
from __future__ import annotations
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import threading
import time

from . import vault
from .config import data_dir

MIN_PASSWORD_LEN = 10
SESSION_TTL = 12 * 3600
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
GLOBAL_MAX_FAILS = 20
GLOBAL_LOCK_SECONDS = 5 * 60
SCRYPT = dict(n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "StockAdvisor"


def _auth_path():
    return data_dir() / "auth.sav"


def password_is_set() -> bool:
    return _auth_path().exists()


def set_password(pw: str) -> None:
    if len(pw) < MIN_PASSWORD_LEN:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    if pw.lower() in {"password123", "1234567890", "qwertyuiop"} or len(set(pw)) < 4:
        raise ValueError("That password is too easy to guess.")
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, **SCRYPT)
    vault.write_json(_auth_path(), {"salt": salt.hex(), "hash": h.hex(), "v": 1})


def verify_password(pw: str) -> bool:
    rec = vault.read_json(_auth_path(), None)
    if not rec:
        return False
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(rec["salt"]), **SCRYPT)
    return hmac.compare_digest(h.hex(), rec["hash"])


class Guard:
    """In-memory login throttling + server-side sessions."""

    def __init__(self):
        self.lock = threading.Lock()
        self.fails: dict[str, list[float]] = {}
        self.global_fails: list[float] = []
        self.sessions: dict[str, float] = {}

    def _prune(self, now: float):
        for k in list(self.fails):
            self.fails[k] = [t for t in self.fails[k] if now - t < LOCK_SECONDS]
            if not self.fails[k]:
                del self.fails[k]
        self.global_fails = [t for t in self.global_fails if now - t < GLOBAL_LOCK_SECONDS]
        for k, exp in list(self.sessions.items()):
            if exp < now:
                del self.sessions[k]

    def locked(self, ip: str) -> int:
        now = time.time()
        with self.lock:
            self._prune(now)
            if len(self.fails.get(ip, [])) >= MAX_FAILS:
                return int(LOCK_SECONDS - (now - self.fails[ip][0]))
            if len(self.global_fails) >= GLOBAL_MAX_FAILS:
                return int(GLOBAL_LOCK_SECONDS - (now - self.global_fails[0]))
        return 0

    def record_fail(self, ip: str):
        now = time.time()
        with self.lock:
            self.fails.setdefault(ip, []).append(now)
            self.global_fails.append(now)

    def login(self, ip: str, pw: str) -> str | None:
        if self.locked(ip):
            return None
        ok = verify_password(pw)  # always run the KDF (constant-ish time)
        if not ok:
            self.record_fail(ip)
            return None
        tok = secrets.token_urlsafe(32)
        with self.lock:
            self.fails.pop(ip, None)
            self.sessions[tok] = time.time() + SESSION_TTL
        return tok

    def valid(self, tok: str | None) -> bool:
        if not tok:
            return False
        now = time.time()
        with self.lock:
            exp = self.sessions.get(tok)
            if exp and exp > now:
                self.sessions[tok] = now + SESSION_TTL  # sliding window
                return True
            self.sessions.pop(tok, None)
        return False

    def logout(self, tok: str | None):
        with self.lock:
            self.sessions.pop(tok or "", None)


# ---------------------------------------------------------------- request checks
def host_allowed(host_header: str | None, extra: list[str] | None = None) -> bool:
    """Blocks DNS-rebinding: only localhost, Tailscale names/IPs and explicitly allowed hosts."""
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host[1:host.find("]")]
    else:
        host = host.split(":")[0]
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        if ip in ipaddress.ip_network("100.64.0.0/10"):  # Tailscale CGNAT range
            return True
    except ValueError:
        pass
    allowed = [h.lower() for h in (extra or [])] + [h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    return host in allowed


def origin_ok(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True  # same-origin fetches from some browsers omit it; SameSite + custom header still apply
    m = re.match(r"^https?://([^/]+)$", origin.strip().lower())
    return bool(m and host and m.group(1) == host.strip().lower())


SYMBOL_RE = re.compile(r"^[A-Za-z0-9&._^= -]{1,40}$")


def clean_query(q: str | None) -> str | None:
    if q is None:
        return None
    q = q.strip()
    return q if SYMBOL_RE.match(q) else None


SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


# ---------------------------------------------------------------- "this PC only" mode (no login for the local browser)
def _require_flag():
    return data_dir() / "require_login.flag"


def local_open() -> bool:
    """True (the default): a browser on THIS computer needs no password. Create the flag file (no-password --off) to require one."""
    return not _require_flag().exists()


def set_local_open(on: bool) -> None:
    f = _require_flag()
    if on:
        if f.exists():
            f.unlink()
    else:
        f.write_text("1")


_FORWARD_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "tailscale-user-login")


def is_local_request(client_host: str | None, headers) -> bool:
    """True only for a browser on THIS computer talking directly to localhost.

    Anything that came through a proxy (Tailscale, a tunnel), from another device, or with a non-localhost Host header
    is NOT local and still needs the password.
    """
    if client_host not in ("127.0.0.1", "::1"):
        return False
    if any(h in headers for h in _FORWARD_HEADERS):
        return False
    host = (headers.get("host") or "").strip().lower()
    host = host[1:host.find("]")] if host.startswith("[") else host.split(":")[0]
    return host in ("localhost", "127.0.0.1", "::1")
