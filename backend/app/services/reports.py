"""Executive dashboard, WBR, practice roll-up, widget presets and exports (spec §4.12)."""

from __future__ import annotations

import io
from collections import defaultdict
from datetime import timedelta
from typing import Any

from app.auth.access import CurrentUser, Perm, Role
from app.core.fiscal import fy_label, fy_start_year, fy_week, fy_week_range, parse_date
from app.core.sanitize import neutralise_formula
from app.services.analysis import band, scorecard
from app.services.campaigns import scoped_campaigns
from app.services.common import Ctx, get_setting

# id, workspace, title, eligible roles, default roles, locked roles
WIDGETS: list[dict[str, Any]] = [
    {"id": "ex-kpi", "ws": "exec", "name": "Execution summary KPIs", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["Sales", "Marketing"]},
    {"id": "ex-active", "ws": "exec", "name": "My Active Campaigns", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["Sales", "Marketing"]},
    {"id": "ex-sync", "ws": "exec", "name": "Data Sheet Sync Issues", "el": ["Sales", "Marketing", "P2M"], "def": ["Sales", "Marketing"], "lock": ["Sales"]},
    {"id": "ex-week", "ws": "exec", "name": "This FY Week's Sheet Updates", "el": ["Sales", "Marketing", "P2M"], "def": ["Sales", "Marketing"]},
    {"id": "ex-meetings", "ws": "exec", "name": "Recent Meetings", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["Sales", "Marketing"]},
    {"id": "in-kpi", "ws": "intel", "name": "Intelligence summary KPIs", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["P2M"]},
    {"id": "in-overview", "ws": "intel", "name": "Campaign Performance Overview", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["P2M"]},
    {"id": "in-recs", "ws": "intel", "name": "Top AI Recommendations", "el": ["Sales", "Marketing", "P2M"], "def": ["P2M", "Marketing"], "lock": ["P2M"]},
    {"id": "in-hyps", "ws": "intel", "name": "Hypotheses in Testing", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["P2M", "Sales", "Marketing"]},
    {"id": "ld-kpi", "ws": "lead", "name": "Leadership summary KPIs", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["P2M", "Sales / Business Head"]},
    {"id": "ld-practice", "ws": "lead", "name": "Performance by Practice", "el": ["P2M", "Sales / Business Head"], "def": ["P2M", "Sales / Business Head"]},
    {"id": "ld-score", "ws": "lead", "name": "Campaign Score Comparison", "el": ["Sales", "Marketing", "P2M", "Sales / Business Head"], "def": ["P2M", "Sales / Business Head"]},
    {"id": "ld-review", "ws": "lead", "name": "Campaigns Requiring Leadership Review", "el": ["P2M", "Sales / Business Head"], "def": ["P2M", "Sales / Business Head"],
     "lock": ["P2M", "Sales / Business Head"]},
    {"id": "ld-cost", "ws": "lead", "name": "AI Spend vs Budget", "el": ["P2M"], "def": ["P2M"]},
]


def widgets_for(ctx: Ctx, role: Role) -> list[str]:
    if role is Role.ADMIN:
        return []
    presets = get_setting(ctx, "widget_presets").get(role.value)
    eligible = [w for w in WIDGETS if role.value in w["el"]]
    locked = {w["id"] for w in eligible if role.value in w.get("lock", [])}
    if presets:
        order = [i for i in presets.get("order", []) if any(w["id"] == i for w in eligible)]
        visible = set(presets.get("visible", [])) | locked
        return [i for i in order if i in visible] + [w["id"] for w in eligible if w["id"] in locked and w["id"] not in order]
    return [w["id"] for w in eligible if role.value in w["def"] or w["id"] in locked]


def validate_presets(value: dict[str, Any]) -> None:
    from app.core.errors import AppError, ErrorCode

    for role, cfg in value.items():
        if role not in {r.value for r in Role if r is not Role.ADMIN}:
            raise AppError(ErrorCode.VALIDATION_FAILED, f"Unknown role {role}")
        eligible = {w["id"] for w in WIDGETS if role in w["el"]}
        bad = [i for i in cfg.get("order", []) + cfg.get("visible", []) if i not in eligible]
        if bad:
            raise AppError(ErrorCode.VALIDATION_FAILED, f"Widgets not permitted for {role}: {bad}")


def filter_campaigns(ctx: Ctx, user: CurrentUser, f: dict[str, Any]) -> list[dict[str, Any]]:
    cs = scoped_campaigns(ctx, user)
    if f.get("campaign_ids"):
        ids = set(f["campaign_ids"])
        cs = [c for c in cs if c["campaign_id"] in ids]
    for key, field in (("practice", "practice"), ("status", "status"), ("owner", "owner_id"), ("solution", "solution")):
        vals = f.get(key)
        if vals:
            vals = set(vals if isinstance(vals, list) else [vals])
            cs = [c for c in cs if c.get(field) in vals]
    if f.get("channel"):
        cs = [c for c in cs if f["channel"].lower() in str(c.get("channels", "")).lower()]
    if f.get("q"):
        q = str(f["q"]).lower()
        cs = [c for c in cs if q in f"{c['campaign_id']} {c['name']} {c.get('solution', '')} {c['practice']}".lower()]
    return cs


def date_window(ctx: Ctx, preset: str) -> tuple[str, str] | None:
    today = ctx.today()
    if preset in ("7d", "30d", "90d"):
        return (today - timedelta(days=int(preset[:-1]))).isoformat(), today.isoformat()
    if preset == "fyw":
        a, b = fy_week_range(fy_start_year(today), fy_week(today))
        return a.isoformat(), b.isoformat()
    if preset == "fytd":
        return f"{fy_start_year(today)}-04-01", today.isoformat()
    return None


def campaign_summary(ctx: Ctx, c: dict[str, Any]) -> dict[str, Any]:
    sc = scorecard(ctx, c["campaign_id"])
    ov = sc.get("overall") or {}
    p2 = ((sc.get("p2") or {}).get("metrics") or {})
    em, li = p2.get("email") or {}, p2.get("linkedin") or {}
    reached = int(em.get("contacts") or 0) + int((li.get("acceptance") or {}).get("n") or 0)
    positive = int((em.get("positive") or {}).get("n") or 0) + int((li.get("positive") or {}).get("n") or 0)
    meetings = int((((sc.get("p4") or {}).get("metrics") or {}).get("completion") or {}).get("n") or 0)
    return {"campaign_id": c["campaign_id"], "name": c["name"], "practice": c["practice"], "status": c["status"], "owner_name": c.get("owner_name"),
            "solution": c.get("solution"), "channels": c.get("channels"), "start_date": c.get("start_date"),
            "scores": {ph: (sc.get(ph) or {}).get("score") for ph in ("p1", "p2", "p3", "p4")}, "overall": ov.get("score"),
            "band": ov.get("status") or band(ctx, None), "coverage": ov.get("coverage"), "confidence": (ov.get("metrics") or {}).get("confidence"),
            "reached": reached, "positive": positive, "meetings": meetings, "pipeline_usd": int((p2.get("responses") or {}).get("pipeline_usd") or 0),
            "statuses": {ph: (sc.get(ph) or {}).get("status") for ph in ("p1", "p2", "p3", "p4")}}


def executive(ctx: Ctx, user: CurrentUser, f: dict[str, Any]) -> dict[str, Any]:
    cs = [campaign_summary(ctx, c) for c in filter_campaigns(ctx, user, f)]
    by_practice: dict[str, dict[str, Any]] = defaultdict(lambda: {"campaigns": 0, "reached": 0, "positive": 0, "meetings": 0, "pipeline_usd": 0,
                                                                  "scores": [], "bands": defaultdict(int)})
    for s in cs:
        p = by_practice[s["practice"]]
        p["campaigns"] += 1
        for k in ("reached", "positive", "meetings", "pipeline_usd"):
            p[k] += s[k]
        if s["overall"] is not None:
            p["scores"].append(s["overall"])
        p["bands"][s["band"]] += 1
    practices = []
    for code, p in sorted(by_practice.items()):
        practices.append({"practice": code, "campaigns": p["campaigns"], "reached": p["reached"], "positive": p["positive"],
                          "positive_pct": round(100 * p["positive"] / p["reached"], 2) if p["reached"] else None, "meetings": p["meetings"],
                          "pipeline_usd": p["pipeline_usd"], "avg_score": round(sum(p["scores"]) / len(p["scores"]), 1) if p["scores"] else None,
                          "bands": dict(p["bands"])})
    scored = [s["overall"] for s in cs if s["overall"] is not None]
    kpis = {"active": sum(1 for s in cs if s["status"] == "Active"), "in_view": len(cs),
            "scale": sum(1 for s in cs if s["band"] == "Continue / Scale"), "optimize": sum(1 for s in cs if s["band"] == "Optimize"),
            "review": sum(1 for s in cs if s["band"] in ("Pause / Reassess", "Insufficient Data") and s["status"] == "Active"),
            "avg_score": round(sum(scored) / len(scored), 1) if scored else None,
            "reached": sum(s["reached"] for s in cs), "positive": sum(s["positive"] for s in cs), "pipeline_usd": sum(s["pipeline_usd"] for s in cs)}
    return {"kpis": kpis, "campaigns": cs, "by_practice": practices}


def wbr(ctx: Ctx, user: CurrentUser, f: dict[str, Any]) -> dict[str, Any]:
    today = ctx.today()
    last_week_day = today - timedelta(days=7)
    a, b = fy_week_range(fy_start_year(last_week_day), fy_week(last_week_day))
    ex = executive(ctx, user, f)
    ids = {c["campaign_id"] for c in ex["campaigns"]}
    launched = [c for c in ex["campaigns"] if (d := parse_date(c.get("start_date"))) and a <= d <= b]
    hyps = list(ctx.t("Hypotheses").find(lambda h: h["campaign_id"] in ids))
    updated = [h for h in hyps if h["updated_at"][:10] >= a.isoformat()]
    decisions_pending = [c for c in ex["campaigns"] if c["status"] == "Active" and c["band"] != "Continue / Scale"]
    scored = sorted([c for c in ex["campaigns"] if c["overall"] is not None], key=lambda c: -c["overall"])
    return {"week": f"{fy_label(a)} W{fy_week(a):02d}", "range": [a.isoformat(), b.isoformat()], "kpis": ex["kpis"], "by_practice": ex["by_practice"],
            "launched": launched, "top": scored[:3], "under": [c for c in scored if c["overall"] < get_setting(ctx, "thresholds")["optimize"]][-5:],
            "decisions_pending": decisions_pending, "hypotheses_updated": updated,
            "follow_this_week": [h for h in hyps if h["result"] == "Testing"][:30]}


def to_xlsx(sheets: dict[str, list[list[Any]]]) -> bytes:
    """Export with every text cell neutralised against formula injection."""
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name[:31])
        for r in rows:
            ws.append([neutralise_formula(v) if isinstance(v, str) else v for v in r])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_executive(ctx: Ctx, user: CurrentUser, f: dict[str, Any]) -> bytes:
    ex = executive(ctx, user, f)
    head = ["Campaign ID", "Campaign", "Practice", "Status", "Owner", "P1", "P2", "P3", "P4", "Overall", "Band", "Reached", "Positive", "Meetings", "Pipeline USD"]
    rows = [head] + [[c["campaign_id"], c["name"], c["practice"], c["status"], c["owner_name"], *[c["scores"][p] for p in ("p1", "p2", "p3", "p4")],
                      c["overall"], c["band"], c["reached"], c["positive"], c["meetings"], c["pipeline_usd"]] for c in ex["campaigns"]]
    prac = [["Practice", "Campaigns", "Reached", "Positive %", "Meetings", "Pipeline USD", "Avg score"]] + [
        [p["practice"], p["campaigns"], p["reached"], p["positive_pct"], p["meetings"], p["pipeline_usd"], p["avg_score"]] for p in ex["by_practice"]]
    return to_xlsx({"Campaigns": rows, "By practice": prac})


def ai_usage(ctx: Ctx, user: CurrentUser) -> dict[str, Any]:
    if not (user.can(Perm.AI_COST_READ)):
        from app.core.errors import AppError, ErrorCode

        raise AppError(ErrorCode.NOT_PERMITTED, "Not permitted")
    month = ctx.now_local().strftime("%Y-%m")
    logs = ctx.t("AI_Usage_Log").find(lambda r: str(r["timestamp_utc"]).startswith(month))
    by_task: dict[str, float] = defaultdict(float)
    by_campaign: dict[str, float] = defaultdict(float)
    by_day: dict[str, float] = defaultdict(float)
    for r in logs:
        cost = float(r.get("cost_usd") or 0)
        by_task[r["task_type"]] += cost
        by_campaign[r.get("campaign_id") or "—"] += cost
        by_day[str(r["timestamp_utc"])[:10]] += cost
    b = get_setting(ctx, "ai_budget")
    mtd = round(sum(by_task.values()), 4)
    return {"month": month, "mtd_usd": mtd, "budget_usd": b["monthly_usd"], "pct": round(100 * mtd / max(0.01, b["monthly_usd"]), 1),
            "hard_stop": b["hard_stop"], "calls": len(logs), "cache_hits": sum(1 for r in logs if r.get("cache_hit")),
            "by_task": sorted(by_task.items(), key=lambda kv: -kv[1]), "by_campaign": sorted(by_campaign.items(), key=lambda kv: -kv[1])[:15],
            "by_day": sorted(by_day.items()), "recent": sorted(logs, key=lambda r: r["timestamp_utc"], reverse=True)[:50]}
