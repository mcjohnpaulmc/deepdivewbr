"""Hypotheses, recommendations, overrides and leadership decisions (spec §4.9–4.11, P-2)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode
from app.services.analysis import rate, rows, z_test
from app.services.campaigns import get_campaign
from app.services.common import SYSTEM, Ctx, audit, get_setting, new_id
from app.store.tables import now_iso

SOURCES = {"Brief", "AI", "AI recommendation", "User", "Sheet"}
METRIC_SOURCE = {
    "positive_reply_rate": ("Email_Activity", "Positive Replies", "Total Sent"),
    "click_through_rate": ("Email_Activity", "Unique User Clicks", "Delivered"),
    "open_rate": ("Email_Activity", "Unique Opens", "Delivered"),
    "lp_conversion_rate": ("Email_Activity", "Landing Page Conversions", "Landing Page Visits"),
    "li_acceptance_rate": ("LinkedIn_Activity", "Accepted", "Connection Requests Sent"),
    "li_positive_rate": ("LinkedIn_Activity", "Positive Replies", "Messages Sent"),
}
MATCH_FIELDS = {"Email_Activity": ("A/B Variant", "Batch", "Subject Line", "Batch / List Name", "Geo", "Tier", "Email Stage"),
                "LinkedIn_Activity": ("LinkedIn Account", "Geo", "Notes")}


# ===================================================================== hypotheses
def create_hypothesis(ctx: Ctx, user: CurrentUser, campaign_id: str, statement: str, *, source: str = "User", phase: str = "",
                      rec_id: str = "", metric: dict[str, Any] | None = None, source_ref: str = "", alert: bool = True) -> dict[str, Any]:
    user.require(Perm.HYPOTHESES)
    c = get_campaign(ctx, user, campaign_id)
    stmt = " ".join(statement.split())[:500]
    if len(stmt) < 10:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Describe the hypothesis in a sentence")
    if source not in SOURCES:
        source = "User"
    table = ctx.t("Hypotheses")
    with ctx.kv.lock(f"hyp:{campaign_id}"):
        dup = table.find(lambda h: h["campaign_id"] == campaign_id and h["statement"].lower() == stmt.lower()
                         and (not rec_id or h.get("rec_id") == rec_id))
        if dup:
            raise AppError(ErrorCode.DUPLICATE_HYPOTHESIS, "That hypothesis already exists for this campaign")
        h = table.insert({"hypothesis_id": new_id(ctx, "H", 4), "campaign_id": campaign_id, "statement": stmt, "source": source, "rec_id": rec_id,
                          "phase": phase[:12], "metric": metric or {}, "baseline": {}, "min_sample": 100, "result": "Testing",
                          "evidence": "Awaiting data", "created_by": user.user_id, "created_at": now_iso(), "updated_at": now_iso(),
                          "source_ref": source_ref, "status_note": ""})
    audit(ctx, user, f"Hypothesis {h['hypothesis_id']} created ({source})", "Hypotheses", h["hypothesis_id"], {"campaign_id": c["campaign_id"]})
    if ctx.enqueue:
        ctx.enqueue("define_hypothesis", {"hypothesis_id": h["hypothesis_id"]})
        if alert:
            ctx.enqueue("hypothesis_alert", {"hypothesis_ids": [h["hypothesis_id"]]})
    return h


def define_hypothesis(ctx: Ctx, hypothesis_id: str) -> dict[str, Any]:
    """AI maps the sentence to a measurable test (metric, test group, direction, sample); code captures the baseline."""
    h = ctx.t("Hypotheses").get(hypothesis_id)
    if h is None:
        return {}
    metric = h.get("metric") or {}
    if not metric.get("metric"):
        c = ctx.t("Campaigns").get(h["campaign_id"]) or {}
        res = ctx.ai.run("hypothesis_define", h["statement"], header=f"Campaign: {c.get('name', '')}; channels: {c.get('channels', '')}",
                         campaign_id=h["campaign_id"], phase=h.get("phase") or "", user_id="system")
        out = res.output.model_dump()
        metric = {"metric": out["metric"], "test_filter": out["test_filter"], "direction": out["expected_direction"], "rationale": out["rationale"]}
        min_sample = int(out["min_sample"])
        phase = h.get("phase") or out["phase"]
    else:
        min_sample, phase = int(h.get("min_sample") or 100), h.get("phase") or ""
    base = measure_metric(ctx, h["campaign_id"], metric, None)
    return ctx.t("Hypotheses").update(hypothesis_id, {"metric": metric, "min_sample": min_sample, "phase": phase, "baseline": base,
                                                      "updated_at": now_iso()})


def _matches(d: dict[str, Any], table: str, needle: str) -> bool:
    n = needle.strip().lower()
    return bool(n) and any(n in str(d.get(f, "")).lower() for f in MATCH_FIELDS.get(table, ()))


def measure_metric(ctx: Ctx, campaign_id: str, metric: dict[str, Any], group: str | None, since: str = "") -> dict[str, Any]:
    """group: None = all rows; 'test' / 'control' split by test_filter (or by date when there's no filter)."""
    m = metric.get("metric")
    if m not in METRIC_SOURCE:
        return {}
    table, num, den = METRIC_SOURCE[m]
    data = rows(ctx, table, campaign_id)
    needle = str(metric.get("test_filter") or "")
    if group is not None:
        data = [r for r in data if _matches(r["data"], table, needle) == (group == "test")] if needle else [r for r in data if (r["row_date"] >= since[:10]) == (group == "test")]
    if table == "Email_Activity":
        data = [r for r in data if r["data"].get("A/B Variant") != "Overall"] or data
    x = sum(int(r["data"].get(num) or 0) for r in data)
    n = sum(int(r["data"].get(den) or 0) for r in data)
    return rate(x, n)


def evaluate_hypothesis(ctx: Ctx, hypothesis_id: str) -> dict[str, Any]:
    h = ctx.t("Hypotheses").get(hypothesis_id)
    if h is None or not (h.get("metric") or {}).get("metric"):
        return h or {}
    metric = h["metric"]
    if metric["metric"] not in METRIC_SOURCE:
        upd = {"result": "Inconclusive", "evidence": "This metric can't be measured automatically yet; review it manually", "updated_at": now_iso()}
        return ctx.t("Hypotheses").update(hypothesis_id, upd)
    test = measure_metric(ctx, h["campaign_id"], metric, "test", h["created_at"])
    ctrl = measure_metric(ctx, h["campaign_id"], metric, "control", h["created_at"])
    need = int(h.get("min_sample") or 100)
    label = "test group" if metric.get("test_filter") else "since the hypothesis was created"
    clabel = "rest of the campaign" if metric.get("test_filter") else "before"
    if not test.get("d") or not ctrl.get("d") or test["d"] < need or ctrl["d"] < need:
        result = "Testing" if not test.get("d") else "Inconclusive"
        ev = (f"{label}: {test.get('n', 0)}/{test.get('d', 0)} vs {clabel}: {ctrl.get('n', 0)}/{ctrl.get('d', 0)} – "
              f"minimum sample {need} per group not reached")
    else:
        z = z_test(test["n"], test["d"], ctrl["n"], ctrl["d"])
        better = (z or 0) > 0 if metric.get("direction", "higher") == "higher" else (z or 0) < 0
        sig = z is not None and abs(z) >= 1.96
        result = "Supported" if sig and better else "Not supported"
        ev = f"{label}: {test['pct']}% ({test['n']}/{test['d']}) vs {clabel}: {ctrl['pct']}% ({ctrl['n']}/{ctrl['d']}); z = {z}"
    return ctx.t("Hypotheses").update(hypothesis_id, {"result": result, "evidence": ev[:600], "updated_at": now_iso()})


def hypothesis_result_text(h: dict[str, Any]) -> str:
    ov = active_override(None, "hypothesis", h["hypothesis_id"], "result", h=h)
    res = ov["value"] if ov else h.get("result", "Testing")
    ev = h.get("evidence") or ""
    return f"{res} · {ev}"[:300] if ev and ev != "Awaiting data" else f"{res} · collecting data"


def list_hypotheses(ctx: Ctx, user: CurrentUser, campaign_ids: set[str]) -> list[dict[str, Any]]:
    out = []
    ovs = {o["entity_id"]: o for o in ctx.t("Overrides").find(lambda o: o["entity"] == "hypothesis" and o["active"])}
    for h in ctx.t("Hypotheses").find(lambda h: h["campaign_id"] in campaign_ids):
        h["override"] = ovs.get(h["hypothesis_id"])
        out.append(h)
    return sorted(out, key=lambda h: h["created_at"], reverse=True)


# ===================================================================== overrides (P-2)
ENTITIES = {"phase_score": {"score"}, "content_score": {"overall"}, "link_score": {"overall"}, "hypothesis": {"result", "metric"},
            "meeting": None, "recommendation": {"status"}}


def active_override(ctx: Ctx | None, entity: str, entity_id: str, field: str, h: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if ctx is None:
        if h is not None and h.get("override") and h["override"].get("field") == field:
            return dict(h["override"])
        return None
    found = ctx.t("Overrides").find(lambda o: o["entity"] == entity and o["entity_id"] == entity_id and o["field"] == field and o["active"])
    return found[-1] if found else None


def _entity_campaign(ctx: Ctx, entity: str, entity_id: str) -> str:
    if entity == "phase_score":
        return entity_id.split(":")[0]
    table = {"content_score": ("Content_Scores", None), "link_score": ("Link_Scores", None), "hypothesis": ("Hypotheses", None),
             "meeting": ("Meeting_Analyses", None), "recommendation": ("Recommendations", None)}[entity][0]
    rec = ctx.t(table).get(entity_id)
    if rec is None:
        raise AppError(ErrorCode.NOT_FOUND, "Record not found")
    return str(rec["campaign_id"])


def create_override(ctx: Ctx, user: CurrentUser, entity: str, entity_id: str, field: str, value: Any, reason: str, ai_value: Any = None) -> dict[str, Any]:
    if entity not in ENTITIES:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Unknown entity")
    allowed = ENTITIES[entity]
    if allowed is not None and field not in allowed:
        raise AppError(ErrorCode.VALIDATION_FAILED, "This field can't be overridden")
    user.require(Perm.OVERRIDE_HYPOTHESIS if entity == "hypothesis" else Perm.OVERRIDE)
    if len((reason or "").strip()) < 5:
        raise AppError(ErrorCode.OVERRIDE_REASON_REQUIRED, "Give a reason for the override")
    cid = _entity_campaign(ctx, entity, entity_id)
    get_campaign(ctx, user, cid)  # scope check (404 when out of scope)
    if entity in ("phase_score", "content_score", "link_score"):
        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise AppError(ErrorCode.VALIDATION_FAILED, "Score must be a number 0–100") from exc
        if not 0 <= value <= 100:
            raise AppError(ErrorCode.VALIDATION_FAILED, "Score must be a number 0–100")
    if entity == "hypothesis" and field == "result" and value not in ("Supported", "Not supported", "Inconclusive", "Testing"):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Invalid result")
    if entity == "recommendation" and value not in ("Not relevant", "Already addressed", "Deferred"):
        raise AppError(ErrorCode.VALIDATION_FAILED, "Choose a reason: Not relevant, Already addressed or Deferred")
    if isinstance(value, str):
        value = value.strip()[:1000]
    table = ctx.t("Overrides")
    for o in table.find(lambda o: o["entity"] == entity and o["entity_id"] == entity_id and o["field"] == field and o["active"]):
        table.update(o["override_id"], {"active": False})
    rec = table.insert({"override_id": new_id(ctx, "OVR"), "entity": entity, "entity_id": entity_id, "field": field, "ai_value": ai_value,
                        "value": value, "reason": reason.strip()[:500], "user_id": user.user_id, "created_at": now_iso(), "active": True})
    if entity == "recommendation":
        ctx.t("Recommendations").update(entity_id, {"status": "Overridden"})
    audit(ctx, user, f"Override on {entity} {entity_id}.{field}", "Overrides", rec["override_id"], {"value": value, "reason": reason[:200]})
    if ctx.enqueue:
        ctx.enqueue("recompute_campaign", {"campaign_id": cid})
    return rec


def remove_override(ctx: Ctx, user: CurrentUser, override_id: str) -> None:
    o = ctx.t("Overrides").get(override_id)
    if o is None or not o["active"]:
        raise AppError(ErrorCode.NOT_FOUND, "Override not found")
    user.require(Perm.OVERRIDE_HYPOTHESIS if o["entity"] == "hypothesis" else Perm.OVERRIDE)
    cid = _entity_campaign(ctx, o["entity"], o["entity_id"])
    get_campaign(ctx, user, cid)
    ctx.t("Overrides").update(override_id, {"active": False})
    if o["entity"] == "recommendation":
        ctx.t("Recommendations").update(o["entity_id"], {"status": "Open"})
    audit(ctx, user, f"Override removed on {o['entity']} {o['entity_id']}", "Overrides", override_id)
    if ctx.enqueue:
        ctx.enqueue("recompute_campaign", {"campaign_id": cid})


def apply_overrides_to_phase(ctx: Ctx, campaign_id: str, phase: str, res: dict[str, Any]) -> dict[str, Any]:
    o = active_override(ctx, "phase_score", f"{campaign_id}:{phase}", "score")
    if o:
        res = dict(res, ai_score=res["score"], score=float(o["value"]), override={k: o[k] for k in ("override_id", "value", "reason", "user_id", "created_at")})
        if res.get("coverage", 0) == 0:
            res["coverage"] = 100
    return res


# ===================================================================== recommendations
def generate_recommendations(ctx: Ctx, campaign_id: str, phase: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = get_setting(ctx, "recommendation")
    weights = {"p1": get_setting(ctx, "p1_weights")}.get(phase, {})
    gaps: list[tuple[float, str, str]] = []
    threshold = 100 - float(cfg["relative_gap_pct"])
    metrics = result.get("metrics") or {}
    if phase == "p1" and (metrics.get("rows") or 0) >= 20:
        for dim, v in (result.get("dims") or {}).items():
            if v is not None and v < threshold:
                gaps.append(((100 - v) * weights.get(dim, 10), f"p1:{dim}", f"GAP: {dim.replace('_', ' ')} at {v}% of target (n={metrics.get('rows')} contacts)"))
    if phase == "p2":
        em = metrics.get("email") or {}
        if (em.get("delivered") or 0) >= cfg["min_delivered"]:
            for dim, v in (em.get("dims") or {}).items():
                if v is not None and v < threshold:
                    gaps.append((100 - v, f"p2:email:{dim}", f"GAP: email {dim.replace('_', ' ')} at {v}% of benchmark (delivered n={em.get('delivered')}, "
                                                              f"CTR {em.get('ctr', {}).get('pct')}%, positive {em.get('positive', {}).get('pct')}%)"))
        li = metrics.get("linkedin") or {}
        if (li.get("requests") or 0) >= cfg["min_delivered"]:
            for dim, v in (li.get("dims") or {}).items():
                if v is not None and v < threshold:
                    gaps.append((100 - v, f"p2:li:{dim}", f"GAP: LinkedIn {dim.replace('_', ' ')} at {v}% of benchmark (requests n={li.get('requests')})"))
    if phase == "p3":
        dims_sum: dict[str, list[float]] = {}
        for s in ctx.t("Content_Scores").find(lambda s: s["campaign_id"] == campaign_id):
            for k, v in (s.get("scores") or {}).items():
                if isinstance(v, int | float):
                    dims_sum.setdefault(k, []).append(float(v))
        for k, vals in dims_sum.items():
            avg = sum(vals) / len(vals)
            if len(vals) >= 5 and avg < 60:
                gaps.append((60 - avg, f"p3:{k}", f"GAP: content dimension '{k}' averages {avg:.0f}/100 across {len(vals)} messages"))
        for f in ctx.t("Funnel_Diagnoses").find(lambda f: f["campaign_id"] == campaign_id):
            gaps.append((40, f"p3:funnel:{f['link_key']}:{f['pattern']}", f"GAP: funnel pattern '{f['pattern']}' – {f.get('explanation', '')}"))
    if phase == "p4":
        held = (metrics.get("completion") or {}).get("n") or 0
        if held >= 5:
            for key, label in (("next_step", "meetings with a committed next step"), ("poc_interest", "meetings with POC interest")):
                pct = (metrics.get(key) or {}).get("pct")
                if pct is not None and pct < 60:
                    gaps.append((60 - pct, f"p4:{key}", f"GAP: {label} {pct}% (n={held} held meetings)"))
    gaps = sorted(gaps, reverse=True)[: int(cfg["max_per_phase"])]
    table = ctx.t("Recommendations")
    existing = {r["gap_key"]: r for r in table.find(lambda r: r["campaign_id"] == campaign_id and r["phase"] == phase)}
    open_keys = {g[1] for g in gaps}
    for key, r in existing.items():
        if key not in open_keys and r["status"] == "Open":
            table.update(r["rec_id"], {"status": "Resolved"})
    new = [g for g in gaps if g[1] not in existing or existing[g[1]]["status"] == "Resolved"]
    if not new:
        return [r for r in existing.values() if r["status"] in ("Open", "Actioned", "Overridden")]
    sig = hashlib.sha256(json.dumps([g[2] for g in new]).encode()).hexdigest()
    if ctx.kv.get(f"recsig:{campaign_id}:{phase}") == sig:
        return list(existing.values())
    c = ctx.t("Campaigns").get(campaign_id) or {}
    try:
        res = ctx.ai.run("recommend", "\n".join(g[2] for g in new), header=f"Campaign: {c.get('name')}; solution: {c.get('solution')}; ICP: "
                         f"{c.get('industries')} / {c.get('target_titles')}", campaign_id=campaign_id, phase=phase.upper())
        items = res.output.model_dump()["items"]
    except AppError:
        items = []
    for i, g in enumerate(new):
        it = items[i] if i < len(items) else {"title": g[2].removeprefix("GAP: ")[:140], "evidence": g[2], "action": "Review and test a change",
                                               "angles": []}
        impact = "High" if g[0] >= 30 or i == 0 else "Medium"
        rec = {"rec_id": f"R-{phase.upper()}-{new_id(ctx, 'REC')[4:]}", "campaign_id": campaign_id, "phase": phase, "impact": impact,
               "title": it["title"], "evidence": f"{it['evidence']} [{g[2].removeprefix('GAP: ')}]"[:900], "action": it["action"],
               "angles": it.get("angles", []), "status": "Open", "hypothesis_ids": [], "gap_key": g[1], "created_at": now_iso()}
        if g[1] in existing:
            table.update(existing[g[1]]["rec_id"], {k: v for k, v in rec.items() if k not in ("rec_id",)})
        else:
            table.insert(rec)
    ctx.kv.set(f"recsig:{campaign_id}:{phase}", sig, ttl_s=7 * 24 * 3600)
    return table.find(lambda r: r["campaign_id"] == campaign_id and r["phase"] == phase and r["status"] != "Resolved")


def recommendation_action(ctx: Ctx, user: CurrentUser, rec_id: str, action: str, statement: str = "", metric: str = "") -> dict[str, Any]:
    user.require(Perm.HYPOTHESES)
    r = ctx.t("Recommendations").get(rec_id)
    if r is None:
        raise AppError(ErrorCode.NOT_FOUND, "Recommendation not found")
    get_campaign(ctx, user, r["campaign_id"])
    if action == "actioned":
        rec = ctx.t("Recommendations").update(rec_id, {"status": "Actioned"})
        audit(ctx, user, f"Recommendation {rec_id} actioned", "Recommendations", rec_id)
        return rec
    if action == "hypothesis":
        used = {h["statement"].lower() for h in ctx.t("Hypotheses").find(lambda h: h.get("rec_id") == rec_id)}
        if not statement:
            angle = next((a for a in r.get("angles") or [] if a["statement"].lower() not in used), None)
            if angle is None:
                raise AppError(ErrorCode.CONFLICT, "All suggested angles are already being tested; write your own")
            statement = angle["statement"]
        h = create_hypothesis(ctx, user, r["campaign_id"], statement, source="AI recommendation", phase=r["phase"].upper(), rec_id=rec_id)
        ctx.t("Recommendations").update(rec_id, {"hypothesis_ids": [*(r.get("hypothesis_ids") or []), h["hypothesis_id"]]})
        return h
    raise AppError(ErrorCode.VALIDATION_FAILED, "Unknown action")


# ===================================================================== decisions
def ai_decision(ctx: Ctx, campaign_id: str) -> dict[str, Any]:
    from app.services.analysis import scorecard

    sc = scorecard(ctx, campaign_id)
    if not sc:
        return {}
    hyps = ctx.t("Hypotheses").find(lambda h: h["campaign_id"] == campaign_id)
    summary = {ph: {"score": r.get("score"), "coverage": r.get("coverage"), "status": r.get("status")} for ph, r in sc.items()}
    facts = json.dumps({"scorecard": summary, "hypotheses": [{"statement": h["statement"], "result": h["result"]} for h in hyps][:20]})
    try:
        out = ctx.ai.run("decision", facts, campaign_id=campaign_id, phase="Scorecard").output.model_dump()
    except AppError:
        b = (sc.get("overall") or {}).get("status")
        out = {"decision": {"Continue / Scale": "Scale", "Optimize": "Optimize", "Pause / Reassess": "Pause"}.get(str(b), "Wait for more data"),
               "rationale": "Based on the overall score band (AI unavailable).", "considerations": []}
    return out


def record_decision(ctx: Ctx, user: CurrentUser, campaign_id: str, accept: bool, decision: str, comments: str) -> dict[str, Any]:
    user.require(Perm.DECIDE)
    get_campaign(ctx, user, campaign_id)
    ai = ai_decision(ctx, campaign_id)
    if accept:
        decision, comments = ai.get("decision", ""), comments or "Accepted as recommended"
    else:
        if decision not in ("Scale", "Continue", "Optimize", "Pause", "Reassess after next WBR", "Stop") or len(comments.strip()) < 5:
            raise AppError(ErrorCode.OVERRIDE_REASON_REQUIRED, "Choose a decision and give the reason for overriding the AI recommendation")
    rec = ctx.t("Decisions").insert({"decision_id": new_id(ctx, "DEC"), "campaign_id": campaign_id, "ai_recommendation": ai.get("decision", ""),
                                     "decision": decision, "accepted": accept, "owner_id": user.user_id, "owner_name": user.name,
                                     "comments": comments.strip()[:1000], "created_at": now_iso()})
    audit(ctx, user, f"Decision on {campaign_id}: {decision} ({'accepted' if accept else 'override'})", "Decisions", rec["decision_id"])
    return rec


def system_user() -> CurrentUser:
    return SYSTEM
