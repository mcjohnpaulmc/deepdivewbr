"""Campaigns: IDs per practice, creation from a Google Doc brief, lifecycle and intake rules (spec §4.2–4.3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.auth.access import CurrentUser, Perm, in_scope
from app.core.errors import AppError, ErrorCode
from app.services.common import Ctx, audit, get_setting, new_id, next_seq, require_drive_access
from app.services.users import active_practice_codes
from app.store.google import MIME_DOC, file_id_from_url
from app.store.tables import now_iso

PROFILE_FIELDS = ["name", "solution", "solution_pitch", "objective", "industries", "geography", "company_size", "revenue_band",
                  "target_titles", "seniority", "channels", "start_date"]
TRANSITIONS = {"Planned": {"Active", "Cancelled"}, "Active": {"Paused", "Completed", "Cancelled"},
               "Paused": {"Active", "Completed", "Cancelled"}, "Completed": set(), "Cancelled": set()}
STATUSES = list(TRANSITIONS)


def scoped_campaigns(ctx: Ctx, user: CurrentUser) -> list[dict[str, Any]]:
    return [c for c in ctx.t("Campaigns").find() if in_scope(user, c)]


def get_campaign(ctx: Ctx, user: CurrentUser, campaign_id: str) -> dict[str, Any]:
    c = ctx.t("Campaigns").get(campaign_id)
    if c is None or not in_scope(user, c):
        raise AppError(ErrorCode.NOT_FOUND, "Campaign not found")  # 404 for out-of-scope: doesn't reveal existence
    return c


def _check_practice(ctx: Ctx, user: CurrentUser, code: str) -> None:
    if code not in active_practice_codes(ctx):
        raise AppError(ErrorCode.PRACTICE_INACTIVE, "Choose an active practice")
    if not user.has_practice(code):
        raise AppError(ErrorCode.PRACTICE_NOT_IN_ACCESS, "You can only create campaigns in your own practice(s)")


def _check_name(ctx: Ctx, practice: str, name: str, exclude: str = "") -> None:
    n = name.strip().lower()
    if not (3 <= len(n) <= 120):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Campaign name must be 3–120 characters")
    if any(c["practice"] == practice and c["name"].strip().lower() == n and c["campaign_id"] != exclude for c in ctx.t("Campaigns").find()):
        raise AppError(ErrorCode.CAMPAIGN_NAME_NOT_UNIQUE, "A campaign with this name already exists in the practice")


def generate_campaign_id(ctx: Ctx, practice: str) -> str:
    year = ctx.today().year
    return f"CMP-{practice}-{year}-{next_seq(ctx, f'CMP-{practice}-{year}'):04d}"


# ------------------------------------------------------------------ brief → profile
def read_brief(ctx: Ctx, user: CurrentUser, doc_url: str) -> dict[str, Any]:
    user.require(Perm.CREATE_CAMPAIGN)
    ctx.kv.hit(f"brief:{user.user_id}", 10, 300)
    file_id = file_id_from_url(doc_url)
    require_drive_access(ctx, file_id, user.email)
    meta = ctx.ws.file_meta(file_id)
    if meta.get("mimeType") != MIME_DOC:
        raise AppError(ErrorCode.GOOGLE_FILE_WRONG_TYPE, "The brief must be a Google Doc")
    text = ctx.ws.export_text(file_id)
    if len(text.strip()) < 40:
        raise AppError(ErrorCode.VALIDATION_FAILED, "The brief looks empty")
    codes = active_practice_codes(ctx)
    allowed_codes = [c for c in codes if user.has_practice(c)]
    header = f"Practice codes you may choose from: {', '.join(allowed_codes)}"
    res = ctx.ai.run("brief_extract", text, header=header, user_id=user.user_id, phase="Setup")
    out = res.output.model_dump()
    suggested = out["practice_code"]["value"].strip().upper()
    if suggested not in allowed_codes:
        out["practice_code"] = {"value": allowed_codes[0] if len(allowed_codes) == 1 else "", "basis": "Not stated", "confidence": 0.0}
    brief_id = new_id(ctx, "BRF")
    ctx.t("Briefs").insert({"brief_id": brief_id, "doc_id": file_id, "doc_revision": str(meta.get("version", "")), "extracted": out,
                            "hypotheses": out["brief_hypotheses"] + out["ai_hypotheses"], "created_by": user.user_id,
                            "created_at": now_iso(), "campaign_id": ""})
    return {"brief_id": brief_id, "doc_name": meta.get("name"), "revision": meta.get("version"), "extracted": out,
            "allowed_practices": allowed_codes}


def create_campaign(ctx: Ctx, user: CurrentUser, data: dict[str, Any]) -> dict[str, Any]:
    """Create from a read brief (``brief_id``) or manually (Administrator only)."""
    user.require(Perm.CREATE_CAMPAIGN)
    brief = None
    if data.get("brief_id"):
        brief = ctx.t("Briefs").get(str(data["brief_id"]))
        if brief is None or brief["created_by"] != user.user_id or brief.get("campaign_id"):
            raise AppError(ErrorCode.NOT_FOUND, "Brief not found or already used")
    elif not user.can(Perm.PLATFORM_ADMIN):
        raise AppError(ErrorCode.NOT_PERMITTED, "Campaigns are created from a brief")
    practice = str(data.get("practice", "")).upper()
    _check_practice(ctx, user, practice)
    profile = {f: _one_line(data.get(f, "")) for f in PROFILE_FIELDS}
    _check_name(ctx, practice, profile["name"])
    owner_id = str(data.get("owner_id") or "")
    if not owner_id:
        if user.role.value not in OWNER_ROLES:
            raise AppError(ErrorCode.VALIDATION_FAILED, "Choose the campaign owner")
        owner_id = user.user_id
    owner = _check_owner(ctx, owner_id, practice)
    extracted = (brief or {}).get("extracted") or {}
    source = {}
    for f in PROFILE_FIELDS:
        key = "campaign_name" if f == "name" else f
        ai_val = str((extracted.get(key) or {}).get("value", ""))
        source[f] = "ai" if ai_val and ai_val == profile[f] else "user"
    with ctx.kv.lock(f"campaign-create:{practice}"):
        _check_name(ctx, practice, profile["name"])
        cid = generate_campaign_id(ctx, practice)
        rec = ctx.t("Campaigns").insert({
            "campaign_id": cid, "practice": practice, **profile, "owner_id": owner_id, "owner_name": owner["name"],
            "sales_team": str(data.get("sales_team", ""))[:60], "status": "Planned", "field_source": source,
            "brief_doc_id": (brief or {}).get("doc_id", ""), "brief_revision": (brief or {}).get("doc_revision", ""),
            "created_by": user.user_id, "created_at": now_iso(), "updated_at": now_iso(), "completed_at": "", "unlocked_until": "",
            "moved_from": "",
        })
    if brief:
        ctx.t("Briefs").update(brief["brief_id"], {"campaign_id": cid})
    audit(ctx, user, f"Campaign {cid} created", "Campaigns", cid)
    from app.services.insights import create_hypothesis

    chosen = data.get("hypotheses") or []
    created = []
    for h in chosen[:20]:
        stmt = str(h.get("statement", "")).strip()
        if stmt:
            created.append(create_hypothesis(ctx, user, cid, stmt, source=str(h.get("source", "Brief")) if h.get("source") in ("Brief", "AI") else "Brief",
                                             phase=str(h.get("phase", "")), alert=False))
    if created and ctx.enqueue:
        ctx.enqueue("hypothesis_alert", {"hypothesis_ids": [h["hypothesis_id"] for h in created]})
    if ctx.enqueue:
        ctx.enqueue("refresh_campaign_tabs", {"practice": practice})
    return rec


def _one_line(v: Any) -> str:
    """Profile values are single-line: no CR/LF (they reach email subjects and sheet cells)."""
    return " ".join(str(v or "").split())[:1000]


OWNER_ROLES = {"Sales", "Marketing", "P2M"}


def _check_owner(ctx: Ctx, owner_id: str, practice: str) -> dict[str, Any]:
    from app.services.users import _user_to_current

    owner = ctx.t("Users").get(owner_id)
    if owner is None or owner["status"] != "Active" or owner["role"] not in OWNER_ROLES or not _user_to_current(owner).has_practice(practice):
        raise AppError(ErrorCode.VALIDATION_FAILED, "The owner must be an active Sales, Marketing or P2M user in this campaign's practice")
    return owner


def update_campaign(ctx: Ctx, user: CurrentUser, campaign_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    user.require(Perm.EDIT_CAMPAIGN)
    c = get_campaign(ctx, user, campaign_id)
    upd = {f: _one_line(changes[f]) for f in PROFILE_FIELDS if f in changes}
    if "name" in upd:
        _check_name(ctx, c["practice"], upd["name"], exclude=campaign_id)
    if "owner_id" in changes:
        owner = _check_owner(ctx, str(changes["owner_id"]), c["practice"])
        upd["owner_id"], upd["owner_name"] = owner["user_id"], owner["name"]
    if "sales_team" in changes:
        upd["sales_team"] = str(changes["sales_team"])[:60]
    if not upd:
        return c
    source = dict(c.get("field_source") or {})
    for f in upd:
        if f in PROFILE_FIELDS:
            source[f] = "user"
    upd["field_source"], upd["updated_at"] = source, now_iso()
    rec = ctx.t("Campaigns").update(campaign_id, upd)
    audit(ctx, user, f"Campaign {campaign_id} profile updated", "Campaigns", campaign_id, {k: v for k, v in upd.items() if k != "field_source"})
    if "name" in upd and ctx.enqueue:
        ctx.enqueue("refresh_campaign_tabs", {"practice": c["practice"]})
    return rec


def change_status(ctx: Ctx, user: CurrentUser, campaign_id: str, status: str, reason: str = "") -> dict[str, Any]:
    user.require(Perm.EDIT_CAMPAIGN)
    c = get_campaign(ctx, user, campaign_id)
    if status not in TRANSITIONS.get(c["status"], set()):
        raise AppError(ErrorCode.INVALID_STATUS_TRANSITION, f"Can't change status from {c['status']} to {status}")
    upd: dict[str, Any] = {"status": status, "updated_at": now_iso()}
    if status == "Completed":
        upd["completed_at"] = now_iso()
    rec = ctx.t("Campaigns").update(campaign_id, upd)
    audit(ctx, user, f"Campaign {campaign_id}: {c['status']} → {status}", "Campaigns", campaign_id, {"reason": reason[:300]})
    if ctx.enqueue:
        ctx.enqueue("refresh_campaign_tabs", {"practice": c["practice"]})
    return rec


def move_practice(ctx: Ctx, user: CurrentUser, campaign_id: str, practice: str, reason: str, owner_id: str = "") -> dict[str, Any]:
    user.require(Perm.MOVE_PRACTICE)
    if len(reason.strip()) < 5:
        raise AppError(ErrorCode.OVERRIDE_REASON_REQUIRED, "Give a reason for moving the campaign")
    c = get_campaign(ctx, user, campaign_id)
    practice = practice.upper()
    _check_practice(ctx, user, practice)
    if practice == c["practice"]:
        return c
    _check_name(ctx, practice, c["name"], exclude=campaign_id)
    try:
        owner = _check_owner(ctx, owner_id or c["owner_id"], practice)
    except AppError as exc:
        raise AppError(ErrorCode.VALIDATION_FAILED, "The current owner doesn't work in that practice; choose a new owner for the move") from exc
    rec = ctx.t("Campaigns").update(campaign_id, {"practice": practice, "moved_from": c["practice"], "owner_id": owner["user_id"],
                                                  "owner_name": owner["name"], "updated_at": now_iso()})
    audit(ctx, user, f"Campaign {campaign_id} moved {c['practice']} → {practice}", "Campaigns", campaign_id, {"reason": reason[:300]})
    if ctx.enqueue:
        for p in (c["practice"], practice):
            ctx.enqueue("refresh_campaign_tabs", {"practice": p})
    return rec


def unlock(ctx: Ctx, user: CurrentUser, campaign_id: str, days: int, reason: str) -> dict[str, Any]:
    user.require(Perm.PLATFORM_ADMIN)
    if len(reason.strip()) < 5 or not (1 <= days <= 30):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Give a reason and 1–30 days")
    c = get_campaign(ctx, user, campaign_id)
    until = (datetime.now(UTC) + timedelta(days=days)).isoformat()
    rec = ctx.t("Campaigns").update(campaign_id, {"unlocked_until": until})
    audit(ctx, user, f"Campaign {campaign_id} unlocked for {days} days", "Campaigns", c["campaign_id"], {"reason": reason[:300]})
    return rec


def intake_state(ctx: Ctx, campaign: dict[str, Any], tab: str) -> str:
    """'ok' | 'blocked' | 'correction' (needs approval) | 'locked' — spec §4.3."""
    status = campaign.get("status")
    if status == "Cancelled":
        return "blocked"
    if status == "Planned":
        return "ok" if tab == "P1_Audience" else "blocked"
    if status in ("Active", "Paused"):
        return "ok"
    if campaign.get("unlocked_until") and campaign["unlocked_until"] > datetime.now(UTC).isoformat():
        return "correction"
    done = campaign.get("completed_at") or ""
    window = int(get_setting(ctx, "correction_window_days"))
    if done and datetime.fromisoformat(done) + timedelta(days=window) > datetime.now(UTC):
        return "correction"
    return "locked"
