"""Application factory: middleware, security headers, routes, static web app and the deny-by-default check."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.deps import client_ip, public, unguarded
from app.api.v1 import admin, auth, core
from app.container import get_ctx
from app.core.errors import ErrorCode, envelope, register_error_handlers
from app.core.logging import configure_logging, request_id_var
from app.services import telemetry
from app.services.common import Ctx

# The web app lives in frontend/ at the repo root; the Docker image copies it to /srv/frontend and sets CI_FRONTEND_DIR.
STATIC = Path(os.environ.get("CI_FRONTEND_DIR") or Path(__file__).resolve().parents[2] / "frontend")
API_CSP = "default-src 'none'; frame-ancestors 'none'"
# The web app loads only its own files: no inline scripts or styles, no third-party origins.
WEB_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
           "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
           "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()", "Cross-Origin-Opener-Policy": "same-origin",
           "Cross-Origin-Resource-Policy": "same-origin"}
MAX_JSON_BYTES = 1024 * 1024


class BodyLimit:
    """Pure ASGI guard: caps the streamed request body even when Content-Length is absent (chunked uploads)."""

    def __init__(self, app: Any, json_limit: int, upload_limit: int) -> None:
        self.app, self.json_limit, self.upload_limit = app, json_limit, upload_limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.upload_limit if scope["path"].startswith("/api/v1/uploads/") else self.json_limit
        seen = 0

        async def limited() -> Any:
            nonlocal seen
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > limit:
                    raise StarletteHTTPException(status_code=413, detail="Request too large")
            return msg

        await self.app(scope, limited, send)


def create_app(ctx: Ctx | None = None) -> FastAPI:
    configure_logging()
    ctx = ctx or get_ctx()
    s = ctx.settings
    app = FastAPI(title="Campaign Intelligence API", version="1.6.1", docs_url=None if s.is_production else "/api/docs",
                  redoc_url=None, openapi_url=None if s.is_production else "/api/openapi.json")
    app.state.ctx = ctx
    register_error_handlers(app)
    # Inner to the pipeline middleware so the 413 reaches FastAPI as an HTTPException, not a wrapped task-group error.
    app.add_middleware(BodyLimit, json_limit=MAX_JSON_BYTES, upload_limit=(s.max_upload_mb + 1) * 1024 * 1024)

    @app.middleware("http")
    async def pipeline(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rid_in = request.headers.get("x-request-id", "")
        rid = rid_in if rid_in.isalnum() and len(rid_in) <= 64 else uuid.uuid4().hex
        token = request_id_var.set(rid)
        started = time.monotonic()
        try:
            length = int(request.headers.get("content-length") or 0)
            limit = (s.max_upload_mb + 1) * 1024 * 1024 if request.url.path.startswith("/api/v1/uploads/") else MAX_JSON_BYTES
            if length > limit:
                return JSONResponse(envelope(errors=[{"code": ErrorCode.FILE_TOO_LARGE, "message": "Request too large", "details": {}}]),
                                    status_code=413)
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        path = request.url.path
        response.headers["X-Request-ID"] = rid
        response.headers.update(HEADERS)
        if path.startswith("/api/docs") and not s.is_production:
            response.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                                                           "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data:; "
                                                           "connect-src 'self'; frame-ancestors 'none'")
        elif path.startswith("/api/"):
            response.headers["Content-Security-Policy"] = API_CSP
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Content-Security-Policy"] = WEB_CSP
            response.headers["Cache-Control"] = "no-cache"
        if s.cookie_secure:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        user = getattr(request.state, "user", None)
        cat = telemetry.category_for(path, request.method) if path.startswith("/api/v1/") and user is not None else None
        if cat and not path.startswith("/api/v1/telemetry"):
            telemetry.record(ctx, user, cat, f"{request.method} {path}", route=path, outcome="OK" if response.status_code < 400 else str(response.status_code),
                             duration_ms=int((time.monotonic() - started) * 1000), ip=client_ip(request), ua=request.headers.get("user-agent", ""))
        return response

    api = APIRouter(prefix="/api/v1")

    @api.get("/health", dependencies=[public])
    def health() -> dict[str, object]:
        return envelope({"status": "ok", "version": "1.6.1"})

    @api.get("/health/ready", dependencies=[public])
    def ready(c: Ctx = Depends(lambda: ctx)) -> dict[str, object]:
        c.kv.r.ping()
        return envelope({"status": "ready"})

    for module in (auth, core, admin):
        api.include_router(module.router)
    missing = unguarded(list(api.routes))
    if missing:
        raise RuntimeError(f"Routes without an access rule: {missing}")
    app.include_router(api)

    web = APIRouter()

    @web.get("/", include_in_schema=False, dependencies=[public])
    def home() -> RedirectResponse:
        return RedirectResponse("/app/")

    app.include_router(web)
    if STATIC.is_dir():
        app.mount("/app", StaticFiles(directory=STATIC, html=True), name="app")
    return app


def app_factory() -> FastAPI:  # uvicorn --factory app.main:app_factory
    return create_app()
