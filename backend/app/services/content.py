"""P3: message sampling and scoring, linked content (landing pages, Drive decks/flyers, Smart Links), funnel diagnosis (spec §4.7)."""

from __future__ import annotations

import hashlib
import logging
import re
from html.parser import HTMLParser
from typing import Any

from app.core.errors import AppError
from app.core.ssrf import fetch_public
from app.services.analysis import p2, rows, weighted
from app.services.common import Ctx, get_setting, new_id, require_drive_access, row_owner_email
from app.store.google import file_id_from_url
from app.store.tables import now_iso

MAX_SNAPSHOT_CHARS = 40_000

log = logging.getLogger("ci.content")


# ------------------------------------------------------------------ sampling
def sample_messages(ctx: Ctx, campaign_id: str) -> dict[str, list[tuple[dict[str, Any], str]]]:
    cfg = get_setting(ctx, "p3_sampling")
    msgs = rows(ctx, "Content_Messages", campaign_id)
    replies = [r["data"] for r in rows(ctx, "Responses", campaign_id)]
    positive_stages = {str(r.get("Stage Replied To") or "").lower() for r in replies if r.get("Response Type") in ("Positive", "Meeting interest")}
    out: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for ch in ("Email", "LinkedIn"):
        items = [m for m in msgs if m["data"].get("Channel") == ch]
        if len(items) < cfg["min"]:
            out[ch] = []
            continue
        chosen: list[tuple[dict[str, Any], str]] = []
        seen_tpl: set[tuple[str, str]] = set()
        for m in items:  # 1) one per unique template / variant
            tpl = (str(m["data"].get("Message Stage")), str(m["data"].get("Variant") or ""))
            if tpl not in seen_tpl:
                seen_tpl.add(tpl)
                chosen.append((m, "Unique template / variant"))
        rest = [m for m in items if m not in [c[0] for c in chosen]]
        for m in rest:  # 2) messages that got positive replies
            if str(m["data"].get("Message Stage") or "").lower() in positive_stages:
                chosen.append((m, "Got a positive reply"))
        rest = [m for m in items if m not in [c[0] for c in chosen]]
        chosen += [(m, "Contrast (no reply / negative)") for m in rest]  # 3) contrast
        out[ch] = chosen[: cfg["max"]]
    return out


def _dims_for(ctx: Ctx, channel: str) -> dict[str, float]:
    return get_setting(ctx, "p3_email_weights" if channel == "Email" else "p3_linkedin_weights")


def score_messages(ctx: Ctx, campaign_id: str, user_id: str = "system", bulk: bool = False, approved: bool = False) -> int:
    c = ctx.t("Campaigns").get(campaign_id) or {}
    replies = [r["data"] for r in rows(ctx, "Responses", campaign_id)]
    link_scores = {s["link_key"]: s for s in ctx.t("Link_Scores").find(lambda s: s["campaign_id"] == campaign_id)}
    links = {str(r["data"].get("Link Name") or "").strip().lower(): r["row_key"] for r in rows(ctx, "Linked_Content", campaign_id)}
    samples = sample_messages(ctx, campaign_id)
    keep = {m["row_key"] for ch in samples.values() for m, _ in ch}
    for s in ctx.t("Content_Scores").find(lambda s: s["campaign_id"] == campaign_id and s["message_key"] not in keep):
        ctx.t("Content_Scores").archive(s["score_id"])
    n = 0
    for ch, chosen in samples.items():
        weights = _dims_for(ctx, ch)
        ai_dims = [d for d in weights if d != "Linked content"]
        for m, reason in chosen:
            d = m["data"]
            stage = str(d.get("Message Stage") or "")
            stage_replies = [r.get("Reply Text", "") for r in replies if str(r.get("Stage Replied To") or "") == stage and r.get("Channel") == ch][:10]
            text = (f"Channel: {ch}\nStage: {stage}\nVariant: {d.get('Variant', '')}\nSubject: {d.get('Subject Line', '')}\nCTA: {d.get('CTA', '')}\n"
                    f"Personalisation: {d.get('Personalisation Used', '')}\n---\n{d.get('Message Body', '')}\n---\nReplies to this stage:\n"
                    + "\n".join(f"- {r}" for r in stage_replies))
            sig = hashlib.sha256((text + str(sorted(weights.items()))).encode()).hexdigest()
            if ctx.kv.get(f"msgsig:{m['row_key']}") == sig and ctx.t("Content_Scores").get(m["row_key"]):
                _refresh_linked_dim(ctx, m, weights, links, link_scores)
                continue
            header = (f"Campaign ICP: {c.get('industries', '')}; titles: {c.get('target_titles', '')}; offer: {c.get('solution_pitch', '')}. "
                      f"Dimensions to score: {', '.join(ai_dims)}")
            res = ctx.ai.run("content_score", text, header=header, campaign_id=campaign_id, phase="P3", user_id=user_id, bulk=bulk,
                             estimated_usd=0.02, approved=approved)
            out = res.output.model_dump()
            scores = {k: max(0, min(100, int(v))) for k, v in out["scores"].items() if k in ai_dims}
            scores["Linked content"] = _linked_score(d, links, link_scores)
            overall, _ = weighted({k: (float(v) if v is not None else None) for k, v in scores.items()}, weights)
            ctx.t("Content_Scores").upsert_many([{"score_id": m["row_key"], "campaign_id": campaign_id, "channel": ch, "message_key": m["row_key"],
                                                  "scores": scores, "overall": overall,
                                                  "findings": {"findings": out["findings"], "objections": out["objections"], "evidence": out["evidence"],
                                                               "confidence": out["confidence"]},
                                                  "sample_reason": reason, "model": res.model, "prompt_version": res.prompt_version,
                                                  "created_at": now_iso(), "archived": False}])
            ctx.kv.set(f"msgsig:{m['row_key']}", sig, ttl_s=90 * 24 * 3600)
            n += 1
    return n


def _linked_score(d: dict[str, Any], links: dict[str, str], link_scores: dict[str, dict[str, Any]]) -> float | None:
    names = [x.strip().lower() for x in str(d.get("Links in Message") or "").split(",") if x.strip()]
    vals = [float(link_scores[links[n]]["overall"]) for n in names if n in links and links[n] in link_scores and link_scores[links[n]].get("overall") is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _refresh_linked_dim(ctx: Ctx, m: dict[str, Any], weights: dict[str, float], links: dict[str, str], link_scores: dict[str, dict[str, Any]]) -> None:
    s = ctx.t("Content_Scores").get(m["row_key"])
    if not s:
        return
    scores = dict(s["scores"] or {})
    new = _linked_score(m["data"], links, link_scores)
    if scores.get("Linked content") != new:
        scores["Linked content"] = new
        overall, _ = weighted({k: (float(v) if v is not None else None) for k, v in scores.items()}, weights)
        ctx.t("Content_Scores").update(s["score_id"], {"scores": scores, "overall": overall})


# ------------------------------------------------------------------ linked content
class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.headings: list[str] = []
        self.title = ""
        self.form_fields = 0
        self.viewport = False
        self._skip = 0
        self._tag = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tag = tag
        if tag in ("script", "style", "noscript", "svg", "template"):
            self._skip += 1
        if tag in ("input", "select", "textarea") and dict(attrs).get("type") not in ("hidden", "submit", "button"):
            self.form_fields += 1
        if tag == "meta" and dict(attrs).get("name", "") == "viewport":
            self.viewport = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg", "template") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        t = " ".join(data.split())
        if not t:
            return
        if self._tag == "title" and not self.title:
            self.title = t
        elif self._tag in ("h1", "h2", "h3"):
            self.headings.append(t)
        self.parts.append(t)


def html_to_text(html: str) -> tuple[str, dict[str, Any]]:
    p = _TextExtractor()
    try:
        p.feed(html[:3_000_000])
    except Exception as exc:  # malformed markup: keep whatever was parsed before the error
        log.info("html_parse_partial", extra={"fields": {"error": type(exc).__name__}})
    text = f"TITLE: {p.title}\nHEADINGS: {' | '.join(p.headings[:20])}\nFORM FIELDS: {p.form_fields}\n---\n" + "\n".join(p.parts)
    return text[:MAX_SNAPSHOT_CHARS], {"form_fields": p.form_fields, "viewport": p.viewport, "title": p.title}


def _read_link(ctx: Ctx, d: dict[str, Any], owner_email: str = "") -> tuple[str, str, str, dict[str, Any]]:
    """Return (status, text, final_url/revision, extra). Drive files are read only if the row's owner can open them."""
    ltype = str(d.get("Link Type") or "")
    url = str(d.get("URL") or "")
    if ltype == "Landing page" or (ltype == "Other" and not re.match(r"^https://(docs|drive)\.google\.com/", url)):
        res = fetch_public(url if url.startswith("http") else "https://" + url, ctx.settings.max_fetch_mb * 1024 * 1024)
        text, extra = html_to_text(res.text) if "html" in res.content_type else (res.text[:MAX_SNAPSHOT_CHARS], {})
        return "readable", text, res.final_url, extra
    if ltype in ("Google Drive deck", "Google Drive flyer"):
        fid = file_id_from_url(url)
        require_drive_access(ctx, fid, owner_email)
        meta = ctx.ws.file_meta(fid)
        return "readable", ctx.ws.export_text(fid)[:MAX_SNAPSHOT_CHARS], str(meta.get("version", "")), {}
    if ltype == "Sales Navigator Smart Link":
        copy_url = str(d.get("Google Drive Copy") or "")
        if not copy_url:
            return "drive copy required", "", "", {}
        fid = file_id_from_url(copy_url)
        require_drive_access(ctx, fid, owner_email)
        meta = ctx.ws.file_meta(fid)
        return "readable", ctx.ws.export_text(fid)[:MAX_SNAPSHOT_CHARS], str(meta.get("version", "")), {}
    return "not analysed", "", "", {}


def snapshot_and_score_links(ctx: Ctx, campaign_id: str, user_id: str = "system") -> int:
    c = ctx.t("Campaigns").get(campaign_id) or {}
    messages = rows(ctx, "Content_Messages", campaign_id)
    n = 0
    for link in rows(ctx, "Linked_Content", campaign_id):
        d = link["data"]
        try:
            status, text, ref, extra = _read_link(ctx, d, row_owner_email(ctx, link))
            msg = ""
        except AppError as exc:
            status, text, ref, extra, msg = ("login required" if exc.code.value == "LINK_NOT_PUBLIC" else "unreadable"), "", "", {}, exc.message
        h = hashlib.sha256(text.encode()).hexdigest() if text else ""
        last = sorted(ctx.t("Link_Snapshots").find(lambda s, k=link["row_key"]: s["link_key"] == k), key=lambda s: s["captured_at"])
        if not last or last[-1]["content_hash"] != h or last[-1]["status"] != status:
            snap = ctx.t("Link_Snapshots").insert({"snapshot_id": new_id(ctx, "SNP"), "link_key": link["row_key"], "campaign_id": campaign_id,
                                                   "captured_at": now_iso(), "content_hash": h, "text": text, "status": status, "message": msg[:300],
                                                   "final_url": ref if status == "readable" and ref.startswith("http") else "",
                                                   "revision": "" if ref.startswith("http") else ref})
        else:
            snap = last[-1]
        if status != "readable":
            continue
        existing = ctx.t("Link_Scores").find(lambda s, sid=snap["snapshot_id"]: s["snapshot_id"] == sid)
        if existing:
            continue
        name = str(d.get("Link Name") or "").strip().lower()
        using = [m["data"] for m in messages if name and name in str(m["data"].get("Links in Message") or "").lower()]
        msg_text = "\n---\n".join(f"[{u.get('Channel')} {u.get('Message Stage')}] Subject: {u.get('Subject Line', '')}\n{u.get('Message Body', '')}"
                                  for u in using[:3]) or "(message text not provided)"
        header = (f"Link type: {d.get('Link Type')}; offer/CTA on page per salesperson: {d.get('Offer / CTA on the Page', '')}; "
                  f"form fields detected: {extra.get('form_fields', 'n/a')}; campaign ICP: {c.get('industries', '')}. Messages linking here:\n{msg_text[:6000]}")
        res = ctx.ai.run("link_score", text, header=header, campaign_id=campaign_id, phase="P3", user_id=user_id)
        out = res.output.model_dump()
        dims = {k: out[k] for k in ("message_match", "value_proposition", "proof", "cta_friction", "clarity_length")}
        if d.get("Link Type") == "Landing page":
            dims["mobile"] = 80 if extra.get("viewport") else 30
        overall = round(sum(dims.values()) / len(dims), 1)
        ctx.t("Link_Scores").insert({"score_id": new_id(ctx, "LSC"), "link_key": link["row_key"], "snapshot_id": snap["snapshot_id"],
                                     "campaign_id": campaign_id, "scores": dims, "overall": overall,
                                     "findings": {"findings": out["findings"], "confidence": out["confidence"]}, "model": res.model,
                                     "created_at": now_iso()})
        n += 1
    return n


def diagnose_funnel(ctx: Ctx, campaign_id: str) -> list[dict[str, Any]]:
    c = ctx.t("Campaigns").get(campaign_id)
    if c is None:
        return []
    b = get_setting(ctx, "benchmarks")
    m = p2(ctx, c)["metrics"]
    em, li, sl = m.get("email") or {}, m.get("linkedin") or {}, m.get("smartlinks") or {}
    links = rows(ctx, "Linked_Content", campaign_id)
    found: list[tuple[str, str, dict[str, Any]]] = []
    if (em.get("delivered") or 0) >= 100:
        ctr, opn = em["ctr"]["pct"] or 0, em["open"]["pct"] or 0
        lp_c, lp_v = em["lp_conversion"], em["lp_visit"]
        if opn >= 30 and ctr < b["ctr_pct"] / 2:
            found.append(("", "Opens OK, link clicks low", {"open": em["open"], "ctr": em["ctr"]}))
        if ctr >= b["ctr_pct"] * 0.8 and (lp_c.get("d") or 0) >= 30 and (lp_c["pct"] or 0) < b["lp_conversion_pct"] / 2:
            for lk in [x for x in links if x["data"].get("Link Type") == "Landing page" and x["data"].get("Channel") == "Email"] or [None]:
                found.append((lk["row_key"] if lk else "", "Clicks high, landing-page conversions low", {"ctr": em["ctr"], "lp_conversion": lp_c, "lp_visit": lp_v}))
    if (sl.get("views") or 0) >= 30 and sl.get("avg_view_time_s") is not None:
        avg = sl["avg_view_time_s"]
        for lk in [x for x in links if x["data"].get("Link Type") == "Sales Navigator Smart Link"] or [None]:
            if avg < b["smartlink_view_s"] / 2:
                found.append((lk["row_key"] if lk else "", "Smart Link views high, view time short", {"views": sl["views"], "avg_view_time_s": avg}))
            elif avg >= b["smartlink_view_s"] and li and (li.get("positive", {}).get("pct") or 0) < b["li_positive_pct"] / 2:
                found.append((lk["row_key"] if lk else "", "View time good, few replies", {"avg_view_time_s": avg, "li_positive": li.get("positive")}))
    table = ctx.t("Funnel_Diagnoses")
    current = {(f["link_key"], f["pattern"]): f for f in table.find(lambda f: f["campaign_id"] == campaign_id)}
    keep = set()
    out = []
    for link_key, pattern, rates in found:
        keep.add((link_key, pattern))
        if (link_key, pattern) in current:
            table.update(current[(link_key, pattern)]["diag_id"], {"rates": rates})
            out.append(current[(link_key, pattern)])
            continue
        snap = sorted(ctx.t("Link_Snapshots").find(lambda s, lk=link_key: s["link_key"] == lk and s["status"] == "readable"),
                      key=lambda s: s["captured_at"])
        excerpt = snap[-1]["text"][:4000] if snap else "(no snapshot)"
        try:
            ex = ctx.ai.run("funnel_explain", excerpt, header=f"Pattern: {pattern}; rates: {rates}", campaign_id=campaign_id, phase="P3").output.model_dump()
        except AppError:
            ex = {"explanation": pattern, "focus": "Review"}
        rec = table.insert({"diag_id": new_id(ctx, "FUN"), "campaign_id": campaign_id, "link_key": link_key, "pattern": pattern, "rates": rates,
                            "explanation": ex["explanation"], "focus": ex["focus"], "created_at": now_iso()})
        out.append(rec)
    for k, f in current.items():
        if k not in keep:
            table.archive(f["diag_id"])
    return out
