"""Standard error codes and the response envelope used by every endpoint."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_var

log = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    NOT_AUTHENTICATED = "NOT_AUTHENTICATED"
    NOT_PERMITTED = "NOT_PERMITTED"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    CONFLICT = "CONFLICT"
    CAMPAIGN_STATUS_BLOCKS_UPLOAD = "CAMPAIGN_STATUS_BLOCKS_UPLOAD"
    CORRECTION_APPROVAL_REQUIRED = "CORRECTION_APPROVAL_REQUIRED"
    CAMPAIGN_LOCKED = "CAMPAIGN_LOCKED"
    INVALID_STATUS_TRANSITION = "INVALID_STATUS_TRANSITION"
    FILE_TYPE_NOT_ALLOWED = "FILE_TYPE_NOT_ALLOWED"
    FILE_TYPE_MISMATCH = "FILE_TYPE_MISMATCH"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_REJECTED = "FILE_REJECTED"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    BUDGET_HARD_STOP = "BUDGET_HARD_STOP"
    AI_OUTPUT_INVALID = "AI_OUTPUT_INVALID"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    CSRF_FAILED = "CSRF_FAILED"
    DUPLICATE_HYPOTHESIS = "DUPLICATE_HYPOTHESIS"
    OVERRIDE_REASON_REQUIRED = "OVERRIDE_REASON_REQUIRED"
    GOOGLE_FILE_NOT_ACCESSIBLE = "GOOGLE_FILE_NOT_ACCESSIBLE"
    GOOGLE_FILE_WRONG_TYPE = "GOOGLE_FILE_WRONG_TYPE"
    SHEET_TEMPLATE_MISMATCH = "SHEET_TEMPLATE_MISMATCH"
    ACCOUNT_NOT_INVITED = "ACCOUNT_NOT_INVITED"
    GOOGLE_ACCOUNT_MISMATCH = "GOOGLE_ACCOUNT_MISMATCH"
    PRACTICE_INACTIVE = "PRACTICE_INACTIVE"
    PRACTICE_CODE_IN_USE = "PRACTICE_CODE_IN_USE"
    PRACTICE_NOT_IN_ACCESS = "PRACTICE_NOT_IN_ACCESS"
    CAMPAIGN_NAME_NOT_UNIQUE = "CAMPAIGN_NAME_NOT_UNIQUE"
    SALES_SINGLE_PRACTICE = "SALES_SINGLE_PRACTICE"
    LINK_NOT_PUBLIC = "LINK_NOT_PUBLIC"
    LINK_FETCH_BLOCKED = "LINK_FETCH_BLOCKED"
    DRIVE_COPY_REQUIRED = "DRIVE_COPY_REQUIRED"


_STATUS = {
    ErrorCode.NOT_AUTHENTICATED: 401,
    ErrorCode.NOT_PERMITTED: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.CONFLICT: 409,
    ErrorCode.CAMPAIGN_STATUS_BLOCKS_UPLOAD: 409,
    ErrorCode.CORRECTION_APPROVAL_REQUIRED: 409,
    ErrorCode.CAMPAIGN_LOCKED: 409,
    ErrorCode.INVALID_STATUS_TRANSITION: 409,
    ErrorCode.FILE_TYPE_NOT_ALLOWED: 415,
    ErrorCode.FILE_TYPE_MISMATCH: 415,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.FILE_REJECTED: 422,
    ErrorCode.CONSENT_REQUIRED: 422,
    ErrorCode.BUDGET_HARD_STOP: 402,
    ErrorCode.AI_OUTPUT_INVALID: 502,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.UPSTREAM_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.CSRF_FAILED: 403,
    ErrorCode.DUPLICATE_HYPOTHESIS: 409,
    ErrorCode.OVERRIDE_REASON_REQUIRED: 422,
    ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE: 422,
    ErrorCode.GOOGLE_FILE_WRONG_TYPE: 422,
    ErrorCode.SHEET_TEMPLATE_MISMATCH: 422,
    ErrorCode.ACCOUNT_NOT_INVITED: 403,
    ErrorCode.GOOGLE_ACCOUNT_MISMATCH: 403,
    ErrorCode.PRACTICE_INACTIVE: 409,
    ErrorCode.PRACTICE_CODE_IN_USE: 409,
    ErrorCode.PRACTICE_NOT_IN_ACCESS: 403,
    ErrorCode.CAMPAIGN_NAME_NOT_UNIQUE: 409,
    ErrorCode.SALES_SINGLE_PRACTICE: 422,
    ErrorCode.LINK_NOT_PUBLIC: 422,
    ErrorCode.LINK_FETCH_BLOCKED: 422,
    ErrorCode.DRIVE_COPY_REQUIRED: 422,
}


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def status(self) -> int:
        return _STATUS[self.code]


def envelope(data: Any = None, meta: dict[str, Any] | None = None, errors: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"data": data, "meta": {"request_id": request_id_var.get(), **(meta or {})}, "errors": errors or []}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        body = envelope(errors=[{"code": exc.code, "message": exc.message, "details": exc.details}])
        return JSONResponse(status_code=exc.status, content=body)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [{"field": ".".join(str(p) for p in e["loc"]), "issue": e["msg"]} for e in exc.errors()]
        body = envelope(errors=[{"code": ErrorCode.VALIDATION_FAILED, "message": "Invalid request", "details": {"fields": fields}}])
        return JSONResponse(status_code=422, content=body)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: ErrorCode.NOT_FOUND, 405: ErrorCode.NOT_FOUND, 413: ErrorCode.FILE_TOO_LARGE}.get(exc.status_code, ErrorCode.VALIDATION_FAILED)
        msg = "Request too large" if exc.status_code == 413 else ("Not found" if exc.status_code in (404, 405) else "Bad request")
        return JSONResponse(status_code=exc.status_code, content=envelope(errors=[{"code": code, "message": msg, "details": {}}]))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        # Full detail goes to the (redacted) log; the client never sees internals.
        log.exception("unhandled_error", exc_info=exc)
        body = envelope(errors=[{"code": ErrorCode.INTERNAL_ERROR, "message": "Something went wrong", "details": {}}])
        return JSONResponse(status_code=500, content=body)
