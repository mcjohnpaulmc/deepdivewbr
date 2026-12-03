"""Campaigns, phases, hypotheses, recommendations, overrides, data sheets and reports. All reads are scope-filtered."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import client_ip, get_ctx, guard
from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode, envelope
from app.services import campaigns as cs
from app.services import insights, reports, sheets, telemetry
from app.services.analysis import scorecard
from app.services.common import Ctx, get_setting
from app.store.schema import PHASE_TABLE_BY_TAB

router = APIRouter()
VIEW = guard(Perm.VIEW)


def _filters(q: str = "", practice: list[str] | None = Query(None), status: list[str] | None = Query(None), channel: str = "",
             owner: list[str] | None = Query(None), campaign_ids: list[str] | None = Query(None), date: str = "") -> dict[str, Any]:
    return {"q": q[:100], "practice": practice, "status": status, "channel": channel[:20], "owner": owner, "campaign_ids": campaign_ids, "date": date}


def _redact(user: CurrentUser, data: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    if user.sees_sensitive:
        return data
    return {k: ("[restricted]" if k in keys and v else v) for k, v in data.items()}


SENSITIVE_FIELDS = ("Message Body", "Reply Text", "Contact Email", "Email / LinkedIn URL", "LinkedIn Profile", "Notes / Transcript (Google Doc link)",
                    "Recording (Google Drive video link)")


# ------------------------------------------------------------------ campaigns
class BriefIn(BaseModel):
    doc_url: str = Field(min_length=10, max_length=500)


class HypIn(BaseModel):
    statement: str = Field(min_length=10, max_length=500)
    source: str = Field(default="Brief", max_length=20)
    phase: str = Field(default="", max_length=10)


class CampaignIn(BaseModel):
    brief_id: str = Field(default="", max_length=30)
    practice: str = Field(min_length=3, max_length=3)
    name: str = Field(min_length=3, max_length=120)
    solution: str = Field(default="", max_length=200)
    solution_pitch: str = Field(default="", max_length=1000)
    objective: str = Field(default="", max_length=500)
    industries: str = Field(default="", max_length=500)
    geography: str = Field(default="", max_length=300)
    company_size: str = Field(default="", max_length=100)
    revenue_band: str = Field(default="", max_length=100)
    target_titles: str = Field(default="", max_length=500)
    seniority: str = Field(default="", max_length=200)
    channels: str = Field(default="", max_length=100)
    start_date: str = Field(default="", max_length=20)
    owner_id: str = Field(default="", max_length=30)
    sales_team: str = Field(default="", max_length=60)
    hypotheses: list[HypIn] = Field(default_factory=list, max_length=20)


class CampaignPatch(BaseModel):
    model_config = {"extra": "forbid"}
    name: str | None = Field(default=None, max_length=120)
    solution: str | None = Field(default=None, max_length=200)
    solution_pitch: str | None = Field(default=None, max_length=1000)
    objective: str | None = Field(default=None, max_length=500)
    industries: str | None = Field(default=None, max_length=500)
    geography: str | None = Field(default=None, max_length=300)
    company_size: str | None = Field(default=None, max_length=100)
    revenue_band: str | None = Field(default=None, max_length=100)
    target_titles: str | None = Field(default=None, max_length=500)
    seniority: str | None = Field(default=None, max_length=200)
    channels: str | None = Field(default=None, max_length=100)
    start_date: str | None = Field(default=None, max_length=20)
    owner_id: str | None = Field(default=None, max_length=30)
    sales_team: str | None = Field(default=None, max_length=60)


class StatusIn(BaseModel):
    status: str = Field(max_length=20)
    reason: str = Field(default="", max_length=300)


class MoveIn(BaseModel):
    practice: str = Field(min_length=3, max_length=3)
    reason: str = Field(min_length=5, max_length=300)
    owner_id: str = Field(default="", max_length=20)


class UnlockIn(BaseModel):
    days: int = Field(ge=1, le=30)
    reason: str = Field(min_length=5, max_length=300)


@router.get("/campaigns")
def list_campaigns(f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    items = [reports.campaign_summary(ctx, c) for c in reports.filter_campaigns(ctx, user, f)]
    return envelope(items, {"total": len(items), "in_scope": len(cs.scoped_campaigns(ctx, user))})


@router.post("/campaigns/brief")
def read_brief(body: BriefIn, user: CurrentUser = Depends(guard(Perm.CREATE_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.read_brief(ctx, user, body.doc_url))


@router.post("/campaigns")
def create(body: CampaignIn, user: CurrentUser = Depends(guard(Perm.CREATE_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.create_campaign(ctx, user, body.model_dump()))


@router.get("/campaigns/{campaign_id}")
def get_one(campaign_id: str, user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    c = cs.get_campaign(ctx, user, campaign_id)
    blocked = ctx.kv.get(f"ai-blocked:{campaign_id}")
    return envelope({**c, "summary": reports.campaign_summary(ctx, c), "ai_blocked": blocked is not None})


@router.put("/campaigns/{campaign_id}")
def update(campaign_id: str, body: CampaignPatch, user: CurrentUser = Depends(guard(Perm.EDIT_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.update_campaign(ctx, user, campaign_id, body.model_dump(exclude_none=True)))


@router.patch("/campaigns/{campaign_id}/status")
def status(campaign_id: str, body: StatusIn, user: CurrentUser = Depends(guard(Perm.EDIT_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.change_status(ctx, user, campaign_id, body.status, body.reason))


@router.post("/campaigns/{campaign_id}/practice")
def move(campaign_id: str, body: MoveIn, user: CurrentUser = Depends(guard(Perm.MOVE_PRACTICE)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.move_practice(ctx, user, campaign_id, body.practice, body.reason, body.owner_id))


@router.post("/campaigns/{campaign_id}/unlock")
def unlock(campaign_id: str, body: UnlockIn, user: CurrentUser = Depends(guard(Perm.PLATFORM_ADMIN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(cs.unlock(ctx, user, campaign_id, body.days, body.reason))


@router.post("/campaigns/{campaign_id}/recompute")
def recompute(campaign_id: str, user: CurrentUser = Depends(guard(Perm.EDIT_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    cs.get_campaign(ctx, user, campaign_id)
    ctx.kv.hit(f"recompute:{user.user_id}", 6, 600)
    if ctx.enqueue:
        ctx.enqueue("recompute_campaign", {"campaign_id": campaign_id})
    return envelope({"queued": True})


@router.get("/campaigns/{campaign_id}/scorecard")
def get_scorecard(campaign_id: str, user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    c = cs.get_campaign(ctx, user, campaign_id)
    sc = scorecard(ctx, campaign_id)
    decisions = sorted(ctx.t("Decisions").find(lambda d: d["campaign_id"] == campaign_id), key=lambda d: d["created_at"], reverse=True)
    return envelope({"campaign": c, "phases": sc, "decisions": decisions, "weights": get_setting(ctx, "phase_weights"),
                     "thresholds": get_setting(ctx, "thresholds")})


@router.get("/campaigns/{campaign_id}/ai-decision")
def ai_decision(campaign_id: str, user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    cs.get_campaign(ctx, user, campaign_id)
    ctx.kv.hit(f"aidec:{user.user_id}", 20, 600)
    return envelope(insights.ai_decision(ctx, campaign_id))


class DecisionIn(BaseModel):
    accept: bool
    decision: str = Field(default="", max_length=40)
    comments: str = Field(default="", max_length=1000)


@router.post("/campaigns/{campaign_id}/decisions")
def decide(campaign_id: str, body: DecisionIn, user: CurrentUser = Depends(guard(Perm.DECIDE)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(insights.record_decision(ctx, user, campaign_id, body.accept, body.decision, body.comments))


@router.get("/campaigns/{campaign_id}/phase/{phase}")
def phase_detail(campaign_id: str, phase: str, user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    if phase not in ("p1", "p2", "p3", "p4"):
        raise AppError(ErrorCode.NOT_FOUND, "Unknown phase")
    cs.get_campaign(ctx, user, campaign_id)
    sc = scorecard(ctx, campaign_id)
    recs = ctx.t("Recommendations").find(lambda r: r["campaign_id"] == campaign_id and r["phase"] == phase and r["status"] != "Resolved")
    out: dict[str, Any] = {"score": sc.get(phase), "recommendations": recs}
    if phase == "p3":
        msgs = {m["row_key"]: m for m in ctx.t("Content_Messages").find(lambda m: m["campaign_id"] == campaign_id)}
        scores = ctx.t("Content_Scores").find(lambda s: s["campaign_id"] == campaign_id)
        out["messages"] = [{**s, "message": _redact(user, (msgs.get(s["message_key"]) or {}).get("data") or {}, SENSITIVE_FIELDS),
                            "findings": _redact_findings(user, s.get("findings"))} for s in scores]
        links = ctx.t("Linked_Content").find(lambda r: r["campaign_id"] == campaign_id)
        lscores = ctx.t("Link_Scores").find(lambda s: s["campaign_id"] == campaign_id)
        snaps = ctx.t("Link_Snapshots").find(lambda s: s["campaign_id"] == campaign_id)
        out["links"] = [{"row_key": l_["row_key"], "data": l_["data"], "status": l_["status"], "message": l_["message"],
                         "snapshots": [{k: s[k] for k in ("snapshot_id", "captured_at", "status", "message", "final_url", "revision")}
                                       for s in sorted(snaps, key=lambda s: s["captured_at"]) if s["link_key"] == l_["row_key"]],
                         "score": _redact_score(user, next((s for s in sorted(lscores, key=lambda s: s["created_at"], reverse=True) if s["link_key"] == l_["row_key"]), None))}
                        for l_ in links]
        out["funnels"] = ctx.t("Funnel_Diagnoses").find(lambda f: f["campaign_id"] == campaign_id)
        out["sampling"] = get_setting(ctx, "p3_sampling")
    if phase == "p4":
        meetings = ctx.t("Meetings").find(lambda m: m["campaign_id"] == campaign_id)
        an = {a["meeting_key"]: a for a in ctx.t("Meeting_Analyses").find(lambda a: a["campaign_id"] == campaign_id)}
        ovs = ctx.t("Overrides").find(lambda o: o["entity"] == "meeting" and o["active"])
        res = []
        for m in meetings:
            a = an.get(m["row_key"])
            fields = dict((a or {}).get("fields") or {})
            for o in ovs:
                if o["entity_id"] == m["row_key"] and o["field"] in fields:
                    fields[o["field"]] = {**fields[o["field"]], "override": {k: o[k] for k in ("override_id", "value", "reason", "user_id", "created_at")}}
            if not user.sees_sensitive:
                fields = {k: {**v, "evidence": "[restricted]"} for k, v in fields.items()}
            res.append({"row_key": m["row_key"], "data": _redact(user, m["data"], SENSITIVE_FIELDS), "row_date": m["row_date"],
                        "analysis": {**(a or {}), "fields": fields, "transcript_ref": ""} if a else None})
        out["meetings"] = sorted(res, key=lambda r: r["row_date"], reverse=True)
    if phase == "p1":
        out["rows"] = len(ctx.t("Audience").find(lambda r: r["campaign_id"] == campaign_id))
    return envelope(out)


def _redact_findings(user: CurrentUser, f: Any) -> Any:
    """AI evidence quotes message bodies and replies, so it is restricted exactly like those fields."""
    if user.sees_sensitive or not isinstance(f, dict):
        return f
    return {k: ("[restricted]" if k in ("evidence", "objections", "quotes") else v) for k, v in f.items()}


def _redact_score(user: CurrentUser, sc: Any) -> Any:
    return {**sc, "findings": _redact_findings(user, sc.get("findings"))} if isinstance(sc, dict) else sc


@router.get("/campaigns/{campaign_id}/rows/{tab}")
def campaign_rows(campaign_id: str, tab: str, page: int = 1, user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    if tab not in PHASE_TABLE_BY_TAB:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown tab")
    cs.get_campaign(ctx, user, campaign_id)
    rows = sorted(ctx.t(PHASE_TABLE_BY_TAB[tab]).find(lambda r: r["campaign_id"] == campaign_id), key=lambda r: r["row_date"], reverse=True)
    start = (max(1, page) - 1) * 100
    items = [{**r, "data": _redact(user, r["data"], SENSITIVE_FIELDS)} for r in rows[start : start + 100]]
    return envelope(items, {"total": len(rows), "page": page, "page_size": 100})


# ------------------------------------------------------------------ hypotheses & recommendations & overrides
class NewHypIn(BaseModel):
    campaign_id: str = Field(max_length=30)
    statement: str = Field(min_length=10, max_length=500)
    phase: str = Field(default="", max_length=10)


@router.get("/hypotheses")
def list_hyps(f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    ids = {c["campaign_id"] for c in reports.filter_campaigns(ctx, user, f)}
    return envelope(insights.list_hypotheses(ctx, user, ids))


@router.post("/hypotheses")
def add_hyp(body: NewHypIn, user: CurrentUser = Depends(guard(Perm.HYPOTHESES)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(insights.create_hypothesis(ctx, user, body.campaign_id, body.statement, source="User", phase=body.phase))


@router.post("/hypotheses/{hypothesis_id}/evaluate")
def eval_hyp(hypothesis_id: str, user: CurrentUser = Depends(guard(Perm.HYPOTHESES)), ctx: Ctx = Depends(get_ctx)) -> Any:
    h = ctx.t("Hypotheses").get(hypothesis_id)
    if h is None:
        raise AppError(ErrorCode.NOT_FOUND, "Hypothesis not found")
    cs.get_campaign(ctx, user, h["campaign_id"])
    ctx.kv.hit(f"hypeval:{user.user_id}", 30, 600)
    if not (h.get("metric") or {}).get("metric"):
        insights.define_hypothesis(ctx, hypothesis_id)
    return envelope(insights.evaluate_hypothesis(ctx, hypothesis_id))


@router.get("/recommendations/top")
def top_recs(f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    camps = {c["campaign_id"]: c["name"] for c in reports.filter_campaigns(ctx, user, f)}
    recs = [dict(r, campaign_name=camps[r["campaign_id"]]) for r in ctx.t("Recommendations").find(
        lambda r: r["campaign_id"] in camps and r["status"] == "Open")]
    recs.sort(key=lambda r: (r.get("impact") != "High", r.get("created_at", "")))
    return envelope(recs[:20])


@router.get("/recommendations")
def list_recs(campaign_id: str, phase: str = "", user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    cs.get_campaign(ctx, user, campaign_id)
    return envelope(ctx.t("Recommendations").find(lambda r: r["campaign_id"] == campaign_id and (not phase or r["phase"] == phase)
                                                  and r["status"] != "Resolved"))


class RecActionIn(BaseModel):
    action: str = Field(pattern="^(actioned|hypothesis)$")
    statement: str = Field(default="", max_length=500)


@router.post("/recommendations/{rec_id}")
def rec_action(rec_id: str, body: RecActionIn, user: CurrentUser = Depends(guard(Perm.HYPOTHESES)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(insights.recommendation_action(ctx, user, rec_id, body.action, body.statement))


class OverrideIn(BaseModel):
    entity: str = Field(max_length=30)
    entity_id: str = Field(max_length=120)
    field: str = Field(max_length=60)
    value: Any
    reason: str = Field(min_length=5, max_length=500)
    ai_value: Any = None


@router.post("/overrides")
def add_override(body: OverrideIn, user: CurrentUser = Depends(guard(Perm.VIEW)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(insights.create_override(ctx, user, body.entity, body.entity_id, body.field, body.value, body.reason, body.ai_value))


@router.delete("/overrides/{override_id}")
def del_override(override_id: str, user: CurrentUser = Depends(guard(Perm.VIEW)), ctx: Ctx = Depends(get_ctx)) -> Any:
    insights.remove_override(ctx, user, override_id)
    return envelope({"removed": True})


# ------------------------------------------------------------------ data sheets & corrections
@router.get("/data-sources/me")
def my_sheets(user: CurrentUser = Depends(guard(Perm.OWN_SHEET)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(sheets.sheet_status_for_user(ctx, user))


@router.post("/data-sources/{source_id}/sync")
def sync_now(source_id: str, user: CurrentUser = Depends(guard(Perm.VIEW)), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(sheets.request_sync(ctx, user, source_id))


@router.get("/sync-runs/{run_id}")
def sync_run(run_id: str, user: CurrentUser = Depends(guard(Perm.VIEW)), ctx: Ctx = Depends(get_ctx)) -> Any:
    r = ctx.t("Sync_Runs").get(run_id)
    src = ctx.t("Data_Sources").get(r["source_id"]) if r else None
    if r is None or src is None or (src["user_id"] != user.user_id and not user.can(Perm.PLATFORM_ADMIN)):
        raise AppError(ErrorCode.NOT_FOUND, "Sync run not found")
    return envelope(r)


@router.get("/corrections")
def corrections(user: CurrentUser = Depends(guard(Perm.APPROVE_CORRECTIONS)), ctx: Ctx = Depends(get_ctx)) -> Any:
    ids = {c["campaign_id"] for c in cs.scoped_campaigns(ctx, user)}
    return envelope(ctx.t("Correction_Requests").find(lambda r: r["campaign_id"] in ids and r["status"] == "Pending"))


class CorrectionIn(BaseModel):
    approve: bool


@router.post("/corrections/{request_id}")
def decide_correction(request_id: str, body: CorrectionIn, user: CurrentUser = Depends(guard(Perm.APPROVE_CORRECTIONS)),
                      ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(sheets.decide_correction(ctx, user, request_id, body.approve))


# ------------------------------------------------------------------ reports
@router.get("/reports/executive")
def executive(f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(reports.executive(ctx, user, f))


@router.get("/reports/wbr")
def wbr(f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope(reports.wbr(ctx, user, f))


@router.get("/reports/executive/export")
def export(request: Request, f: dict[str, Any] = Depends(_filters), user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Response:
    ctx.kv.hit(f"export:{user.user_id}", 20, 3600)
    telemetry.record(ctx, user, "Data", "Export · executive report (XLSX)", route="/reports/executive/export", ip=client_ip(request))
    data = reports.export_executive(ctx, user, f)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="campaign-intelligence-report.xlsx"'})


@router.get("/ai-usage")
def ai_usage(user: CurrentUser = Depends(guard(Perm.AI_COST_READ)), ctx: Ctx = Depends(get_ctx)) -> Any:
    out = reports.ai_usage(ctx, user)
    out["blocked"] = [k for k in (c["campaign_id"] for c in ctx.t("Campaigns").find()) if ctx.kv.get(f"ai-blocked:{k}") is not None]
    return envelope(out)


@router.get("/options/users")
def user_options(user: CurrentUser = Depends(guard(Perm.CREATE_CAMPAIGN)), ctx: Ctx = Depends(get_ctx)) -> Any:
    """Active users who may own campaigns in the caller's practices (minimal fields)."""
    from app.services.users import _user_to_current

    out = []
    for u in ctx.t("Users").find(lambda u: u["status"] == "Active" and u["role"] in ("Sales", "Marketing", "P2M")):
        cu = _user_to_current(u)
        if user.all_practices or any(cu.has_practice(p) for p in (user.practices if user.practices != "ALL" else [])):
            out.append({"user_id": u["user_id"], "name": u["name"], "role": u["role"], "practices": u["practices"]})
    return envelope(out)


@router.get("/practices")
def practices(user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    return envelope([{"code": p["code"], "name": p["name"], "active": p["active"]} for p in ctx.t("Practices").find() if user.has_practice(p["code"])])


class TelemetryIn(BaseModel):
    event: str = Field(max_length=120)
    route: str = Field(default="", max_length=120)
    duration_ms: int = Field(default=0, ge=0, le=30 * 60 * 1000)
    campaign_id: str = Field(default="", max_length=30)


@router.post("/telemetry/events")
def client_event(request: Request, body: list[TelemetryIn], user: CurrentUser = Depends(VIEW), ctx: Ctx = Depends(get_ctx)) -> Any:
    ctx.kv.hit(f"tele:{user.user_id}", 120, 60)
    for ev in body[:20]:
        telemetry.record(ctx, user, "Navigation", ev.event, route=ev.route, duration_ms=ev.duration_ms, campaign_id=ev.campaign_id,
                         ip=client_ip(request), ua=request.headers.get("user-agent", ""))
    return envelope({"recorded": min(20, len(body))})
