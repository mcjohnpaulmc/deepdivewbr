"""Users, practices, sign-in completion and access requests (spec §4.1)."""

from __future__ import annotations

import re
from typing import Any

from app.auth.access import ALL, CurrentUser, Perm, Role, validate_practice_assignment
from app.core.errors import AppError, ErrorCode
from app.services.common import Ctx, audit, new_id
from app.store.tables import now_iso

EMAIL = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")
CODE = re.compile(r"^[A-Z0-9]{3}$")
DEFAULT_PRACTICES = [("TMB", "TechMobius"), ("RET", "Retail"), ("REA", "Real Estate"), ("POI", "POI"), ("DSV", "Data Services"),
                     ("DIG", "Digitization"), ("P2M", "P2M")]


# ------------------------------------------------------------------ practices
def active_practice_codes(ctx: Ctx) -> list[str]:
    return [p["code"] for p in ctx.t("Practices").find(lambda p: bool(p.get("active")))]


def ensure_default_practices(ctx: Ctx) -> None:
    table = ctx.t("Practices")
    existing = {p["code"] for p in table.find()}
    missing = [{"code": c, "name": n, "description": "", "lead_user_ids": [], "active": True, "created_at": now_iso()}
               for c, n in DEFAULT_PRACTICES if c not in existing]
    if missing:
        table.insert_many(missing)


def list_practices(ctx: Ctx) -> list[dict[str, Any]]:
    campaigns = ctx.t("Campaigns").find()
    out = []
    for p in sorted(ctx.t("Practices").find(), key=lambda r: r.get("created_at") or ""):
        p["campaigns"] = sum(1 for c in campaigns if c["practice"] == p["code"])
        p["code_locked"] = p["campaigns"] > 0
        out.append(p)
    return out


def add_practice(ctx: Ctx, user: CurrentUser, name: str, code: str, description: str, lead_user_ids: list[str]) -> dict[str, Any]:
    user.require(Perm.BUSINESS_SETTINGS)
    code, name = code.strip().upper(), name.strip()
    if not CODE.match(code) or not (2 <= len(name) <= 60):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Enter a name (2–60 characters) and a 3-character code")
    table = ctx.t("Practices")
    with ctx.kv.lock("practices"):
        if any(p["code"] == code or p["name"].lower() == name.lower() for p in table.find()):
            raise AppError(ErrorCode.CONFLICT, "That practice name or code already exists")
        rec = table.insert({"code": code, "name": name, "description": description[:300], "lead_user_ids": [],
                            "active": True, "created_at": now_iso()})
    audit(ctx, user, f"Practice added: {name} ({code})", "Practices", code)
    return rec


def update_practice(ctx: Ctx, user: CurrentUser, code: str, changes: dict[str, Any]) -> dict[str, Any]:
    user.require(Perm.BUSINESS_SETTINGS)
    table = ctx.t("Practices")
    p = table.get(code)
    if p is None:
        raise AppError(ErrorCode.NOT_FOUND, "Practice not found")
    allowed: dict[str, Any] = {}
    if "name" in changes:
        name = str(changes["name"]).strip()
        if not (2 <= len(name) <= 60) or any(o["name"].lower() == name.lower() and o["code"] != code for o in table.find()):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Enter a unique name of 2–60 characters")
        allowed["name"] = name
    if "description" in changes:
        allowed["description"] = str(changes["description"])[:300]
    if "lead_user_ids" in changes:
        allowed["lead_user_ids"] = _check_leads(ctx, code, changes["lead_user_ids"])
    if "active" in changes:
        allowed["active"] = bool(changes["active"])
    rec = table.update(code, allowed)
    audit(ctx, user, f"Practice updated: {code}", "Practices", code, allowed)
    if "lead_user_ids" in allowed and allowed["lead_user_ids"] != (p.get("lead_user_ids") or []) and ctx.enqueue:
        ctx.enqueue("reconcile_leads", {"practice": code, "old": p.get("lead_user_ids") or [], "new": allowed["lead_user_ids"]})
    return rec


def _check_leads(ctx: Ctx, code: str, ids: list[Any]) -> list[str]:
    """Leads read every member's sheet, so each must be an active user who already has access to the practice."""
    out = []
    for i in [str(x) for x in ids][:5]:
        u = ctx.t("Users").get(i)
        if u is None or u["status"] != "Active" or not _user_to_current(u).has_practice(code):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Each practice lead must be an active user with access to the practice")
        out.append(i)
    return out


# ------------------------------------------------------------------ users
def _user_to_current(u: dict[str, Any], session_id: str = "") -> CurrentUser:
    pr = u.get("practices")
    practices: tuple[str, ...] | str = ALL if pr == ALL else tuple(pr or ())
    return CurrentUser(u["user_id"], u["email"], u.get("name") or u["email"], Role(u["role"]), practices, u.get("team") or "",
                       bool(u.get("sensitive")), int(u.get("session_version") or 0), session_id)


def load_current(ctx: Ctx, user_id: str, session_version: int, session_id: str = "") -> CurrentUser:
    u = ctx.t("Users").get(user_id)
    if u is None or u.get("status") != "Active" or int(u.get("session_version") or 0) != session_version:
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Please sign in again")
    return _user_to_current(u, session_id)


def find_by_email(ctx: Ctx, email: str) -> dict[str, Any] | None:
    rows = ctx.t("Users").find(lambda u: u["email"] == email.lower())
    return rows[0] if rows else None


def invite_user(ctx: Ctx, admin: CurrentUser, email: str, name: str, role: str, practices: list[str] | str, team: str,
                team_lead: bool, sensitive: bool) -> dict[str, Any]:
    admin.require(Perm.PLATFORM_ADMIN)
    email = email.strip().lower()
    if not EMAIL.match(email) or not email.endswith("@" + ctx.settings.allowed_email_domain):
        raise AppError(ErrorCode.VALIDATION_FAILED, f"Use a Google Workspace email on {ctx.settings.allowed_email_domain}")
    try:
        r = Role(role)
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Unknown role") from exc
    pr = validate_practice_assignment(r, practices, set(active_practice_codes(ctx)))
    with ctx.kv.lock("users"):
        if find_by_email(ctx, email):
            raise AppError(ErrorCode.CONFLICT, "A user with this email already exists")
        rec = ctx.t("Users").insert({
            "user_id": new_id(ctx, "USR"), "email": email, "name": name.strip()[:80] or email.split("@")[0], "role": r.value,
            "practices": pr, "team": team.strip()[:60], "team_lead": bool(team_lead), "sensitive": bool(sensitive), "status": "Invited",
            "google_sub": "", "session_version": 1, "created_at": now_iso(), "created_by": admin.user_id, "last_login_at": "",
        })
    for req in ctx.t("Access_Requests").find(lambda q: q["email"] == email and q["status"] == "Pending"):
        ctx.t("Access_Requests").update(req["request_id"], {"status": "Granted", "decided_by": admin.user_id})
    audit(ctx, admin, f"User invited: {email} ({r.value})", "Users", rec["user_id"], {"practices": pr})
    if ctx.enqueue:
        ctx.enqueue("welcome_email", {"user_id": rec["user_id"]})
        if _current_for(rec).sheet_practices(active_practice_codes(ctx)):
            ctx.enqueue("provision_sheets", {"user_id": rec["user_id"]})
    return rec


def _current_for(u: dict[str, Any]) -> CurrentUser:
    return _user_to_current(u)


def update_user(ctx: Ctx, admin: CurrentUser, user_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    admin.require(Perm.PLATFORM_ADMIN)
    table = ctx.t("Users")
    u = table.get(user_id)
    if u is None:
        raise AppError(ErrorCode.NOT_FOUND, "User not found")
    if user_id == admin.user_id and ("role" in changes or changes.get("status") == "Deactivated"):
        raise AppError(ErrorCode.NOT_PERMITTED, "You can't change your own role or deactivate yourself")
    upd: dict[str, Any] = {}
    role = Role(changes.get("role", u["role"]))
    if "role" in changes or "practices" in changes:
        upd["role"] = role.value
        upd["practices"] = validate_practice_assignment(role, changes.get("practices", u["practices"]), set(active_practice_codes(ctx)))
    for k in ("team", "name"):
        if k in changes:
            upd[k] = str(changes[k]).strip()[:80]
    for k in ("team_lead", "sensitive"):
        if k in changes:
            upd[k] = bool(changes[k])
    if "status" in changes:
        if changes["status"] not in ("Active", "Deactivated"):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Status must be Active or Deactivated")
        if changes["status"] == "Active" and u["status"] == "Invited":
            raise AppError(ErrorCode.VALIDATION_FAILED, "Invited users become active when they first sign in")
        upd["status"] = changes["status"]
    if upd:
        upd["session_version"] = int(u.get("session_version") or 0) + 1  # ends existing sessions immediately
        u = table.update(user_id, upd)
        audit(ctx, admin, f"User updated: {u['email']}", "Users", user_id, {k: v for k, v in upd.items() if k != "session_version"})
        if ctx.enqueue and ("practices" in upd or "role" in upd or "status" in upd):
            ctx.enqueue("provision_sheets", {"user_id": user_id})
        _drop_stale_lead_roles(ctx, u)
    return u


def _drop_stale_lead_roles(ctx: Ctx, u: dict[str, Any]) -> None:
    """A deactivated user, or one who lost a practice, stops being that practice's lead and loses lead access to its sheets."""
    cu = _user_to_current(u)
    for p in ctx.t("Practices").find(lambda p: u["user_id"] in (p.get("lead_user_ids") or [])):
        if u["status"] == "Active" and cu.has_practice(p["code"]):
            continue
        old = list(p.get("lead_user_ids") or [])
        new = [i for i in old if i != u["user_id"]]
        ctx.t("Practices").update(p["code"], {"lead_user_ids": new})
        if ctx.enqueue:
            ctx.enqueue("reconcile_leads", {"practice": p["code"], "old": old, "new": new})


def complete_sign_in(ctx: Ctx, email: str, name: str, google_sub: str) -> dict[str, Any]:
    """Called after the Google ID token is verified. Only invited users get in; the Google account is pinned on first use."""
    u = find_by_email(ctx, email)
    if u is None or u.get("status") == "Deactivated":
        with ctx.kv.lock("access-requests"):
            pending = ctx.t("Access_Requests").find(lambda q: q["email"] == email and q["status"] == "Pending")
            if not pending and u is None:
                ctx.t("Access_Requests").insert({"request_id": new_id(ctx, "ACR"), "email": email, "name": name[:80],
                                                 "requested_at": now_iso(), "status": "Pending", "decided_by": ""})
        raise AppError(ErrorCode.ACCOUNT_NOT_INVITED, "Access pending: an administrator needs to add your account")
    if u.get("google_sub") and u["google_sub"] != google_sub:
        raise AppError(ErrorCode.GOOGLE_ACCOUNT_MISMATCH, "This Google account doesn't match the one registered for this user")
    changes: dict[str, Any] = {"last_login_at": now_iso()}
    if not u.get("google_sub"):
        changes["google_sub"] = google_sub
    if u["status"] == "Invited":
        changes["status"] = "Active"
        if name and (not u.get("name") or u["name"] == email.split("@")[0]):
            changes["name"] = name[:80]
    return ctx.t("Users").update(u["user_id"], changes)


def ensure_first_admin(ctx: Ctx, email: str) -> dict[str, Any]:
    """Bootstrap: create the first Administrator (used by the deploy script)."""
    existing = find_by_email(ctx, email)
    if existing:
        return existing
    return ctx.t("Users").insert({
        "user_id": new_id(ctx, "USR"), "email": email.lower(), "name": email.split("@")[0], "role": Role.ADMIN.value, "practices": ALL,
        "team": "Platform", "team_lead": False, "sensitive": True, "status": "Invited", "google_sub": "", "session_version": 1,
        "created_at": now_iso(), "created_by": "bootstrap", "last_login_at": "",
    })


def public_user(u: dict[str, Any]) -> dict[str, Any]:
    return {k: u.get(k) for k in ("user_id", "email", "name", "role", "practices", "team", "team_lead", "sensitive", "status", "last_login_at",
                                  "created_at")}
