import pytest
from fastapi.testclient import TestClient
from advisor import security, server
from tests import fixtures as fx

CSRF = {"X-Requested-With": "StockAdvisor"}
PW = "correct-horse-battery"


@pytest.fixture
def client(monkeypatch):
    security.set_password(PW)
    monkeypatch.setattr(server, "guard", security.Guard())
    return TestClient(server.app, base_url="http://localhost")


def login(c, pw=PW, ip=None):
    return c.post("/api/login", json={"password": pw}, headers=CSRF)


def test_password_policy_and_hash_not_plaintext(home):
    with pytest.raises(ValueError): security.set_password("short")
    with pytest.raises(ValueError): security.set_password("aaaaaaaaaaaa")
    security.set_password(PW)
    assert PW.encode() not in b"".join(p.read_bytes() for p in home.rglob("*") if p.is_file())
    assert security.verify_password(PW) and not security.verify_password("nope")


def test_api_requires_auth(client):
    for path in ["/api/me", "/api/scan", "/api/portfolio", "/api/settings", "/api/lookup?q=TCS", "/api/backtest"]:
        assert client.get(path).status_code == 401, path
    assert client.post("/api/portfolio/clear", headers=CSRF).status_code == 401
    assert client.post("/api/scan/run", headers=CSRF).status_code == 401


def test_login_cookie_flags_and_access(client):
    r = login(client)
    assert r.status_code == 200
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=strict" in sc
    assert client.get("/api/me").status_code == 200
    client.post("/api/logout", headers=CSRF)
    assert client.get("/api/me").status_code == 401


def test_wrong_password_and_lockout(client):
    for _ in range(security.MAX_FAILS):
        assert login(client, "bad-password-1").status_code == 401
    r = login(client, PW)  # correct password but locked out
    assert r.status_code == 429
    assert client.get("/api/me").status_code == 401


def test_csrf_and_origin_checks(client):
    assert client.post("/api/login", json={"password": PW}).status_code == 403  # no header
    r = client.post("/api/login", json={"password": PW}, headers={**CSRF, "Origin": "http://evil.com"})
    assert r.status_code == 403


def test_host_header_rebinding_blocked(client):
    assert client.get("/", headers={"Host": "evil.example.com"}).status_code == 400
    assert client.get("/api/health", headers={"Host": "attacker.com:8765"}).status_code == 400
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "my-pc.tail1234.ts.net"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "100.101.102.103:8765"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "8.8.8.8"}).status_code == 400


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "no-store" in client.get("/api/health").headers["cache-control"]


def test_static_allowlist_no_traversal(client):
    for p in ["/static/../security.py", "/static/..%2fsecurity.py", "/static/%2e%2e/config.py", "/static/app.py", "/static/portfolio.sav"]:
        assert client.get(p).status_code in (404, 400, 422), p
    assert client.get("/static/app.js").status_code == 200
    assert "innerHTML" not in client.get("/static/app.js").text.replace("never innerHTML", "")


def test_input_validation(client):
    login(client)
    for bad in ["<script>", "a;b", "../../etc/passwd", "x" * 60, ""]:
        assert client.get("/api/lookup", params={"q": bad}).status_code == 400, bad
    assert client.post("/api/settings", json={"capital": -5}, headers=CSRF).status_code == 422
    assert client.post("/api/settings", json={"risk_per_trade_pct": 50}, headers=CSRF).status_code == 422


def test_upload_flow_and_limits(client):
    login(client)
    files = [("files", (f"{k}.xlsx", fn(), "application/octet-stream")) for k, fn in fx.ALL.items()]
    r = client.post("/api/portfolio/upload", files=files, headers=CSRF)
    assert r.status_code == 200 and len(r.json()["imported"]) == 5 and r.json()["summary"]["has_data"]
    r = client.post("/api/portfolio/upload", files=[("files", ("evil.xlsx", b"not a zip", "x"))], headers=CSRF)
    assert r.json()["errors"] and not r.json()["imported"]
    many = [("files", (f"{i}.xlsx", b"x", "x")) for i in range(12)]
    assert client.post("/api/portfolio/upload", files=many, headers=CSRF).status_code == 400
    assert client.post("/api/portfolio/clear", headers=CSRF).status_code == 200
    assert client.get("/api/portfolio").json()["analysis"] is None


def test_docs_and_openapi_disabled(client):
    for p in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(p).status_code == 404


def test_login_when_no_password_set(home, monkeypatch):
    monkeypatch.setattr(server, "guard", security.Guard())
    c = TestClient(server.app, base_url="http://localhost")
    assert c.post("/api/login", json={"password": "x" * 12}, headers=CSRF).status_code == 400


def test_session_expiry_and_prune():
    g = security.Guard()
    security.set_password(PW)
    tok = g.login("1.1.1.1", PW)
    assert g.valid(tok)
    g.sessions[tok] = 0
    assert not g.valid(tok) and not g.valid(None) and not g.valid("garbage")


# ---------------------------------------------------------------- "this PC only" mode
@pytest.fixture
def local_client(monkeypatch):
    monkeypatch.setattr(server, "guard", security.Guard())
    return lambda: TestClient(server.app, base_url="http://localhost", client=("127.0.0.1", 5000))


def test_this_pc_needs_no_password_by_default(local_client):
    c = local_client()
    assert c.get("/api/me").status_code == 200 and c.get("/api/portfolio").status_code == 200
    assert security.local_open()


def test_require_login_switch_brings_the_password_back(local_client):
    security.set_local_open(False)                     # python -m advisor no-password --off
    assert not security.local_open()
    assert local_client().get("/api/me").status_code == 401
    security.set_local_open(True)
    assert local_client().get("/api/me").status_code == 200


def test_local_mode_lets_this_pc_in_without_password(local_client):
    security.set_local_open(True)
    c = local_client()
    assert c.get("/api/me").status_code == 200
    assert c.get("/api/portfolio").status_code == 200
    # state-changing calls still need the CSRF header
    assert c.post("/api/portfolio/clear").status_code == 403
    assert c.post("/api/portfolio/clear", headers=CSRF).status_code == 200
    security.set_local_open(False)
    assert local_client().get("/api/me").status_code == 401


def test_local_mode_never_applies_to_other_devices_or_proxies(local_client):
    security.set_local_open(True)
    assert local_client().get("/api/me", headers={"X-Forwarded-For": "100.64.1.2"}).status_code == 401        # came through a proxy
    assert local_client().get("/api/me", headers={"Tailscale-User-Login": "x@y"}).status_code == 401
    assert local_client().get("/api/me", headers={"Host": "pc.tail123.ts.net"}).status_code == 401              # not the localhost address
    assert local_client().get("/api/me", headers={"Host": "evil.com"}).status_code == 400                       # rebinding still blocked
    other = TestClient(server.app, base_url="http://localhost", client=("192.168.1.50", 5000))                 # another device on the Wi-Fi
    assert other.get("/api/me").status_code == 401


def test_is_local_request_rules():
    h = lambda **k: {key.replace("_", "-"): v for key, v in k.items()}
    assert security.is_local_request("127.0.0.1", {"host": "localhost:8765"})
    assert security.is_local_request("::1", {"host": "[::1]:8765"})
    assert not security.is_local_request("10.0.0.2", {"host": "localhost"})
    assert not security.is_local_request("127.0.0.1", {"host": "localhost", "x-real-ip": "1.2.3.4"})
    assert not security.is_local_request("127.0.0.1", {"host": "example.com"})
    assert not security.is_local_request(None, {"host": "localhost"})
