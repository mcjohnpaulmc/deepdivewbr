"""Metrics and scores for P1–P4 and the overall scorecard (spec §4.5–4.11).

All arithmetic happens here, in code. Missing values are None (shown as N/A),
never zero; weights are rescaled over what is available. Every rate carries
its numerator and denominator.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from app.services.common import Ctx, get_setting
from app.store.tables import now_iso

DM_SENIORITY = {"c-level", "vp", "director", "head"}
DM_TITLE = re.compile(r"\b(chief|ceo|cfo|cto|coo|cmo|cio|vp|vice president|director|head|founder|owner|president|partner)\b", re.I)


def rate(n: float, d: float) -> dict[str, Any]:
    return {"n": n, "d": d, "pct": round(100.0 * n / d, 2) if d else None}


def measure(actual: float | None, benchmark: float) -> float | None:
    if actual is None or benchmark <= 0:
        return None
    return round(min(100.0, 100.0 * actual / benchmark), 1)


def weighted(dims: dict[str, float | None], weights: dict[str, float]) -> tuple[float | None, int]:
    avail = {k: v for k, v in dims.items() if v is not None and weights.get(k, 0) > 0}
    total_w = sum(weights.values()) or 1
    w = sum(weights[k] for k in avail)
    if not w:
        return None, 0
    return round(sum(v * weights[k] for k, v in avail.items()) / w, 1), round(100 * w / total_w)


def z_test(x1: float, n1: float, x2: float, n2: float) -> float | None:
    if n1 <= 0 or n2 <= 0:
        return None
    p = (x1 + x2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)) if 0 < p < 1 else 0
    return round((x1 / n1 - x2 / n2) / se, 2) if se else None


def rows(ctx: Ctx, table: str, campaign_id: str) -> list[dict[str, Any]]:
    return list(ctx.t(table).find(lambda r: r["campaign_id"] == campaign_id and r["status"] != "pending_approval"))


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(t) > 2}


def _domain(url: str) -> str:
    u = re.sub(r"^https?://", "", (url or "").strip().lower())
    return u.split("/")[0].removeprefix("www.")


# ------------------------------------------------------------------ P1
def p1(ctx: Ctx, c: dict[str, Any]) -> dict[str, Any]:
    aud = [r["data"] for r in rows(ctx, "Audience", c["campaign_id"])]
    if not aud:
        return {"score": None, "coverage": 0, "status": "No data", "dims": {}, "metrics": {}}
    b = get_setting(ctx, "benchmarks")
    w = get_setting(ctx, "p1_weights")
    emails = {str(a.get("Contact Email", "")).lower() for a in aud if a.get("Contact Email")}
    companies = {_domain(str(a.get("Company Website", ""))) or str(a.get("Company Name", "")).lower() for a in aud}
    cpc = len(emails) / max(1, len(companies))
    dm = sum(1 for a in aud if str(a.get("Seniority", "")).lower() in DM_SENIORITY or DM_TITLE.search(str(a.get("Job Title", ""))))
    ind_t, geo_t = _tokens(c.get("industries", "")), _tokens(c.get("geography", ""))
    ind_match = sum(1 for a in aud if ind_t & _tokens(f"{a.get('Industry', '')} {a.get('Sub-industry', '')}")) if ind_t else None
    geo_match = sum(1 for a in aud if geo_t & _tokens(str(a.get("Geography", "")))) if geo_t else None
    size_t = _tokens(c.get("company_size", ""))
    key_fields = ["Company Website", "Contact Name", "Job Title", "Industry", "Geography", "Contact Email", "LinkedIn Profile", "Seniority"]
    completeness = sum(sum(1 for f in key_fields if str(a.get(f, "")).strip()) / len(key_fields) for a in aud) / len(aud) * 100
    icp = None
    if ind_match is not None:
        fit = [bool(ind_t & _tokens(f"{a.get('Industry', '')} {a.get('Sub-industry', '')}"))
               and (not size_t or bool(size_t & _tokens(str(a.get("Company Size", ""))))) for a in aud]
        icp = 100.0 * sum(fit) / len(aud)
    ind_geo_parts = [x for x in (ind_match, geo_match) if x is not None]
    dims = {
        "icp_fit": round(icp, 1) if icp is not None else None,
        "decision_maker": round(100.0 * dm / len(aud), 1),
        "industry_geo": round(100.0 * sum(ind_geo_parts) / (len(aud) * len(ind_geo_parts)), 1) if ind_geo_parts else None,
        "account_coverage": measure(cpc, float(b["contacts_per_company"])),
        "completeness": round(completeness, 1),
    }
    score, cov = weighted(dims, w)
    metrics = {"contacts": len(emails), "rows": len(aud), "companies": len(companies), "contacts_per_company": round(cpc, 2),
               "decision_makers": rate(dm, len(aud)), "duplicates": len(aud) - len(emails),
               "seniority": _dist(aud, "Seniority"), "industry": _dist(aud, "Industry"), "geography": _dist(aud, "Geography")}
    return {"score": score, "coverage": cov, "status": "Scored" if score is not None else "No data", "dims": dims, "metrics": metrics}


def _dist(items: list[dict[str, Any]], key: str, top: int = 8) -> list[tuple[str, int]]:
    counts: dict[str, int] = defaultdict(int)
    for a in items:
        counts[str(a.get(key) or "Not stated")] += 1
    return sorted(counts.items(), key=lambda kv: -kv[1])[:top]


# ------------------------------------------------------------------ P2
def email_totals(email_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A/B de-duplication: when a group (batch, geo, stage, date) has an 'Overall' row, its variant rows aren't added to totals."""
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in email_rows:
        d = r["data"]
        groups[(str(d.get("Batch")), str(d.get("Geo")), str(d.get("Email Stage")), r["row_date"])].append(d)
    out = []
    for items in groups.values():
        overall = [d for d in items if d.get("A/B Variant") == "Overall"]
        out.extend(overall if overall else items)
    return out


def _sum(items: list[dict[str, Any]], key: str) -> int:
    return sum(int(d.get(key) or 0) for d in items)


def p2(ctx: Ctx, c: dict[str, Any]) -> dict[str, Any]:
    b, th = get_setting(ctx, "benchmarks"), get_setting(ctx, "thresholds")
    cid = c["campaign_id"]
    em_rows, li_rows = rows(ctx, "Email_Activity", cid), rows(ctx, "LinkedIn_Activity", cid)
    sl_rows, resp = rows(ctx, "Smartlink_Activity", cid), [r["data"] for r in rows(ctx, "Responses", cid)]
    metrics: dict[str, Any] = {}
    channel_scores: dict[str, tuple[float | None, int, int]] = {}
    if em_rows:
        tot = email_totals(em_rows)
        sent, deliv = _sum(tot, "Total Sent"), _sum(tot, "Delivered")
        contacts = sum(int(d.get("Total Sent") or 0) for d in tot if str(d.get("Email Stage")) == "Initial") or sent
        f1 = sum(int(d.get("Total Sent") or 0) for d in tot if str(d.get("Email Stage")) == "Followup1")
        pos = sum(int(r["data"].get("Positive Replies") or 0) for r in em_rows if r["data"].get("A/B Variant") != "Overall") \
            if any(r["data"].get("A/B Variant") != "Overall" for r in em_rows) else _sum(tot, "Positive Replies")
        email_resp = [r for r in resp if r.get("Channel") == "Email"]
        meet = sum(1 for r in email_resp if r.get("Response Type") == "Meeting interest" or str(r.get("Meeting Requested")) == "Yes")
        clicks, lpv, lpc = _sum(tot, "Unique User Clicks"), _sum(tot, "Landing Page Visits"), _sum(tot, "Landing Page Conversions")
        m = {"sent": sent, "delivered": deliv, "contacts": contacts, "delivery": rate(deliv, sent), "open": rate(_sum(tot, "Unique Opens"), deliv),
             "ctr": rate(clicks, deliv), "bot_clicks": rate(_sum(tot, "Bot Clicks"), _sum(tot, "Overall Clicks")),
             "positive": rate(pos, contacts), "replies": rate(_sum(tot, "Replies"), deliv), "follow_up": rate(f1, contacts),
             "meeting_interest": rate(meet, contacts), "lp_visit": rate(lpv, clicks), "lp_conversion": rate(lpc, lpv),
             "unsubscribe": rate(_sum(tot, "Unsubscribes"), deliv)}
        m["by_stage"] = _breakdown(tot, "Email Stage")
        m["by_batch"] = _breakdown(tot, "Batch")
        m["ab_tests"] = _ab_tests(em_rows)
        dims = {"delivery": 100.0 if (m["delivery"]["pct"] or 0) >= b["delivery_pct"] else measure(max(0.0, (m["delivery"]["pct"] or 0) - 90), b["delivery_pct"] - 90),
                "ctr": measure(m["ctr"]["pct"], b["ctr_pct"]), "positive_reply": measure(m["positive"]["pct"], b["positive_reply_pct"]),
                "follow_up": measure(m["follow_up"]["pct"], b["follow_up_pct"]),
                "meeting_interest": measure(m["meeting_interest"]["pct"], b["meeting_interest_pct"])}
        s, cov = weighted(dims, get_setting(ctx, "p2_email_weights"))
        m["dims"], m["score"] = dims, s
        metrics["email"] = m
        channel_scores["email"] = (s, cov, contacts)
    if li_rows:
        d = [r["data"] for r in li_rows]
        req, acc, msgs = _sum(d, "Connection Requests Sent"), _sum(d, "Accepted"), _sum(d, "Messages Sent")
        rep, pos, mi = _sum(d, "Replies"), _sum(d, "Positive Replies"), _sum(d, "Meeting Interest")
        m = {"requests": req, "acceptance": rate(acc, req), "messages": msgs, "replies": rate(rep, msgs), "positive": rate(pos, msgs),
             "meeting_interest": rate(mi, acc or req), "pending": _sum(d, "Pending")}
        dims = {"acceptance": measure(m["acceptance"]["pct"], b["li_acceptance_pct"]), "positive_response": measure(m["positive"]["pct"], b["li_positive_pct"]),
                "follow_up": measure(100.0 * msgs / acc if acc else None, 100.0), "meaningful": measure(m["replies"]["pct"], 2 * b["li_positive_pct"]),
                "meeting_interest": measure(m["meeting_interest"]["pct"], b["meeting_interest_pct"] * 4)}
        s, cov = weighted(dims, get_setting(ctx, "p2_linkedin_weights"))
        m["dims"], m["score"] = dims, s
        metrics["linkedin"] = m
        channel_scores["linkedin"] = (s, cov, acc or req)
    if sl_rows:
        d = [r["data"] for r in sl_rows]
        views = _sum(d, "Views")
        avg = (sum(int(x.get("Avg View Time (sec)") or 0) * int(x.get("Views") or 0) for x in d) / views) if views else None
        metrics["smartlinks"] = {"views": views, "unique_viewers": _sum(d, "Unique Viewers"), "identified": _sum(d, "Viewers Identified"),
                                 "avg_view_time_s": round(avg, 1) if avg is not None else None,
                                 "by_link": _breakdown(d, "Smart Link Name", keys=("Views", "Unique Viewers"))}
    if resp:
        metrics["responses"] = {"total": len(resp), "by_type": _dist(resp, "Response Type", 10),
                                "pipeline_usd": sum(int(r.get("Deal Amount (USD)") or 0) for r in resp)}
    scored = {k: v for k, v in channel_scores.items() if v[0] is not None}
    score = None
    if scored:
        weight = sum(max(1, v[2]) for v in scored.values())
        score = round(sum(v[0] * max(1, v[2]) for v in scored.values()) / weight, 1)  # type: ignore[operator]
    gate = None if score is None else "Pass" if score >= th["gate1_pass"] else "Watch" if score >= th["gate1_watch"] else "Flag for review"
    return {"score": score, "coverage": 100 if score is not None else 0, "status": "Scored" if score is not None else "No data",
            "dims": {k: v[0] for k, v in channel_scores.items()}, "metrics": metrics, "gate1": gate}


def _breakdown(items: list[dict[str, Any]], key: str, keys: tuple[str, ...] = ("Delivered", "Unique User Clicks", "Positive Replies")) -> list[dict[str, Any]]:
    g: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for d in items:
        for k in keys:
            g[str(d.get(key) or "—")][k] += int(d.get(k) or 0)
    out = []
    for name, vals in g.items():
        row: dict[str, Any] = {"name": name, **vals}
        if "Delivered" in vals:
            row["ctr_pct"] = round(100.0 * vals.get("Unique User Clicks", 0) / vals["Delivered"], 2) if vals["Delivered"] else None
        out.append(row)
    return sorted(out, key=lambda r: r["name"])


def _ab_tests(email_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for r in email_rows:
        d = r["data"]
        if str(d.get("A/B Variant", "")).startswith("Variant"):
            groups[(str(d.get("Batch")), str(d.get("Geo")), str(d.get("Email Stage")), r["row_date"])].append(d)
    out = []
    for (batch, geo, stage, day), items in groups.items():
        if len(items) < 2:
            continue
        a, bb = items[0], items[1]
        da, db = int(a.get("Delivered") or 0), int(bb.get("Delivered") or 0)
        out.append({"batch": batch, "geo": geo, "stage": stage, "date": day,
                    "a": {"label": a.get("A/B Variant"), "subject": a.get("Subject Line"), "delivered": da, "ctr": rate(int(a.get("Unique User Clicks") or 0), da),
                          "open": rate(int(a.get("Unique Opens") or 0), da)},
                    "b": {"label": bb.get("A/B Variant"), "subject": bb.get("Subject Line"), "delivered": db, "ctr": rate(int(bb.get("Unique User Clicks") or 0), db),
                          "open": rate(int(bb.get("Unique Opens") or 0), db)},
                    "z_ctr": z_test(int(a.get("Unique User Clicks") or 0), da, int(bb.get("Unique User Clicks") or 0), db),
                    "z_open": z_test(int(a.get("Unique Opens") or 0), da, int(bb.get("Unique Opens") or 0), db)})
    return out


# ------------------------------------------------------------------ P3 / P4 aggregation (scores produced by content/meetings services)
def p3(ctx: Ctx, c: dict[str, Any]) -> dict[str, Any]:
    cid = c["campaign_id"]
    samp = get_setting(ctx, "p3_sampling")
    scores = ctx.t("Content_Scores").find(lambda s: s["campaign_id"] == cid)
    by_channel: dict[str, list[float]] = defaultdict(list)
    for s in scores:
        if s.get("overall") is not None:
            by_channel[s["channel"]].append(float(s["overall"]))
    messages = rows(ctx, "Content_Messages", cid)
    sent_by_channel = defaultdict(int)
    for m in messages:
        sent_by_channel[str(m["data"].get("Channel"))] += 1
    channels = {}
    for ch, vals in by_channel.items():
        channels[ch] = {"analysed": len(vals), "messages": sent_by_channel.get(ch, 0), "score": round(sum(vals) / len(vals), 1) if vals else None,
                        "sufficient": len(vals) >= samp["min"]}
    usable = {ch: v for ch, v in channels.items() if v["sufficient"] and v["score"] is not None}
    links = ctx.t("Link_Scores").find(lambda s: s["campaign_id"] == cid)
    funnels = ctx.t("Funnel_Diagnoses").find(lambda f: f["campaign_id"] == cid)
    if not usable:
        status = "Insufficient data" if messages else "No data"
        return {"score": None, "coverage": 0, "status": status, "dims": {}, "metrics": {"channels": channels, "links": len(links),
                                                                                          "funnels": len(funnels)}}
    total = sum(v["analysed"] for v in usable.values())
    score = round(sum(v["score"] * v["analysed"] for v in usable.values()) / total, 1)
    return {"score": score, "coverage": 100, "status": "Scored", "dims": {ch: v["score"] for ch, v in usable.items()},
            "metrics": {"channels": channels, "links": len(links), "funnels": len(funnels)}}


def p4(ctx: Ctx, c: dict[str, Any]) -> dict[str, Any]:
    cid = c["campaign_id"]
    meetings = rows(ctx, "Meetings", cid)
    analyses = {a["meeting_key"]: a for a in ctx.t("Meeting_Analyses").find(lambda a: a["campaign_id"] == cid)}
    if not meetings:
        return {"score": None, "coverage": 0, "status": "No data", "dims": {}, "metrics": {}}
    st = defaultdict(int)
    for m in meetings:
        st[str(m["data"].get("Meeting Status") or "Unknown")] += 1
    held = [m for m in meetings if m["data"].get("Meeting Status") == "Held"]
    scored = [float(analyses[m["row_key"]]["score"]) for m in held if m["row_key"] in analyses and analyses[m["row_key"]].get("score") is not None]
    poc = sum(1 for m in held if str(m["data"].get("POC Interest")) == "Yes")
    nxt = sum(1 for m in held if str(m["data"].get("Next Step") or "").strip())
    metrics = {"total": len(meetings), "by_status": dict(st), "completion": rate(len(held), len(held) + st.get("No-show", 0) + st.get("Cancelled", 0)),
               "next_step": rate(nxt, len(held)), "poc_interest": rate(poc, len(held)), "analysed": len(scored)}
    if not scored:
        return {"score": None, "coverage": 0, "status": "Awaiting analysis" if held else "No held meetings", "dims": {}, "metrics": metrics}
    return {"score": round(sum(scored) / len(scored), 1), "coverage": 100, "status": "Scored", "dims": {}, "metrics": metrics}


# ------------------------------------------------------------------ overall
def band(ctx: Ctx, score: float | None) -> str:
    th = get_setting(ctx, "thresholds")
    if score is None:
        return "Insufficient Data"
    return "Continue / Scale" if score >= th["scale"] else "Optimize" if score >= th["optimize"] else "Pause / Reassess"


def compute_campaign(ctx: Ctx, campaign_id: str) -> dict[str, Any]:
    from app.services.insights import apply_overrides_to_phase

    c = ctx.t("Campaigns").get(campaign_id)
    if c is None:
        return {}
    phases = {"p1": p1(ctx, c), "p2": p2(ctx, c), "p3": p3(ctx, c), "p4": p4(ctx, c)}
    recs = []
    for ph, res in phases.items():
        res = apply_overrides_to_phase(ctx, campaign_id, ph, res)
        phases[ph] = res
        recs.append({"score_key": f"{campaign_id}:{ph}", "campaign_id": campaign_id, "phase": ph, "score": res["score"], "coverage": res["coverage"],
                     "dims": res["dims"], "metrics": res["metrics"], "status": res["status"], "computed_at": now_iso()})
    ov = overall(ctx, {k: v["score"] for k, v in phases.items()})
    recs.append({"score_key": f"{campaign_id}:overall", "campaign_id": campaign_id, "phase": "overall", "score": ov["score"],
                 "coverage": ov["coverage"], "dims": {k: v["score"] for k, v in phases.items()}, "metrics": {"band": ov["band"], "confidence": ov["confidence"]},
                 "status": ov["band"], "computed_at": now_iso()})
    ctx.t("Phase_Scores").upsert_many(recs)
    return {"phases": phases, "overall": ov}


def overall(ctx: Ctx, scores: dict[str, float | None]) -> dict[str, Any]:
    w = get_setting(ctx, "phase_weights")
    th = get_setting(ctx, "thresholds")
    s, cov = weighted(dict(scores.items()), w)
    if cov < th["insufficient_coverage_pct"]:
        s = None
    conf = "High" if cov >= 80 else "Medium" if cov > 50 else "Low" if cov >= th["insufficient_coverage_pct"] else "—"
    return {"score": s, "coverage": cov, "band": band(ctx, s), "confidence": conf}


def scorecard(ctx: Ctx, campaign_id: str) -> dict[str, Any]:
    rows_ = {r["phase"]: r for r in ctx.t("Phase_Scores").find(lambda r: r["campaign_id"] == campaign_id)}
    if "overall" not in rows_:
        res = compute_campaign(ctx, campaign_id)
        if not res:
            return {}
        rows_ = {r["phase"]: r for r in ctx.t("Phase_Scores").find(lambda r: r["campaign_id"] == campaign_id)}
    return rows_
