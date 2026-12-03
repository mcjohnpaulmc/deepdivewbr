"""Google sign-in (OAuth 2.0 authorization code + PKCE, OpenID Connect) and the current user.

Flow: /auth/google/start sets a short-lived signed cookie holding state, nonce
and the PKCE verifier, then redirects to Google (hd = Mobius domain). The
callback checks state, exchanges the code server-side, verifies the ID token
(signature, audience, issuer, expiry, nonce, hd, verified email), then only
lets invited users in. Sessions are HttpOnly, SameSite=Lax, Secure on https.
"""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.api.deps import CSRF_COOKIE, client_ip, current_user, get_ctx, idle_key, oauth_signer, public, revoked_key, sessions, start_session_clock
from app.auth.access import CurrentUser
from app.core.errors import AppError, ErrorCode, envelope
from app.core.security import pkce_pair
from app.services import telemetry
from app.services.common import Ctx, get_setting
from app.services.reports import WIDGETS, widgets_for
from app.services.users import complete_sign_in, public_user

router = APIRouter(tags=["auth"])
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"  # noqa: S105  # nosec B105 - URL, not a secret
STATE_COOKIE = "ci_oauth"


def _redirect_uri(ctx: Ctx) -> str:
    return ctx.settings.base_url.rstrip("/") + "/api/v1/auth/google/callback"


def _set_session(ctx: Ctx, resp: Any, user: dict[str, Any]) -> None:
    token, csrf = sessions(ctx).issue(user["user_id"], int(user["session_version"]))
    start_session_clock(ctx, csrf)
    secure = ctx.settings.cookie_secure
    resp.set_cookie(ctx.settings.session_cookie_name, token, httponly=True, secure=secure, samesite="lax", path="/",
                    max_age=ctx.settings.session_ttl_minutes * 60)
    resp.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=secure, samesite="strict", path="/", max_age=ctx.settings.session_ttl_minutes * 60)


@router.get("/auth/google/start", dependencies=[public])
def google_start(request: Request, ctx: Ctx = Depends(get_ctx)) -> RedirectResponse:
    ctx.kv.hit(f"auth:{client_ip(request)}", 30, 60)
    if not ctx.settings.google_client_id:
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Google sign-in is not configured")
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    params = {"client_id": ctx.settings.google_client_id, "redirect_uri": _redirect_uri(ctx), "response_type": "code", "scope": "openid email profile",
              "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", "hd": ctx.settings.allowed_email_domain,
              "prompt": "select_account"}
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=302)
    cookie = oauth_signer(ctx).sign({"s": state, "n": nonce, "v": verifier}, 600)
    resp.set_cookie(STATE_COOKIE, cookie, httponly=True, secure=ctx.settings.cookie_secure, samesite="lax", path="/api/v1/auth", max_age=600)
    return resp


@router.get("/auth/google/callback", dependencies=[public])
def google_callback(request: Request, code: str = "", state: str = "", error: str = "", ctx: Ctx = Depends(get_ctx)) -> RedirectResponse:
    ip, ua = client_ip(request), request.headers.get("user-agent", "")
    ctx.kv.hit(f"auth:{ip}", 30, 60)
    fail = RedirectResponse("/app/?signin=failed", status_code=302)
    fail.delete_cookie(STATE_COOKIE, path="/api/v1/auth")
    raw = request.cookies.get(STATE_COOKIE, "")
    if error or not code or not raw:
        telemetry.record(ctx, None, "Authentication", "Sign-in failed (cancelled or missing state)", outcome="Denied", ip=ip, ua=ua)
        return fail
    try:
        st = oauth_signer(ctx).verify(raw)
        if not secrets.compare_digest(str(st["s"]), state):
            raise AppError(ErrorCode.NOT_AUTHENTICATED, "State mismatch")
        token = _exchange(ctx, code, str(st["v"]))
        claims = _verify_id_token(ctx, token)
        if not secrets.compare_digest(str(claims.get("nonce", "")), str(st["n"])):
            raise AppError(ErrorCode.NOT_AUTHENTICATED, "Nonce mismatch")
        email = str(claims.get("email", "")).lower()
        if not claims.get("email_verified") or claims.get("hd") != ctx.settings.allowed_email_domain or not email.endswith("@" + ctx.settings.allowed_email_domain):
            raise AppError(ErrorCode.NOT_AUTHENTICATED, "Only verified accounts on the Mobius domain can sign in")
        user = complete_sign_in(ctx, email, str(claims.get("name", "")), str(claims.get("sub", "")))
    except AppError as exc:
        outcome = "Pending" if exc.code is ErrorCode.ACCOUNT_NOT_INVITED else "Denied"
        telemetry.record(ctx, None, "Authentication", f"Sign-in refused: {exc.message}", outcome=outcome, ip=ip, ua=ua,
                         email=locals().get("email", ""))
        target = "/app/?access=pending" if exc.code is ErrorCode.ACCOUNT_NOT_INVITED else "/app/?signin=failed"
        resp = RedirectResponse(target, status_code=302)
        resp.delete_cookie(STATE_COOKIE, path="/api/v1/auth")
        return resp
    resp = RedirectResponse("/app/", status_code=302)
    resp.delete_cookie(STATE_COOKIE, path="/api/v1/auth")
    _set_session(ctx, resp, user)
    from app.services.users import _user_to_current

    telemetry.record(ctx, _user_to_current(user), "Authentication", "Signed in with Google", ip=ip, ua=ua)
    return resp


def _exchange(ctx: Ctx, code: str, verifier: str) -> str:  # pragma: no cover - network
    data = {"code": code, "client_id": ctx.settings.google_client_id, "client_secret": ctx.settings.google_client_secret.get_secret_value(),
            "redirect_uri": _redirect_uri(ctx), "grant_type": "authorization_code", "code_verifier": verifier}
    with httpx.Client(timeout=15, trust_env=False) as http:
        r = http.post(GOOGLE_TOKEN, data=data)
    if r.status_code != 200:
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Google sign-in failed")
    return str(r.json().get("id_token", ""))


def _verify_id_token(ctx: Ctx, id_token: str) -> dict[str, Any]:  # pragma: no cover - network
    from google.auth.transport import requests as g_requests
    from google.oauth2 import id_token as g_id

    try:
        claims: dict[str, Any] = g_id.verify_oauth2_token(id_token, g_requests.Request(), ctx.settings.google_client_id, clock_skew_in_seconds=10)
    except ValueError as exc:
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Invalid Google token") from exc
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Invalid token issuer")
    return claims


@router.post("/auth/logout")
def logout(request: Request, user: CurrentUser = Depends(current_user), ctx: Ctx = Depends(get_ctx)) -> Any:
    from fastapi.responses import JSONResponse

    telemetry.record(ctx, user, "Authentication", "Signed out", ip=client_ip(request), ua=request.headers.get("user-agent", ""))
    # Revoke this session token server-side so a copied cookie stops working now, not when it expires.
    claims = sessions(ctx).verify(request.cookies.get(ctx.settings.session_cookie_name, ""))
    ctx.kv.set(revoked_key(claims.csrf), "1", ttl_s=ctx.settings.session_ttl_minutes * 60 + 60)
    ctx.kv.delete(idle_key(claims.csrf))
    resp = JSONResponse(envelope({"signed_out": True}))
    resp.delete_cookie(ctx.settings.session_cookie_name, path="/")
    resp.delete_cookie(CSRF_COOKIE, path="/")
    return resp


@router.get("/me")
def me(user: CurrentUser = Depends(current_user), ctx: Ctx = Depends(get_ctx)) -> dict[str, Any]:
    u = ctx.t("Users").get(user.user_id) or {}
    practices = [{"code": p["code"], "name": p["name"], "active": p["active"]} for p in ctx.t("Practices").find() if user.has_practice(p["code"])]
    perms = sorted(p.value for p in __import__("app.auth.access", fromlist=["Perm"]).Perm if user.can(p))
    return envelope({**public_user(u), "permissions": perms, "practices_detail": practices, "landing": user.landing,
                     "widgets": widgets_for(ctx, user.role), "widget_names": {w["id"]: w["name"] for w in WIDGETS},
                     "sees_sensitive": user.sees_sensitive, "timezone": ctx.settings.timezone,
                     "notification_preview": get_setting(ctx, "notification_delivery").get("friday_time")})


# ------------------------------------------------------------------ local development only
@router.get("/auth/dev", dependencies=[public], include_in_schema=False)
def dev_login_page(ctx: Ctx = Depends(get_ctx)) -> HTMLResponse:
    if not ctx.settings.dev_mode or ctx.settings.is_production:
        raise AppError(ErrorCode.NOT_FOUND, "Not found")
    import html

    users = ctx.t("Users").find(lambda u: u["status"] != "Deactivated")
    links = "".join(f"<li><form method='post' action='/api/v1/auth/dev'><input type='hidden' name='user_id' value='{html.escape(u['user_id'])}'>"
                    f"<button>{html.escape(u['name'])} · {html.escape(u['role'])}</button></form></li>" for u in users)
    return HTMLResponse(f"<!doctype html><title>Dev sign-in</title><h2>Local development sign-in</h2><p>Disabled outside development.</p><ul>{links}</ul>")


@router.post("/auth/dev", dependencies=[public], include_in_schema=False)
async def dev_login(request: Request, ctx: Ctx = Depends(get_ctx)) -> RedirectResponse:
    if not ctx.settings.dev_mode or ctx.settings.is_production:
        raise AppError(ErrorCode.NOT_FOUND, "Not found")
    form = await request.form()
    u = ctx.t("Users").get(str(form.get("user_id", "")))
    if u is None:
        raise AppError(ErrorCode.NOT_FOUND, "User not found")
    if u["status"] == "Invited":
        u = ctx.t("Users").update(u["user_id"], {"status": "Active"})
    resp = RedirectResponse("/app/", status_code=303)
    _set_session(ctx, resp, u)
    return resp
