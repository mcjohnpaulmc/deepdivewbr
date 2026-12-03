from __future__ import annotations

import pytest

from app.api.deps import unguarded
from app.auth.access import ALL, MATRIX, Perm, Role, validate_practice_assignment
from app.core.config import Settings
from app.core.errors import AppError
from app.services.users import update_user
from tests.conftest import ADMIN, MKT, P2M, SALES_DSV, SALES_RET, SBH


def test_every_route_is_guarded(app):
    assert unguarded(list(app.router.routes)) == []


def test_matrix_core_rules():
    assert MATRIX[Perm.BUSINESS_SETTINGS] == {Role.P2M}
    assert MATRIX[Perm.PLATFORM_ADMIN] == {Role.ADMIN}
    assert Role.ADMIN not in MATRIX[Perm.DECIDE] and {Role.P2M, Role.SBH} == MATRIX[Perm.DECIDE]
    assert MATRIX[Perm.FILE_UPLOAD] == {Role.P2M, Role.ADMIN}
    for p, roles in MATRIX.items():  # Sales and Marketing have identical permissions (v1.6)
        assert (Role.SALES in roles) == (Role.MARKETING in roles), p


def test_practice_assignment_rules():
    active = {"RET", "DSV", "P2M"}
    with pytest.raises(AppError):
        validate_practice_assignment(Role.SALES, ["RET", "DSV"], active)
    assert validate_practice_assignment(Role.SALES, ["RET"], active) == ["RET"]
    assert validate_practice_assignment(Role.MARKETING, ["RET", "DSV"], active) == ["DSV", "RET"]
    assert validate_practice_assignment(Role.P2M, ["RET"], active) == ALL
    with pytest.raises(AppError):
        validate_practice_assignment(Role.MARKETING, ALL, active)
    with pytest.raises(AppError):
        validate_practice_assignment(Role.SALES, ["XYZ"], active)


def test_unauthenticated_and_csrf(as_user):
    assert as_user(None).get("/api/v1/me").status_code == 401
    c = as_user(SALES_RET)
    assert c.get("/api/v1/me").status_code == 200
    r = c.c.post("/api/v1/hypotheses", json={"campaign_id": "CMP-RET-2026-0001", "statement": "A long enough hypothesis text"})
    assert r.status_code == 403 and r.json()["errors"][0]["code"] == "CSRF_FAILED"
    r = c.post("/api/v1/hypotheses", json={"campaign_id": "CMP-RET-2026-0001", "statement": "A long enough hypothesis text"},
               headers={"Origin": "https://evil.example"})
    assert r.json()["errors"][0]["code"] == "CSRF_FAILED"


def test_scope_by_practice_and_404(as_user):
    sales = as_user(SALES_DSV)
    ids = {c["campaign_id"] for c in sales.get("/api/v1/campaigns").json()["data"]}
    assert ids == {"CMP-DSV-2026-0001"}
    assert sales.get("/api/v1/campaigns/CMP-RET-2026-0001").status_code == 404  # out of scope looks like not found
    mkt = {c["campaign_id"] for c in as_user(MKT).get("/api/v1/campaigns").json()["data"]}
    assert mkt == {"CMP-RET-2026-0001", "CMP-RET-2026-0002", "CMP-DIG-2026-0001"}
    assert len(as_user(P2M).get("/api/v1/campaigns").json()["data"]) == 6


def test_role_gates(as_user):
    assert as_user(SALES_RET).get("/api/v1/admin/users").status_code == 403
    assert as_user(P2M).get("/api/v1/admin/users").status_code == 403
    assert as_user(ADMIN).get("/api/v1/admin/users").status_code == 200
    w = {"value": {"p1": 25, "p2": 25, "p3": 25, "p4": 25}}
    assert as_user(ADMIN).put("/api/v1/settings/phase_weights", json=w).status_code == 403  # business settings belong to P2M
    assert as_user(P2M).put("/api/v1/settings/phase_weights", json=w).status_code == 200
    assert as_user(P2M).put("/api/v1/settings/ai_budget", json={"value": {"monthly_usd": 10, "hard_stop": True}}).status_code == 403
    assert as_user(SBH).post("/api/v1/campaigns/brief", json={"doc_url": "https://docs.google.com/document/d/xxxxxxxxxxxxxxxxxxxxxxxx"}).status_code == 403
    bad = as_user(P2M).put("/api/v1/settings/phase_weights", json={"value": {"p1": 50, "p2": 30, "p3": 20, "p4": 30}})
    assert bad.status_code == 422


def test_session_ends_on_role_change(ctx, as_user):
    c = as_user(SALES_RET)
    assert c.get("/api/v1/me").status_code == 200
    admin = __import__("app.services.users", fromlist=["load_current"]).load_current(ctx, ADMIN, 1)
    update_user(ctx, admin, SALES_RET, {"team": "EMEA"})
    assert c.get("/api/v1/me").status_code == 401


def test_admin_cannot_demote_self(ctx):
    from app.services.users import load_current

    admin = load_current(ctx, ADMIN, 1)
    with pytest.raises(AppError):
        update_user(ctx, admin, ADMIN, {"status": "Deactivated"})


def test_production_refuses_unsafe_config():
    with pytest.raises(RuntimeError):
        Settings(environment="prod").assert_safe_for_environment()
    with pytest.raises(RuntimeError):
        Settings(environment="prod", dev_mode=True).assert_safe_for_environment()


def test_dev_login_disabled_outside_dev(as_user):
    assert as_user(None).get("/api/v1/auth/dev").status_code == 404


def test_sensitive_redaction(as_user):
    sales = as_user(SALES_RET).get("/api/v1/campaigns/CMP-RET-2026-0001/rows/P2_Responses").json()["data"]
    assert sales[0]["data"]["Reply Text"] == "[restricted]"
    p2m = as_user(P2M).get("/api/v1/campaigns/CMP-RET-2026-0001/rows/P2_Responses").json()["data"]
    assert "ghost mannequin" in p2m[0]["data"]["Reply Text"]


def test_security_headers(as_user):
    r = as_user(None).get("/app/")
    assert "script-src 'self'" in r.headers["content-security-policy"] and "unsafe-inline" not in r.headers["content-security-policy"]
    r = as_user(SALES_RET).get("/api/v1/me")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


def test_top_recommendations_scoped(as_user):
    from tests.conftest import P2M, SALES_DSV
    allr = as_user(P2M).get("/api/v1/recommendations/top").json()["data"]
    assert allr and all(r["campaign_name"] for r in allr)
    dsv = as_user(SALES_DSV).get("/api/v1/recommendations/top").json()["data"]
    assert all(r["campaign_id"].startswith("CMP-DSV-") for r in dsv)


def test_static_ui_has_no_inline_code(app):
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[2] / "frontend"
    page = (root / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", page), "inline script in index.html"
    assert not re.search(r"\son[a-z]+\s*=", page), "inline event handler in index.html"
    for js in root.glob("*.js"):
        src = js.read_text()
        assert not re.search(r"""\son(click|change|submit|load|error|input|mouse\w+)\s*=\s*["']""", src), js.name
        assert "style=\"" not in src and "eval(" not in src and "new Function" not in src, js.name


def test_settings_reject_bad_weights(as_user):
    from tests.conftest import ADMIN, P2M
    r = as_user(P2M).put("/api/v1/settings/phase_weights", json={"value": {"p1": 50, "p2": 50, "p3": 50, "p4": 50}})
    assert r.status_code == 422 or r.status_code == 400
    assert as_user(ADMIN).put("/api/v1/settings/phase_weights", json={"value": {"p1": 25, "p2": 25, "p3": 25, "p4": 25}}).status_code == 403
    assert as_user(P2M).put("/api/v1/settings/ai_budget", json={"value": {"monthly_usd": 1}}).status_code == 403


def test_misnamed_environment_and_dev_secret_refused():
    import pytest as _p

    from app.core.config import Settings
    with _p.raises(RuntimeError):
        Settings(environment="production").assert_safe_for_environment()
    with _p.raises(RuntimeError):
        Settings(environment="dev", google_service_account_json='{"client_email": "x"}').assert_safe_for_environment()


def test_logout_revokes_token(as_user):
    from tests.conftest import SALES_RET
    c = as_user(SALES_RET)
    token = c.c.cookies.get("ci_session")
    assert c.post("/api/v1/auth/logout").status_code == 200
    c.c.cookies.set("ci_session", token)
    assert c.get("/api/v1/me").status_code == 401


@pytest.mark.parametrize("key,value,who", [
    ("benchmarks", {"delivery_pct": 90}, "p2m"), ("benchmarks", {"ctr_pct": "2"}, "p2m"), ("recommendation", {"max_per_phase": 1.5}, "p2m"),
    ("p3_sampling", {"min": 30, "max": 10}, "p2m"), ("thresholds", {"bogus": 1}, "p2m"), ("retention", {"telemetry_months": 0}, "admin"),
    ("notification_delivery", {"holidays": ["next friday"]}, "admin"), ("model_prices", [{"model": "x", "input_per_m": -1}], "admin"),
])
def test_settings_are_validated(as_user, key, value, who):
    from tests.conftest import ADMIN, P2M
    r = as_user(P2M if who == "p2m" else ADMIN).put(f"/api/v1/settings/{key}", json={"value": value})
    assert r.status_code == 422, (key, r.json())


def test_unsafe_request_without_origin_or_referer_is_refused(as_user):
    from tests.conftest import SALES_RET
    c = as_user(SALES_RET)
    body = {"campaign_id": "CMP-RET-2026-0001", "statement": "A long enough hypothesis text"}
    r = c.c.post("/api/v1/hypotheses", json=body, headers={"X-CSRF-Token": c.csrf})  # valid CSRF token, but no Origin/Referer
    assert r.status_code == 403 and r.json()["errors"][0]["code"] == "CSRF_FAILED"
    r = c.c.post("/api/v1/hypotheses", json=body, headers={"X-CSRF-Token": c.csrf, "Referer": "http://testserver/app/"})
    assert r.status_code == 200  # Referer from the app's own origin is accepted


def test_session_ends_after_idle_window(ctx, as_user):
    from app.api.deps import idle_key
    from tests.conftest import SALES_RET
    c = as_user(SALES_RET)
    assert c.get("/api/v1/me").status_code == 200
    ctx.kv.delete(idle_key(c.csrf))  # what Redis does when the idle TTL runs out
    r = c.get("/api/v1/me")
    assert r.status_code == 401 and "timed out" in r.json()["errors"][0]["message"]


def test_each_request_slides_the_idle_window(ctx, as_user):
    from app.api.deps import idle_key
    from tests.conftest import SALES_RET
    c = as_user(SALES_RET)
    ctx.kv.r.expire(ctx.kv.k(idle_key(c.csrf)), 5)
    assert c.get("/api/v1/me").status_code == 200
    assert ctx.kv.r.ttl(ctx.kv.k(idle_key(c.csrf))) > 60
