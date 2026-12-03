"""Business settings (P2M) and platform administration (Administrator)."""

from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import client_ip, get_ctx, guard
from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode, envelope
from app.core.sanitize import neutralise_formula
from app.services import telemetry, uploads, users
from app.services.common import BUSINESS_KEYS, PLATFORM_KEYS, Ctx, get_setting, put_setting
from app.services.reports import WIDGETS, validate_presets
from app.workers.tasks import approve_ai_job

router = APIRouter()
ADMIN = guard(Perm.PLATFORM_ADMIN)


# ------------------------------------------------------------------ business settings (P2M; Administrator read-only)
@router.get("/settings")
def all_settings(user: CurrentUser = Depends(guard(Perm.READ_BUSINESS_SETTINGS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    keys = BUSINESS_KEYS | (PLATFORM_KEYS if user.can(Perm.PLATFORM_ADMIN) else set())
    return envelope({k: get_setting(ctx, k) for k in sorted(keys)} | {"widget_registry": WIDGETS})


class SettingIn(BaseModel):
    value: Any


@router.put("/settings/{key}")
def set_setting(key: str, body: SettingIn, user: CurrentUser = Depends(guard(Perm.VIEW)), ctx: Ctx = Depends(get_ctx)) -> Any:
    if key == "widget_presets":
        if not isinstance(body.value, dict):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Expected an object")
        validate_presets(body.value)
    out = put_setting(ctx, user, key, body.value)
    if (key in {"phase_weights", "thresholds", "benchmarks"} or key.endswith("_weights")) and ctx.enqueue:
        ctx.enqueue("recompute_all", {})
    return envelope(out)


@router.get("/settings/practices")
def list_practices(user: CurrentUser = Depends(guard(Perm.READ_BUSINESS_SETTINGS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(users.list_practices(ctx))


class PracticeIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    code: str = Field(min_length=3, max_length=3)
    description: str = Field(default="", max_length=300)
    lead_user_ids: list[str] = Field(default_factory=list, max_length=5)


class PracticePatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    lead_user_ids: list[str] | None = Field(default=None, max_length=5)
    active: bool | None = None


@router.post("/settings/practices")
def add_practice(body: PracticeIn, user: CurrentUser = Depends(guard(Perm.BUSINESS_SETTINGS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(users.add_practice(ctx, user, body.name, body.code, body.description, body.lead_user_ids))


@router.put("/settings/practices/{code}")
def update_practice(code: str, body: PracticePatch, user: CurrentUser = Depends(guard(Perm.BUSINESS_SETTINGS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(users.update_practice(ctx, user, code, body.model_dump(exclude_none=True)))


# ------------------------------------------------------------------ users & access
class InviteIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    name: str = Field(default="", max_length=80)
    role: str = Field(max_length=30)
    practices: list[str] | str = Field(default_factory=list)
    team: str = Field(default="", max_length=60)
    team_lead: bool = False
    sensitive: bool = False


class UserPatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = Field(default=None, max_length=80)
    role: str | None = Field(default=None, max_length=30)
    practices: list[str] | str | None = None
    team: str | None = Field(default=None, max_length=60)
    team_lead: bool | None = None
    sensitive: bool | None = None
    status: str | None = Field(default=None, max_length=20)


@router.get("/admin/users")
def list_users(user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope([users.public_user(u) for u in sorted(ctx.t("Users").find(), key=lambda u: u["name"].lower())])


@router.post("/admin/users")
def invite(body: InviteIn, user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(users.public_user(users.invite_user(ctx, user, body.email, body.name, body.role, body.practices, body.team, body.team_lead,
                                                         body.sensitive)))


@router.put("/admin/users/{user_id}")
def update_user(user_id: str, body: UserPatch, user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(users.public_user(users.update_user(ctx, user, user_id, body.model_dump(exclude_none=True))))


@router.get("/admin/access-requests")
def access_requests(user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(ctx.t("Access_Requests").find(lambda r: r["status"] == "Pending"))


@router.post("/admin/access-requests/{request_id}/dismiss")
def dismiss_request(request_id: str, user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    r = ctx.t("Access_Requests").get(request_id)
    if r is None:
        raise AppError(ErrorCode.NOT_FOUND, "Request not found")
    return envelope(ctx.t("Access_Requests").update(request_id, {"status": "Dismissed", "decided_by": user.user_id}))


# ------------------------------------------------------------------ data sources
@router.get("/admin/data-sources")
def data_sources(user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    runs = {r["run_id"]: r for r in ctx.t("Sync_Runs").find()}
    us = {u["user_id"]: u for u in ctx.t("Users").find()}
    out = [{**s, "user_name": us.get(s["user_id"], {}).get("name", ""), "last_run": runs.get(s.get("last_sync_run_id") or "")}
           for s in ctx.t("Data_Sources").find()]
    return envelope(sorted(out, key=lambda s: (s["practice"], s["user_name"])))


@router.post("/admin/data-sources/provision/{user_id}")
def provision(user_id: str, user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    if ctx.t("Users").get(user_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "User not found")
    if ctx.enqueue:
        ctx.enqueue("provision_sheets", {"user_id": user_id})
    return envelope({"queued": True})


@router.post("/admin/data-sources/sync-all")
def sync_all(user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    ctx.kv.hit("sync-all", 4, 3600)
    if ctx.enqueue:
        ctx.enqueue("sync_all", {"force": True})
    return envelope({"queued": True})


# ------------------------------------------------------------------ telemetry & audit
@router.get("/admin/activity/summary")
def activity_summary(user: CurrentUser = Depends(guard(Perm.TELEMETRY)), ctx: Ctx = Depends(get_ctx)) -> Any:
    from app.services.sheets import sheet_status_for_user
    from app.services.users import _user_to_current

    s = telemetry.summary(ctx)
    comp: dict[str, list[int]] = {}
    for u in ctx.t("Users").find(lambda u: u["status"] == "Active" and u["role"] in ("Sales", "Marketing")):
        for sh in sheet_status_for_user(ctx, _user_to_current(u)):
            ok = all(c["p2"] for c in sh["campaigns"] if c["status"] == "Active") if sh["campaigns"] else True
            comp.setdefault(sh["practice"], []).append(1 if ok else 0)
    s["compliance"] = {p: round(100 * sum(v) / len(v)) for p, v in comp.items() if v}
    all_v = [x for v in comp.values() for x in v]
    s["compliance_overall"] = round(100 * sum(all_v) / len(all_v)) if all_v else None
    return envelope(s)


@router.get("/admin/activity/events")
def activity_events(category: str = "", user_id: str = "", campaign_id: str = "", outcome: str = "", months: int = 1, page: int = 1,
                    user: CurrentUser = Depends(guard(Perm.TELEMETRY)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(telemetry.events(ctx, category, user_id, campaign_id, outcome, months, page))


def _csv(rows: list[dict[str, Any]], cols: list[str]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([neutralise_formula(str(r.get(c, ""))) for c in cols])
    return buf.getvalue().encode()


@router.get("/admin/activity/export")
def activity_export(request: Request, months: int = 1, user: CurrentUser = Depends(guard(Perm.TELEMETRY)), ctx: Ctx = Depends(get_ctx)) -> Response:
    ctx.kv.hit(f"export:{user.user_id}", 20, 3600)
    from app.store.schema import TELEMETRY_COLUMNS

    telemetry.record(ctx, user, "Administration", "Export · activity log (CSV)", ip=client_ip(request))
    rows = telemetry.events(ctx, months=months, page_size=500)["items"]
    full = ctx.store.telemetry.read(months=max(1, min(12, months)))
    return Response(_csv(full or rows, TELEMETRY_COLUMNS), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="activity.csv"'})


@router.get("/admin/audit")
def audit_log(page: int = 1, user: CurrentUser = Depends(ADMIN), ctx: Ctx = Depends(get_ctx)) -> Any:
    rows = sorted(ctx.t("Audit_Log").find(), key=lambda r: r["at"], reverse=True)
    start = (max(1, page) - 1) * 100
    return envelope(rows[start : start + 100], {"total": len(rows)})


@router.post("/admin/ai-jobs/{campaign_id}/approve")
def approve_job(campaign_id: str, user: CurrentUser = Depends(guard(Perm.AI_COST_ADMIN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    approve_ai_job(ctx, user, campaign_id)
    return envelope({"approved": True})


class TestMailIn(BaseModel):
    kind: str = Field(pattern="^(friday|hypothesis)$")


@router.post("/admin/notifications/test")
def test_mail(body: TestMailIn, user: CurrentUser = Depends(guard(Perm.READ_BUSINESS_SETTINGS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    from app.services import notify

    ctx.kv.hit(f"testmail:{user.user_id}", 5, 3600)
    sent = notify._send(ctx, f"test_{body.kind}", [user.email], f"[Test] Campaign Intelligence {body.kind} notification",
                        "<p>This is a test of the notification delivery settings.</p>", f"test:{user.user_id}:{body.kind}:{ctx.now_local():%Y%m%d%H%M}")
    return envelope({"sent": sent})


# ------------------------------------------------------------------ file upload fallback
@router.post("/uploads/{tab}")
async def upload_file(tab: str, practice: str = Form(..., min_length=3, max_length=3), file: UploadFile = File(...),
                      user: CurrentUser = Depends(guard(Perm.FILE_UPLOAD)), ctx: Ctx = Depends(get_ctx)) -> Any:
    ctx.kv.hit(f"upload:{user.user_id}", 10, 600)
    limit = ctx.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise AppError(ErrorCode.FILE_TOO_LARGE, f"Files are limited to {ctx.settings.max_upload_mb} MB")
    if not user.has_practice(practice.upper()):
        raise AppError(ErrorCode.PRACTICE_NOT_IN_ACCESS, "Practice not in your access")
    return envelope(uploads.upload(ctx, user, tab, practice.upper(), file.filename or "upload", data))
