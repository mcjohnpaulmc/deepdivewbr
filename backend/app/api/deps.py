"""Request dependencies: context, signed-session authentication, CSRF and permission guards.

Deny by default: every route must depend on ``guard(...)`` or ``public``; the
app refuses to start otherwise (see ``app.main``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, Request

from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode
from app.core.security import SessionManager, Signer, constant_eq
from app.services.common import Ctx
from app.services.users import load_current

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_COOKIE = "ci_csrf"


def get_ctx(request: Request) -> Ctx:
    ctx: Ctx = request.app.state.ctx
    return ctx


def sessions(ctx: Ctx) -> SessionManager:
    return SessionManager(ctx.settings.session_secret.get_secret_value(), ctx.settings.session_ttl_minutes,
                          ctx.settings.session_secret_previous.get_secret_value())


def oauth_signer(ctx: Ctx) -> Signer:
    return Signer(ctx.settings.session_secret.get_secret_value(), "oauth", ctx.settings.session_secret_previous.get_secret_value())


def idle_key(csrf: str) -> str:
    return "idle:" + hashlib.sha256(csrf.encode()).hexdigest()


def start_session_clock(ctx: Ctx, csrf: str) -> None:
    """Register a new session; it stays valid only while requests keep arriving within the idle window."""
    ctx.kv.set(idle_key(csrf), "1", ttl_s=ctx.settings.session_idle_minutes * 60)


def _origin_ok(request: Request, ctx: Ctx) -> bool:
    origin = request.headers.get("origin") or ""
    if not origin:
        ref = request.headers.get("referer") or ""
        origin = f"{urlsplit(ref).scheme}://{urlsplit(ref).netloc}" if ref else ""
    expected = urlsplit(ctx.settings.base_url)
    # Browsers always send Origin or Referer on state-changing requests, so a request with neither is refused.
    return bool(origin) and origin == f"{expected.scheme}://{expected.netloc}"


def revoked_key(csrf: str) -> str:
    return "revoked:" + hashlib.sha256(csrf.encode()).hexdigest()


DEMO_USER_ID = "USR-000001"  # Platform Admin seed user; used only when CI_DEV_MODE skips sign-in entirely.


def current_user(request: Request, ctx: Ctx = Depends(get_ctx)) -> CurrentUser:
    if ctx.settings.dev_mode and not ctx.settings.is_production:
        demo = ctx.t("Users").get(DEMO_USER_ID)
        if demo is not None:
            user = load_current(ctx, demo["user_id"], demo["session_version"], session_id="dev-demo")
            request.state.user = user
            return user
    token = request.cookies.get(ctx.settings.session_cookie_name, "")
    if not token:
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Please sign in")
    claims = sessions(ctx).verify(token)
    if ctx.kv.get(revoked_key(claims.csrf)):
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "You signed out; please sign in again")
    if not ctx.kv.get(idle_key(claims.csrf)):
        raise AppError(ErrorCode.NOT_AUTHENTICATED, "Your session timed out; please sign in again")
    ctx.kv.set(idle_key(claims.csrf), "1", ttl_s=ctx.settings.session_idle_minutes * 60)  # slide the idle window
    if request.method not in SAFE_METHODS:
        if not _origin_ok(request, ctx):
            raise AppError(ErrorCode.CSRF_FAILED, "Request origin not allowed")
        if not constant_eq(request.headers.get("x-csrf-token", ""), claims.csrf):
            raise AppError(ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token; reload the page")
    user = load_current(ctx, claims.user_id, claims.session_version, session_id=claims.csrf[:12])
    request.state.user = user
    return user


def guard(*perms: Perm) -> Callable[..., CurrentUser]:
    def dep(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        for p in perms:
            user.require(p)
        return user

    dep._ci_guard = True  # type: ignore[attr-defined]
    return dep


def _public() -> None:
    return None


_public._ci_guard = True  # type: ignore[attr-defined]
public = Depends(_public)


def unguarded(routes: list[Any]) -> list[str]:
    missing = []
    for r in routes:
        dependant = getattr(r, "dependant", None)
        if dependant is None:
            continue
        calls = []
        stack = list(dependant.dependencies)
        while stack:
            d = stack.pop()
            calls.append(d.call)
            stack.extend(d.dependencies)
        if not any(getattr(c, "_ci_guard", False) for c in calls):
            missing.append(getattr(r, "path", "?"))
    return missing


def rate(ctx: Ctx, key: str, limit: int, window_s: int = 60) -> None:
    ctx.kv.hit(key, limit, window_s)


def client_ip(request: Request) -> str:
    # Our proxy (IIS, the ALB, or whatever fronts this app) sets the connecting client's
    # address as the LAST X-Forwarded-For entry, replacing anything the client sent;
    # earlier entries can be forged by the client, so they are ignored.
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else ""))[:64]
