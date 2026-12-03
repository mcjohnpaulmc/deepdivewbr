from __future__ import annotations

from datetime import date

from app.services import notify, telemetry
from app.services.common import put_setting
from app.services.insights import create_hypothesis
from app.services.users import invite_user, load_current
from app.workers.tasks import REGISTRY
from tests.conftest import ADMIN, MKT, P2M, SALES_RET


def test_friday_reminder_goes_to_sheet_owners_once(ctx):
    ctx.ws.sent.clear()
    n = notify.friday_reminder(ctx, force=True)
    to = {m["to"][0] for m in ctx.ws.sent}
    assert "sarah.williams@mobius.example" in to and "meera.shah@mobius.example" in to
    assert "admin@mobius.example" not in to and "sanjay.menon@mobius.example" not in to  # no data sheets
    assert n == len(ctx.ws.sent)
    assert notify.friday_reminder(ctx, force=True) == 0  # de-duplicated on retry


def test_friday_job_shifts_for_holiday(ctx, monkeypatch):
    p2m = load_current(ctx, P2M, 1)
    admin = load_current(ctx, ADMIN, 1)
    del p2m
    put_setting(ctx, admin, "notification_delivery", {"holidays": ["2026-12-25"]})
    sent = []
    monkeypatch.setattr(notify, "friday_reminder", lambda c, force=False: sent.append(c.today()) or 1)
    for d in (date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 18)):
        monkeypatch.setattr(ctx, "today", lambda d=d: d)
        REGISTRY["friday_reminder"](ctx)
    assert sent == [date(2026, 12, 24), date(2026, 12, 18)]


def test_hypothesis_alert_grouping(ctx):
    ctx.ws.sent.clear()
    sales = load_current(ctx, SALES_RET, 1)
    ids = [create_hypothesis(ctx, sales, "CMP-RET-2026-0001", f"Hypothesis number {i} improves replies a lot", alert=False)["hypothesis_id"] for i in range(6)]
    notify.hypothesis_alert(ctx, ids)
    from app.services.users import _user_to_current
    active = [u for u in ctx.t("Users").find(lambda u: u["status"] == "Active") if _user_to_current(u).has_practice("RET")]
    recipients = sorted(m["to"][0] for m in ctx.ws.sent)
    assert recipients == sorted(u["email"] for u in active)  # one combined email per user who can see Retail, not six
    assert "priya.raman@mobius.example" not in recipients  # Data Services sales never sees Retail hypotheses
    active = len(active)
    ctx.ws.sent.clear()
    notify.hypothesis_alert(ctx, ids[:1])
    assert len(ctx.ws.sent) == active and "<b>" in ctx.ws.sent[0]["html"]


def test_invite_creates_sheet_and_welcome(ctx):
    admin = load_current(ctx, ADMIN, 1)
    ctx.ws.sent.clear()
    u = invite_user(ctx, admin, "new.rep@mobius.example", "New Rep", "Sales", ["REA"], "EMEA", False, False)
    assert u["status"] == "Invited"
    assert any(s["user_id"] == u["user_id"] and s["practice"] == "REA" for s in ctx.t("Data_Sources").find())
    assert any("new.rep@mobius.example" in m["to"] for m in ctx.ws.sent)
    import pytest

    from app.core.errors import AppError

    with pytest.raises(AppError):
        invite_user(ctx, admin, "x@gmail.com", "X", "Sales", ["REA"], "", False, False)


def test_sign_in_rules(ctx):
    import pytest

    from app.core.errors import AppError
    from app.services.users import complete_sign_in

    with pytest.raises(AppError):
        complete_sign_in(ctx, "stranger@mobius.example", "S", "sub1")
    assert ctx.t("Access_Requests").find(lambda r: r["email"] == "stranger@mobius.example")
    u = complete_sign_in(ctx, "sarah.williams@mobius.example", "Sarah", "sub-sarah")
    assert u["google_sub"] == "sub-sarah"
    with pytest.raises(AppError):
        complete_sign_in(ctx, "sarah.williams@mobius.example", "Sarah", "another-google-account")


def test_api_flow_and_telemetry(as_user, ctx):
    mkt = as_user(MKT)
    me = mkt.get("/api/v1/me").json()["data"]
    assert me["role"] == "Marketing" and "ex-kpi" in me["widgets"]
    r = mkt.post("/api/v1/hypotheses", json={"campaign_id": "CMP-RET-2026-0001", "statement": "Shorter subject lines lift open rates"})
    assert r.status_code == 200, r.text
    assert mkt.post("/api/v1/hypotheses", json={"campaign_id": "CMP-RET-2026-0001", "statement": "Shorter subject lines lift open rates"}).status_code == 409
    sc = mkt.get("/api/v1/campaigns/CMP-RET-2026-0001/scorecard").json()["data"]
    assert sc["phases"]["overall"]["status"] in ("Optimize", "Continue / Scale", "Pause / Reassess", "Insufficient Data")
    assert mkt.post("/api/v1/telemetry/events", json=[{"event": "Viewed Hypotheses", "route": "/hypotheses", "duration_ms": 5000}]).status_code == 200
    telemetry.flush(ctx)
    evs = ctx.store.telemetry.read()
    assert any(e["event"] == "Viewed Hypotheses" for e in evs) and all("Shorter subject" not in str(e) for e in evs)
    admin = as_user(ADMIN)
    assert admin.get("/api/v1/admin/activity/summary").status_code == 200
    assert as_user(P2M).get("/api/v1/admin/activity/summary").status_code == 403
    x = mkt.get("/api/v1/reports/executive/export")
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_widget_presets_validated(as_user):
    p2m = as_user(P2M)
    bad = p2m.put("/api/v1/settings/widget_presets", json={"value": {"Sales": {"order": ["ld-cost"], "visible": ["ld-cost"]}}})
    assert bad.status_code == 422  # a widget can never be shown to a role that isn't eligible
    ok = p2m.put("/api/v1/settings/widget_presets", json={"value": {"Sales": {"order": ["ex-active", "ex-sync"], "visible": ["ex-active"]}}})
    assert ok.status_code == 200
    me = as_user(SALES_RET).get("/api/v1/me").json()["data"]
    assert me["widgets"] == ["ex-active", "ex-sync"]  # locked widget always shown


def test_practice_management(as_user):
    p2m = as_user(P2M)
    assert p2m.post("/api/v1/settings/practices", json={"name": "Healthcare", "code": "HLC"}).status_code == 200
    assert p2m.post("/api/v1/settings/practices", json={"name": "Health2", "code": "HLC"}).status_code == 409
    assert as_user(ADMIN).post("/api/v1/settings/practices", json={"name": "X Y", "code": "XYZ"}).status_code == 403
    codes = [p["code"] for p in as_user(ADMIN).get("/api/v1/settings/practices").json()["data"]]
    assert "HLC" in codes and "P2M" in codes
