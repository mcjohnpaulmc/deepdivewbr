"""Roles, permissions and campaign scope (spec v1.6 §4.1).

This module is the single source of truth for who may do what. Every API route
declares ``require(Perm.X)`` (or is explicitly public); the app refuses to
start otherwise. Campaign scope = role rule ∩ practice access, applied on the
server for every read, search, export, notification and sheet sync.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.core.errors import AppError, ErrorCode

ALL = "ALL"


class Role(StrEnum):
    SALES = "Sales"
    MARKETING = "Marketing"
    P2M = "P2M"
    SBH = "Sales / Business Head"
    ADMIN = "Administrator"


class Perm(StrEnum):
    VIEW = "view"
    CREATE_CAMPAIGN = "create_campaign"
    EDIT_CAMPAIGN = "edit_campaign"
    OWN_SHEET = "own_sheet"
    LINK_SOURCES = "link_sources"
    FILE_UPLOAD = "file_upload"
    OVERRIDE = "override"
    HYPOTHESES = "hypotheses"
    OVERRIDE_HYPOTHESIS = "override_hypothesis"
    BULK_AI = "bulk_ai"
    APPROVE_CORRECTIONS = "approve_corrections"
    DECIDE = "decide"
    MOVE_PRACTICE = "move_practice"
    BUSINESS_SETTINGS = "business_settings"
    READ_BUSINESS_SETTINGS = "read_business_settings"
    AI_COST_READ = "ai_cost_read"
    AI_COST_ADMIN = "ai_cost_admin"
    TELEMETRY = "telemetry"
    PLATFORM_ADMIN = "platform_admin"
    SENSITIVE_DEFAULT = "sensitive_default"


_S, _M, _P, _B, _A = Role.SALES, Role.MARKETING, Role.P2M, Role.SBH, Role.ADMIN
MATRIX: dict[Perm, set[Role]] = {
    Perm.VIEW: {_S, _M, _P, _B, _A},
    Perm.CREATE_CAMPAIGN: {_S, _M, _P, _A},
    Perm.EDIT_CAMPAIGN: {_S, _M, _P, _A},
    Perm.OWN_SHEET: {_S, _M, _P},
    Perm.LINK_SOURCES: {_S, _M, _P, _A},
    Perm.FILE_UPLOAD: {_P, _A},
    Perm.OVERRIDE: {_S, _M, _P, _A},
    Perm.HYPOTHESES: {_S, _M, _P, _A},
    Perm.OVERRIDE_HYPOTHESIS: {_S, _M, _P, _A},
    Perm.BULK_AI: {_P, _A},
    Perm.APPROVE_CORRECTIONS: {_P, _A},
    Perm.DECIDE: {_P, _B},
    Perm.MOVE_PRACTICE: {_P, _A},
    Perm.BUSINESS_SETTINGS: {_P},
    Perm.READ_BUSINESS_SETTINGS: {_P, _A},
    Perm.AI_COST_READ: {_P, _A},
    Perm.AI_COST_ADMIN: {_A},
    Perm.TELEMETRY: {_A},
    Perm.PLATFORM_ADMIN: {_A},
    Perm.SENSITIVE_DEFAULT: {_P, _A},
}

LANDING = {_S: "exec", _M: "exec", _P: "intel", _B: "lead", _A: "admin"}
ALL_PRACTICE_ROLES = {_P, _A}  # fixed: all practices


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    email: str
    name: str
    role: Role
    practices: tuple[str, ...] | str  # tuple of practice codes, or ALL
    team: str
    sensitive: bool
    session_version: int
    session_id: str = ""

    def can(self, perm: Perm) -> bool:
        return self.role in MATRIX[perm]

    def require(self, perm: Perm) -> None:
        if not self.can(perm):
            raise AppError(ErrorCode.NOT_PERMITTED, "You don't have permission to do this")

    @property
    def all_practices(self) -> bool:
        return self.practices == ALL or self.role in ALL_PRACTICE_ROLES

    def has_practice(self, code: str) -> bool:
        return self.all_practices or code in self.practices

    def sheet_practices(self, active_codes: list[str]) -> list[str]:
        """Practices for which this user keeps a data sheet: Sales one, Marketing each assigned, P2M the P2M practice."""
        if self.role is Role.P2M:
            return ["P2M"] if "P2M" in active_codes else []
        if self.role in (Role.SALES, Role.MARKETING) and self.practices != ALL:
            return [p for p in self.practices if p in active_codes]
        return []

    @property
    def sees_sensitive(self) -> bool:
        return self.sensitive or self.can(Perm.SENSITIVE_DEFAULT)

    @property
    def landing(self) -> str:
        return LANDING[self.role]


def in_scope(user: CurrentUser, campaign: dict[str, Any]) -> bool:
    return bool(campaign) and user.has_practice(str(campaign.get("practice", "")))


def validate_practice_assignment(role: Role, practices: list[str] | str, active_codes: set[str]) -> list[str] | str:
    """Enforce the v1.6 rules: Sales exactly one; Marketing one or more; P2M/Admin all; SBH selected or all."""
    if role in ALL_PRACTICE_ROLES:
        return ALL
    if practices == ALL:
        if role is Role.SBH:
            return ALL
        raise AppError(ErrorCode.VALIDATION_FAILED, f"{role} users must be given specific practices")
    chosen = sorted(set(practices))
    unknown = [p for p in chosen if p not in active_codes]
    if unknown:
        raise AppError(ErrorCode.PRACTICE_INACTIVE, f"Unknown or inactive practice(s): {', '.join(unknown)}")
    if role is Role.SALES and len(chosen) != 1:
        raise AppError(ErrorCode.SALES_SINGLE_PRACTICE, "A Sales user belongs to exactly one practice")
    if not chosen:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Choose at least one practice")
    return chosen
