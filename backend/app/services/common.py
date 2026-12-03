"""Shared service context: store, Redis, Google, AI, mail; audit; ID sequences; business settings."""

from __future__ import annotations

import copy
import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.ai.metering import Budget, Price, PriceBook
from app.ai.service import AIService
from app.auth.access import CurrentUser, Role
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.kv import KV
from app.store.google import Workspace
from app.store.tables import Store, Table, now_iso


@dataclass
class Ctx:
    settings: Settings
    store: Store
    kv: KV
    ws: Workspace
    ai: AIService
    s3: Any = None  # boto3 S3 client when a bucket is configured
    enqueue: Any = None  # callable(task_name, kwargs) → schedules background work; set by the worker module
    extras: dict[str, Any] = field(default_factory=dict)

    def t(self, name: str) -> Table:
        return self.store.t(name)

    def today(self) -> date:
        return datetime.now(ZoneInfo(self.settings.timezone)).date()

    def now_local(self) -> datetime:
        return datetime.now(ZoneInfo(self.settings.timezone))


SYSTEM = CurrentUser("system", "system", "System", Role.ADMIN, "ALL", "", True, 0)


def require_drive_access(ctx: Ctx, file_id: str, email: str) -> None:
    """Refuse to read a Google file on someone's behalf unless *they* can open it in Drive (checked as them, via delegation).

    The service account may have access to many files; without this check any user could read any of them by pasting an ID.
    The answer is cached briefly per (file, user) to keep Drive calls low.
    """
    if not email:
        raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "No owner to check Google Drive access for")
    key = "acl:" + hashlib.sha256(f"{file_id}|{email.lower()}".encode()).hexdigest()
    cached = ctx.kv.get(key)
    ok = cached == "1" if cached is not None else ctx.ws.user_can_read(file_id, email)
    if cached is None:
        ctx.kv.set(key, "1" if ok else "0", ttl_s=600 if ok else 60)  # a refusal is re-checked soon, so newly shared files work
    if not ok:
        raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, f"{email} can't open this Google file in Drive. Share it with them (or use a file they can open).")


def row_owner_email(ctx: Ctx, row: dict[str, Any]) -> str:
    """Email of the person whose data sheet (or upload) a phase row came from."""
    src = str(row.get("source_id") or "")
    owner = ""
    ds = ctx.t("Data_Sources").get(src) if src else None
    if ds:
        owner = ds["user_id"]
    else:
        up = ctx.t("Uploads").get(src) if src else None
        owner = up["user_id"] if up else ""
    u = ctx.t("Users").get(owner) if owner else None
    return str(u["email"]) if u and u.get("status") == "Active" else ""


def audit(ctx: Ctx, user: CurrentUser, action: str, entity: str = "", entity_id: str = "", detail: dict[str, Any] | None = None) -> None:
    ctx.t("Audit_Log").insert({
        "audit_id": f"AUD-{ctx.kv.incr('seq:audit'):09d}", "at": now_iso(), "user_id": user.user_id, "action": action[:300],
        "entity": entity, "entity_id": entity_id, "detail": detail or {},
    })


def next_seq(ctx: Ctx, seq_key: str) -> int:
    """Durable, gap-tolerant sequence stored in the ID_Sequence table, serialised by a Redis lock."""
    table = ctx.t("ID_Sequence")
    with ctx.kv.lock(f"seq:{seq_key}"):
        row = table.get(seq_key)
        value = int(row["value"] or 0) + 1 if row else 1
        if row:
            table.update(seq_key, {"value": value})
        else:
            table.insert({"seq_key": seq_key, "value": value})
        return value


def new_id(ctx: Ctx, prefix: str, width: int = 6) -> str:
    return f"{prefix}-{next_seq(ctx, prefix):0{width}d}"


# ------------------------------------------------------------------- business settings (P2M)
DEFAULTS: dict[str, Any] = {
    "phase_weights": {"p1": 20, "p2": 30, "p3": 20, "p4": 30},
    "thresholds": {"scale": 80, "optimize": 60, "insufficient_coverage_pct": 50, "gate1_pass": 70, "gate1_watch": 60},  # nosec B105 - not a password
    "p1_weights": {"icp_fit": 30, "decision_maker": 25, "industry_geo": 20, "account_coverage": 15, "completeness": 10},
    "p2_email_weights": {"delivery": 15, "ctr": 25, "positive_reply": 30, "follow_up": 20, "meeting_interest": 10},
    "p2_linkedin_weights": {"acceptance": 25, "positive_response": 30, "follow_up": 15, "meaningful": 15, "meeting_interest": 15},
    "p3_email_weights": {"Subject relevance": 10, "Personalisation": 15, "Value proposition": 20, "CTA": 15, "Follow-up quality": 10,
                         "Response insights": 10, "Linked content": 20},
    "p3_linkedin_weights": {"Personalisation": 15, "Value proposition": 20, "Relevance": 15, "CTA": 15, "Follow-up quality": 10,
                            "Response insights": 5, "Linked content": 20},
    "p4_weights": {"completion": 15, "stakeholder": 15, "pain_point": 20, "solution_fit": 20, "next_step": 15, "poc": 15},
    "benchmarks": {"delivery_pct": 98.0, "ctr_pct": 2.0, "positive_reply_pct": 1.0, "follow_up_pct": 90.0, "meeting_interest_pct": 0.5,
                   "li_acceptance_pct": 30.0, "li_positive_pct": 5.0, "lp_conversion_pct": 8.0, "contacts_per_company": 3.0,
                   "smartlink_view_s": 120.0},
    "recommendation": {"relative_gap_pct": 20, "min_delivered": 100, "min_replies": 20, "max_per_phase": 3},
    "p3_sampling": {"min": 5, "max": 20},
    "correction_window_days": 30,
    "widget_presets": {},  # role → {"order": [...], "visible": [...]}; empty = registry defaults
    "notification_content": {
        "friday_subject": "Update your campaign data sheets by 11:00 today · {fy_week}",
        "friday_intro": "Please update your data sheets for {fy_week} ({week_range}). The app reads them at 14:00 IST today.",
        "hypothesis_subject": "New hypothesis to follow next week · {campaign}",
        "hypothesis_intro": "A new hypothesis was added. Please follow it in {next_fy_week}.",
    },
    "notification_delivery": {"friday_reminder": True, "friday_time": "11:00", "hypothesis_alert": True, "escalation": False,
                              "sync_failure": True, "brief_updated": True, "holidays": []},
    "ai_budget": {"monthly_usd": 400.0, "hard_stop": True},
    "model_prices": [
        {"model": "gpt-4.1", "input_per_m": 2.0, "cached_per_m": 0.5, "output_per_m": 8.0, "effective_from": "2026-01-01"},
        {"model": "gpt-4.1-mini", "input_per_m": 0.4, "cached_per_m": 0.1, "output_per_m": 1.6, "effective_from": "2026-01-01"},
        {"model": "gpt-4o-mini-transcribe", "per_minute": 0.003, "effective_from": "2026-01-01"},
    ],
    "retention": {"telemetry_months": 12, "snapshots_months": 12, "recordings_months": 12},
}
BUSINESS_KEYS = {"phase_weights", "thresholds", "p1_weights", "p2_email_weights", "p2_linkedin_weights", "p3_email_weights",
                 "p3_linkedin_weights", "p4_weights", "benchmarks", "recommendation", "p3_sampling", "correction_window_days",
                 "widget_presets", "notification_content"}
PLATFORM_KEYS = {"notification_delivery", "ai_budget", "model_prices", "retention"}


def get_setting(ctx: Ctx, key: str) -> Any:
    if key not in DEFAULTS:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown setting")
    cache_key = f"setting:{key}"
    row = ctx.t("Settings").get(key)
    value = copy.deepcopy(DEFAULTS[key])
    if row and row.get("value") is not None:
        stored = row["value"]
        if isinstance(value, dict) and isinstance(stored, dict):
            value.update(stored)
        else:
            value = stored
    ctx.extras[cache_key] = value
    return value


def put_setting(ctx: Ctx, user: CurrentUser, key: str, value: Any) -> Any:
    from app.auth.access import Perm

    if key in BUSINESS_KEYS:
        user.require(Perm.BUSINESS_SETTINGS)
    elif key in PLATFORM_KEYS:
        user.require(Perm.PLATFORM_ADMIN)
    else:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown setting")
    _validate_setting(key, value)
    table = ctx.t("Settings")
    with ctx.kv.lock("setting:" + key):
        row = table.get(key)
        version = int(row["version"] or 0) + 1 if row else 1
        rec = {"key": key, "value": value, "version": version, "updated_by": user.user_id, "updated_at": now_iso()}
        if row:
            table.update(key, rec)
        else:
            table.insert(rec)
    audit(ctx, user, f"Setting {key} changed (v{version})", "Settings", key, {"value": value})
    return get_setting(ctx, key)


def _bad(msg: str) -> AppError:
    return AppError(ErrorCode.VALIDATION_FAILED, msg)


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _validate_setting(key: str, value: Any) -> None:
    default = DEFAULTS[key]
    if isinstance(default, dict) and not isinstance(value, dict):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Expected an object")
    if isinstance(default, dict) and key != "widget_presets":
        # Same keys and value types as the defaults: no unknown keys, no strings where numbers are expected, etc.
        unknown = set(value) - set(default)
        if unknown:
            raise _bad(f"Unknown setting fields: {', '.join(sorted(unknown))}")
        for k, v in value.items():
            d = default[k]
            ok = (isinstance(v, bool) if isinstance(d, bool) else _num(v) if _num(d) else isinstance(v, str) if isinstance(d, str)
                  else isinstance(v, list) if isinstance(d, list) else True)
            if not ok:
                raise _bad(f"{k} has the wrong type")
    if key == "benchmarks":
        if not all(0 < v <= (100 if k.endswith("_pct") else 100_000) for k, v in value.items()):
            raise _bad("Benchmarks must be positive (percentages at most 100)")
        if not 90 < value.get("delivery_pct", 98) <= 100:
            raise _bad("Delivery benchmark must be above 90%")
    if key == "recommendation":
        r = {**default, **value}
        if not (1 <= r["relative_gap_pct"] <= 100 and r["min_delivered"] >= 1 and r["min_replies"] >= 1
                and isinstance(r["max_per_phase"], int) and 1 <= r["max_per_phase"] <= 10):
            raise _bad("Recommendation rules are out of range")
    if key == "p3_sampling":
        r = {**default, **value}
        if not (isinstance(r["min"], int) and isinstance(r["max"], int) and 1 <= r["min"] <= r["max"] <= 50):
            raise _bad("Sampling must satisfy 1 ≤ min ≤ max ≤ 50")
    if key == "retention" and not all(isinstance(v, int) and 1 <= v <= 120 for v in value.values()):
        raise _bad("Retention must be 1–120 months")
    if key == "notification_delivery":
        if "friday_time" in value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value["friday_time"]):
            raise _bad("Time must be HH:MM")
        for h in value.get("holidays", []):
            try:
                date.fromisoformat(str(h))
            except ValueError as exc:
                raise _bad(f"Holiday {h!r} is not a YYYY-MM-DD date") from exc
        if len(value.get("holidays", [])) > 60:
            raise _bad("At most 60 holidays")
    if key.endswith("_weights"):
        if not all(isinstance(v, int | float) and 0 <= v <= 100 for v in value.values()):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Weights must be numbers between 0 and 100")
        if round(sum(value.values())) != 100:
            raise AppError(ErrorCode.VALIDATION_FAILED, "Weights must total 100")
        if set(value) != set(default):
            raise AppError(ErrorCode.VALIDATION_FAILED, "Weights must use the existing dimension names")
    if key == "thresholds":
        t = {**default, **value}
        if not (0 < t["optimize"] < t["scale"] <= 100 and 1 <= t["insufficient_coverage_pct"] <= 100 and 0 < t["gate1_watch"] < t["gate1_pass"] <= 100):
            raise _bad("Thresholds must satisfy 0 < optimize < scale ≤ 100, 0 < watch < pass ≤ 100, coverage 1–100")
    if key == "ai_budget" and not (0 < float(value.get("monthly_usd", 0)) <= 1_000_000):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Monthly budget must be positive")
    if key == "correction_window_days" and not (isinstance(value, int) and 0 <= value <= 365):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Correction window must be 0–365 days")
    if key == "model_prices":
        if not isinstance(value, list) or not (1 <= len(value) <= 30):
            raise _bad("Prices must be a list of 1–30 entries")
        for pr in value:
            if not isinstance(pr, dict) or not isinstance(pr.get("model"), str) or not pr["model"] or len(pr["model"]) > 60:
                raise _bad("Each price needs a model name")
            if set(pr) - {"model", "input_per_m", "cached_per_m", "output_per_m", "per_minute", "effective_from"}:
                raise _bad("Unknown price fields")
            if not all(_num(pr[k]) and 0 <= pr[k] <= 1000 for k in ("input_per_m", "cached_per_m", "output_per_m", "per_minute") if k in pr):
                raise _bad("Prices must be numbers between 0 and 1000")
            try:
                date.fromisoformat(str(pr.get("effective_from", "2026-01-01")))
            except ValueError as exc:
                raise _bad("effective_from must be YYYY-MM-DD") from exc
    if key == "notification_content":
        for v in value.values():
            if not isinstance(v, str) or len(v) > 500:
                raise AppError(ErrorCode.VALIDATION_FAILED, "Each text must be at most 500 characters")


def price_book(ctx: Ctx) -> PriceBook:
    prices = []
    for p in get_setting(ctx, "model_prices"):
        prices.append(Price(model=p["model"], input_per_m=float(p.get("input_per_m", 0)), cached_per_m=float(p.get("cached_per_m", 0)),
                            output_per_m=float(p.get("output_per_m", 0)),
                            per_minute=(float(p["per_minute"]) if p.get("per_minute") is not None else None),
                            effective_from=date.fromisoformat(str(p.get("effective_from", "2026-01-01")))))
    return PriceBook(prices)


def budget(ctx: Ctx) -> Budget:
    b = get_setting(ctx, "ai_budget")

    def notify(level: str, pct: float) -> None:
        month = datetime.now(UTC).strftime("%Y-%m")
        if ctx.kv.set_if_absent(f"budget-alert:{month}:{level}", "1", 40 * 24 * 3600) and ctx.enqueue:
            ctx.enqueue("budget_alert", {"level": level, "pct": round(pct * 100, 1)})

    return Budget(ctx.t("AI_Usage_Log"), float(b["monthly_usd"]), bool(b["hard_stop"]), notify)
