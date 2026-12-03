"""Background tasks. Every task is a plain function ``fn(ctx, **kwargs)`` in ``REGISTRY``.

In production a single Celery task (``ci.run``) dispatches by name; locally and
in tests tasks run inline. Only names in the registry can be run.
"""

from __future__ import annotations

import csv
import io
import logging
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.services import content, insights, meetings, notify, sheets, telemetry
from app.services.analysis import compute_campaign
from app.services.common import Ctx, audit, get_setting
from app.store.schema import TABLES

log = logging.getLogger(__name__)
REGISTRY: dict[str, Callable[..., Any]] = {}


def task(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        REGISTRY[name] = fn
        return fn

    return deco


@task("welcome_email")
def _welcome(ctx: Ctx, user_id: str) -> None:
    notify.welcome(ctx, user_id)


@task("provision_sheets")
def _provision(ctx: Ctx, user_id: str) -> list[str]:
    return sheets.provision_for_user(ctx, user_id)


@task("reconcile_leads")
def _leads(ctx: Ctx, practice: str, old: list[str], new: list[str]) -> int:
    return sheets.reconcile_lead_access(ctx, practice, old, new)


@task("refresh_campaign_tabs")
def _refresh(ctx: Ctx, practice: str) -> None:
    sheets.refresh_practice_tabs(ctx, practice)


@task("sync_source")
def _sync(ctx: Ctx, source_id: str, force: bool = False, by: str = "") -> dict[str, Any] | None:
    r = sheets.sync_source(ctx, source_id, force=force)
    return None if r is None else {"run_id": r.run_id, "status": r.status, "counts": r.counts}


@task("sync_all")
def _sync_all(ctx: Ctx, force: bool = False) -> int:
    return sheets.scheduled_sync_all(ctx, force)


@task("define_hypothesis")
def _define(ctx: Ctx, hypothesis_id: str) -> None:
    insights.define_hypothesis(ctx, hypothesis_id)
    insights.evaluate_hypothesis(ctx, hypothesis_id)


@task("hypothesis_alert")
def _hyp_alert(ctx: Ctx, hypothesis_ids: list[str]) -> int:
    return notify.hypothesis_alert(ctx, hypothesis_ids)


@task("sync_failure_alert")
def _sync_fail(ctx: Ctx, source_id: str, message: str) -> None:
    notify.sync_failure(ctx, source_id, message)


@task("budget_alert")
def _budget(ctx: Ctx, level: str, pct: float) -> None:
    notify.budget_alert(ctx, level, pct)


@task("recompute_campaign")
def _recompute(ctx: Ctx, campaign_id: str, revised: bool = False, approved: bool = False) -> dict[str, Any]:
    """Full analysis pipeline for one campaign. AI steps are skipped (not failed) when the budget hard stop applies."""
    notes: list[str] = []
    with ctx.kv.lock(f"recompute:{campaign_id}", ttl_s=1800, wait_s=5):
        for step, fn in (("links", lambda: content.snapshot_and_score_links(ctx, campaign_id)),
                         ("messages", lambda: content.score_messages(ctx, campaign_id, bulk=True, approved=approved)),
                         ("meetings", lambda: meetings.analyse_meetings(ctx, campaign_id)),
                         ("funnel", lambda: content.diagnose_funnel(ctx, campaign_id))):
            try:
                fn()
            except AppError as exc:
                if exc.code is ErrorCode.BUDGET_HARD_STOP:
                    ctx.kv.set(f"ai-blocked:{campaign_id}", str(exc.details.get("estimated_usd", "")), ttl_s=31 * 24 * 3600)
                notes.append(f"{step}: {exc.message}")
        res = compute_campaign(ctx, campaign_id)
        for ph in ("p1", "p2", "p3", "p4"):
            try:
                insights.generate_recommendations(ctx, campaign_id, ph, res["phases"][ph])
            except AppError as exc:
                notes.append(f"recommendations {ph}: {exc.message}")
        for h in ctx.t("Hypotheses").find(lambda h: h["campaign_id"] == campaign_id):
            if (h.get("metric") or {}).get("metric"):
                insights.evaluate_hypothesis(ctx, h["hypothesis_id"])
    return {"campaign_id": campaign_id, "notes": notes}


@task("recompute_all")
def _recompute_all(ctx: Ctx) -> int:
    n = 0
    for c in ctx.t("Campaigns").find(lambda c: c["status"] in ("Active", "Paused", "Planned", "Completed")):
        if ctx.enqueue:
            ctx.enqueue("recompute_campaign", {"campaign_id": c["campaign_id"]})
            n += 1
    return n


@task("friday_reminder")
def _friday(ctx: Ctx) -> int:
    """Runs daily at 11:00 IST: sends on Friday, or on the last working day before a Friday holiday."""
    today = ctx.today()
    holidays = {date.fromisoformat(d) for d in get_setting(ctx, "notification_delivery").get("holidays", []) if _is_date(d)}
    friday = today + timedelta(days=(4 - today.weekday()) % 7)
    send_day = friday
    while send_day in holidays or send_day.weekday() >= 5:
        send_day -= timedelta(days=1)
    return notify.friday_reminder(ctx) if today == send_day else 0


def _is_date(v: str) -> bool:
    try:
        date.fromisoformat(v)
        return True
    except (TypeError, ValueError):
        return False


@task("telemetry_flush")
def _tflush(ctx: Ctx) -> int:
    return telemetry.flush(ctx)


@task("retention")
def _retention(ctx: Ctx) -> dict[str, int]:
    r = get_setting(ctx, "retention")
    removed = ctx.store.telemetry.purge_older_than(int(r["telemetry_months"]))
    cutoff = (ctx.today() - timedelta(days=30 * int(r["snapshots_months"]))).isoformat()
    old = ctx.t("Link_Snapshots").find(lambda s: s["captured_at"] < cutoff)
    for s in old:
        ctx.t("Link_Snapshots").update(s["snapshot_id"], {"text": "", "archived": True})
    return {"telemetry_tabs": removed, "snapshots": len(old)}


@task("admin_digest")
def _digest(ctx: Ctx) -> int:
    from app.auth.access import Role

    alerts = telemetry.detect_alerts(ctx)
    fails = ctx.t("Sync_Runs").find(lambda r: r["status"] == "Failed" and r["started_at"][:10] >= (ctx.today() - timedelta(days=1)).isoformat())
    alerts += [f"Sync failed for {r['source_id']}: {(r.get('errors') or [{}])[0].get('message', '')}" for r in fails]
    if not alerts:
        return 0
    to = [u["email"] for u in ctx.t("Users").find(lambda u: u["status"] == "Active" and u["role"] == Role.ADMIN.value)]
    body = "<p>Items needing attention:</p><ul>" + "".join(f"<li>{notify.e(a)}</li>" for a in alerts[:50]) + "</ul>"
    notify._send(ctx, "admin_digest", to, "Campaign Intelligence – daily admin digest", body, f"digest:{ctx.today().isoformat()}")
    return len(alerts)


@task("backup")
def _backup(ctx: Ctx) -> int:
    """Nightly export of every data-store table to the private S3 bucket (CSV), in addition to Sheets version history."""
    if ctx.s3 is None or not ctx.settings.s3_bucket:
        return 0
    n = 0
    for name, d in TABLES.items():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(d.names)
        for r in ctx.t(name).find():
            w.writerow([r.get(c) for c in d.names])
        ctx.s3.put_object(Bucket=ctx.settings.s3_bucket, Key=f"backups/{ctx.today().isoformat()}/{name}.csv", Body=buf.getvalue().encode(),
                          ServerSideEncryption="AES256")
        n += 1
    return n


def run(ctx: Ctx, name: str, kwargs: dict[str, Any]) -> Any:
    if name not in REGISTRY:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown task")
    return REGISTRY[name](ctx, **kwargs)


def approve_ai_job(ctx: Ctx, admin: Any, campaign_id: str) -> None:
    from app.auth.access import Perm

    admin.require(Perm.AI_COST_ADMIN)
    ctx.kv.delete(f"ai-blocked:{campaign_id}")
    audit(ctx, admin, f"Approved over-budget AI job for {campaign_id}", "AI_Usage_Log", campaign_id)
    if ctx.enqueue:
        ctx.enqueue("recompute_campaign", {"campaign_id": campaign_id, "approved": True})


def inline_enqueue(ctx: Ctx) -> Callable[[str, dict[str, Any]], None]:
    """Run tasks immediately in-process (local development and tests). Re-entrant calls are queued and drained in order."""
    queue: list[tuple[str, dict[str, Any]]] = []
    state = {"running": False}

    def enqueue(name: str, kwargs: dict[str, Any]) -> None:
        queue.append((name, kwargs))
        if state["running"]:
            return
        state["running"] = True
        try:
            seen: set[str] = set()
            while queue:
                n, kw = queue.pop(0)
                key = f"{n}:{sorted(kw.items())}"
                if n == "recompute_campaign" and key in seen:
                    continue
                seen.add(key)
                try:
                    run(ctx, n, kw)
                except AppError as exc:
                    log.warning("task_failed", extra={"fields": {"task": n, "error": exc.message}})
        finally:
            state["running"] = False

    return enqueue
