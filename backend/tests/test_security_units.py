from __future__ import annotations

import io
import zipfile
from datetime import date

import httpx
import pytest

from app.core.errors import AppError
from app.core.fiscal import fy_week_label
from app.core.security import SessionManager, Signer, pkce_pair
from app.core.ssrf import fetch_public, validate_url
from app.services.reports import to_xlsx
from app.services.telemetry import truncate_ip
from app.services.uploads import _detect


@pytest.mark.parametrize("url", ["http://localhost/x", "http://127.0.0.1/", "http://10.0.0.5/", "http://169.254.169.254/latest/meta-data",
                                 "http://[::1]/", "ftp://example.com/", "http://user:pw@example.com/", "http://example.com:8080/",
                                 "http://metadata.google.internal/", "http://192.168.1.1/"])
def test_ssrf_blocks(url):
    with pytest.raises(AppError):
        validate_url(url)


def test_ssrf_redirect_to_private_blocked(monkeypatch):
    monkeypatch.setattr("app.core.ssrf.validate_url", lambda u, resolve=True: _strict(u))

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "public.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        return httpx.Response(200, text="secret")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with pytest.raises(AppError):
        fetch_public("http://public.example/", 1000, client=client)


def _strict(u):
    if "127.0.0.1" in u:
        raise AppError(__import__("app.core.errors", fromlist=["ErrorCode"]).ErrorCode.LINK_FETCH_BLOCKED, "blocked")
    return u


def test_fetch_limits_size_and_type():
    def handler(req):
        if req.url.path == "/big":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"x" * 5000)
        return httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=b"bin")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    import app.core.ssrf as s

    orig = s.validate_url
    s.validate_url = lambda u, resolve=True: u
    try:
        with pytest.raises(AppError):
            fetch_public("http://public.example/big", 1000, client=client)
        with pytest.raises(AppError):
            fetch_public("http://public.example/bin", 1000, client=client)
    finally:
        s.validate_url = orig


def test_signer_tamper_and_expiry():
    sm = SessionManager("x" * 64, 1)
    tok, csrf = sm.issue("U1", 3, now=1000)
    assert sm.verify(tok, now=1010).user_id == "U1"
    with pytest.raises(AppError):
        sm.verify(tok, now=1000 + 120)
    body, sig = tok.split(".")
    with pytest.raises(AppError):
        sm.verify(body + "." + sig[:-2] + "AA", now=1010)
    with pytest.raises(AppError):  # a token for another purpose can't be used as a session
        sm.verify(Signer("x" * 64, "oauth").sign({"u": "U1", "v": 3, "c": csrf}, 60, now=1000), now=1010)
    v, c = pkce_pair()
    assert len(v) >= 43 and c and v != c


def test_exports_neutralise_formulas():
    from openpyxl import load_workbook

    data = to_xlsx({"S": [["=1+1", "+cmd", "-2", "ok", 5]]})
    ws = load_workbook(io.BytesIO(data)).active
    vals = [c.value for c in ws[1]]
    assert vals[0] == "'=1+1" and vals[1] == "'+cmd" and vals[2] == "-2" and vals[4] == 5


def test_ip_truncation():
    assert truncate_ip("203.0.113.77") == "203.0.113.0"
    assert truncate_ip("2001:db8::1") == "2001:db8::"
    assert truncate_ip("nonsense") == ""


def test_upload_detection():
    with pytest.raises(AppError):
        _detect(b"MZ\x00\x00binary", "x.csv")
    with pytest.raises(AppError):
        _detect(b"a,b\n1,2\n", "x.xlsx")  # content doesn't match the extension
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "0" * (50 * 1024 * 1024))
    with pytest.raises(AppError):
        _detect(buf.getvalue(), "bomb.xlsx")
    assert _detect(b"a,b\n1,2\n", "x.csv") == "csv"


def test_fy_weeks():
    assert fy_week_label(date(2026, 12, 2)) == "FY26-27 W36"
    assert fy_week_label(date(2026, 3, 31)) == "FY25-26 W53"
    assert fy_week_label(date(2026, 4, 1)) == "FY26-27 W01"
    assert fy_week_label(date(2026, 4, 6)) == "FY26-27 W02"


def test_chunked_body_over_limit_rejected(as_user):
    from tests.conftest import P2M
    c = as_user(P2M)
    big = (b'{"statement": "' + b"x" * (1024 * 1024 + 10) + b'"}')

    def gen():
        for i in range(0, len(big), 65536):
            yield big[i:i + 65536]
    r = c.c.post("/api/v1/hypotheses", content=gen(), headers={"X-CSRF-Token": c.csrf, "Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["errors"][0]["code"] == "FILE_TOO_LARGE"


def test_unknown_route_uses_envelope(as_user):
    r = as_user(None).get("/api/v1/nope")
    assert r.status_code in (401, 404)


def test_cli_bootstrap_idempotent(monkeypatch, capsys):
    import app.cli as cli
    from app.container import build_ctx
    from app.core.config import Settings
    from app.store.google import FakeWorkspace

    ws = FakeWorkspace()
    ids = {k: ws.new_book({}) for k in ("m", "c", "l", "t")}
    s = Settings(environment="test", base_url="http://testserver", allowed_email_domain="example.com", sheets_master_id=ids["m"],
                 sheets_config_id=ids["c"], sheets_logs_id=ids["l"], sheets_telemetry_id=ids["t"])
    ctx = build_ctx(s, inline=False)
    ctx.ws = ws
    monkeypatch.setattr("app.core.config.get_settings", lambda: s)
    monkeypatch.setattr(cli, "get_settings", lambda: s)
    monkeypatch.setattr("app.container.build_ctx", lambda *_a, **_k: ctx)
    assert cli.main(["bootstrap", "--admin-email", "Boss@example.com"]) == 0
    assert cli.main(["bootstrap", "--admin-email", "boss@example.com"]) == 0
    assert len(ctx.t("Practices").find()) == 7
    assert [u["email"] for u in ctx.t("Users").find()] == ["boss@example.com"]
    assert cli.main(["bootstrap", "--admin-email", "x@evil.com"]) == 2


def test_ssrf_dns_rebinding_never_reaches_internal(monkeypatch):
    import http.server
    import socket as _socket
    import threading

    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    real = _socket.getaddrinfo
    calls = {"n": 0}

    def rebinding(host, p, *a, **k):
        if host == "rebind.example":
            calls["n"] += 1
            ip = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"  # public for the check, internal for the connect
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (ip, p))]
        return real(host, p, *a, **k)

    monkeypatch.setattr(_socket, "getaddrinfo", rebinding)
    import app.core.ssrf as s
    orig = s.SyncBackend.connect_tcp

    def to_local(self, host, p, **kw):  # route the "public" IP to our local server so a leak would be observable
        return orig(self, "127.0.0.1", port, **kw)
    monkeypatch.setattr(s.SyncBackend, "connect_tcp", to_local)
    with pytest.raises(AppError) as ei:
        fetch_public("http://rebind.example/latest/meta-data/", 1000)
    srv.shutdown()
    assert hits == [] and "non-public" in ei.value.message


def test_ssrf_slow_drip_deadline(monkeypatch):
    import app.core.ssrf as s

    def slow(_req):
        def gen():
            for _ in range(100):
                yield b"x"
        return httpx.Response(200, headers={"content-type": "text/html"}, content=gen())
    client = httpx.Client(transport=httpx.MockTransport(slow))
    monkeypatch.setattr(s, "validate_url", lambda u, resolve=True: u)
    with pytest.raises(AppError):
        fetch_public("http://public.example/", 10_000, client=client, deadline_s=-1)


def test_drive_acl_delegation_not_authorised_is_a_setup_error():
    from app.core.errors import ErrorCode
    from app.store.google import _delegation_error

    err = _delegation_error(Exception("('unauthorized_client: Client is unauthorized to retrieve access tokens using this method', {})"))
    assert err.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert "drive.metadata.readonly" in err.message


def test_drive_acl_inactive_mailbox_means_no_access():
    from app.core.errors import ErrorCode
    from app.store.google import _delegation_error

    assert _delegation_error(Exception("('invalid_grant: Invalid email or User ID', {})")).code is ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE


def test_secret_rotation_accepts_old_sessions_but_signs_with_new():
    old, new = "o" * 64, "n" * 64
    token, _csrf = SessionManager(old, 5).issue("U1", 2)
    assert SessionManager(new, 5, previous=old).verify(token).user_id == "U1"  # still valid during rotation
    with pytest.raises(AppError):
        SessionManager(new, 5).verify(token)  # rejected once the previous secret is removed
    fresh, _ = SessionManager(new, 5, previous=old).issue("U1", 2)
    assert SessionManager(new, 5).verify(fresh).session_version == 2
    with pytest.raises(AppError):
        SessionManager("z" * 64, 5, previous=old).verify(fresh)
