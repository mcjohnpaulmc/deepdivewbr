"""Data sheets: provisioning, the Campaigns tab, sync with validation and write-back (spec §4.4).

One Google Sheet per user per practice (Sales: exactly one). The app reads each
tab in one batched call, validates every row, stores it, and writes the result
back into the sheet's Row ID / Sync Status / Sync Message columns so the
salesperson can fix problems where they work.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode
from app.core.fiscal import fy_label, fy_week, fy_week_label, parse_date
from app.services.campaigns import intake_state
from app.services.common import SYSTEM, Ctx, audit, new_id
from app.services.users import _user_to_current, active_practice_codes
from app.store.schema import PHASE_TABLE_BY_TAB
from app.store.tables import now_iso

TEMPLATE_VERSION = "1.6.1"
SAMPLE_MARK = "SAMPLE ROW"

# header → requirement (R required, C recommended, O optional, A auto/formula, S system)
TAB_SPECS: dict[str, list[tuple[str, str]]] = {
    "P1_Audience": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Date Added", "R"), ("FY Week", "A"), ("Company Name", "R"),
                    ("Company Website", "R"), ("Contact Name", "R"), ("Job Title", "R"), ("Department", "C"), ("Seniority", "C"), ("Industry", "R"),
                    ("Sub-industry", "C"), ("Geography", "R"), ("Company Size", "C"), ("Contact Email", "R"), ("LinkedIn Profile", "C"),
                    ("Target Persona", "C"), ("Source", "C"), ("Notes", "O")],
    "P2_Email_Activity": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Send Date", "R"), ("FY Week", "A"), ("Day", "A"),
                          ("Send Time (IST)", "C"), ("Sender Account", "C"), ("Geo", "R"), ("Batch", "R"), ("Batch / List Name", "C"), ("Tier", "O"),
                          ("A/B Variant", "R"), ("Email Stage", "R"), ("Subject Line", "R"), ("Total Sent", "R"), ("Delivery Failed", "C"),
                          ("Delivered", "R"), ("Unique Opens", "C"), ("Overall Clicks", "C"), ("Bot Clicks", "C"), ("Unique User Clicks", "R"),
                          ("Landing Page Visits", "C"), ("Landing Page Conversions", "C"), ("Replies", "C"), ("Positive Replies", "R"),
                          ("Unsubscribes", "C"), ("Email Tool Report Link", "O"), ("Notes", "O")],
    "P2_LinkedIn_Activity": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Week Start (Monday)", "R"), ("FY Week", "A"),
                             ("LinkedIn Account", "R"), ("Geo", "C"), ("Connection Requests Sent", "R"), ("Accepted", "R"), ("Pending", "C"),
                             ("Declined / Withdrawn", "O"), ("Messages Sent", "R"), ("Replies", "R"), ("Positive Replies", "R"),
                             ("Meeting Interest", "C"), ("Notes", "O")],
    "P2_Smartlink_Activity": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Week Start (Monday)", "R"), ("FY Week", "A"),
                              ("Smart Link Name", "R"), ("Smart Link URL", "C"), ("Views", "R"), ("Unique Viewers", "R"), ("Viewers Identified", "C"),
                              ("Total View Time (min)", "C"), ("Avg View Time (sec)", "C"), ("Most-Viewed Item", "O"), ("Items Viewed / Total", "O"),
                              ("Notes", "O")],
    "P2_Responses": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Received Date", "R"), ("FY Week", "A"), ("Channel", "R"),
                     ("Stage Replied To", "C"), ("Subject / Message Replied To", "C"), ("Company Name", "R"), ("Contact Name", "C"), ("Job Title", "C"),
                     ("Email / LinkedIn URL", "C"), ("Geo", "O"), ("Reply Text", "R"), ("Response Type", "R"), ("Meeting Requested", "C"),
                     ("CRM Lead Status", "O"), ("Deal Amount (USD)", "O"), ("Deal Stage", "O"), ("CRM Link", "O")],
    "P3_Content": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("First Sent Date", "R"), ("FY Week", "A"), ("Channel", "R"),
                   ("Message Stage", "R"), ("Variant", "C"), ("Subject Line", "C"), ("Message Body", "R"), ("CTA", "R"), ("Links in Message", "C"),
                   ("Personalisation Used", "C"), ("Times Sent (approx.)", "O"), ("Draft Doc Link", "O")],
    "P3_Linked_Content": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("First Used Date", "R"), ("FY Week", "A"), ("Channel", "R"),
                          ("Link Type", "R"), ("Link Name", "R"), ("URL", "R"), ("Google Drive Copy", "C"), ("Used In (stage / variant)", "C"),
                          ("Offer / CTA on the Page", "O"), ("Notes", "O")],
    "P4_Meetings": [("Campaign Name", "R"), ("Campaign ID", "A"), ("Practice", "A"), ("Meeting Date", "R"), ("FY Week", "A"), ("Company Name", "R"),
                    ("Meeting Type", "C"), ("Meeting Status", "R"), ("Client Attendees (name – title)", "C"), ("Mobius Attendees", "C"),
                    ("Notes / Transcript (Google Doc link)", "C"), ("Recording (Google Drive video link)", "O"), ("Recording Consent Obtained", "C"),
                    ("Next Step", "C"), ("Next Step Date", "O"), ("POC Interest", "C"), ("CRM Opportunity Link", "O")],
}
SYSTEM_COLS = ["Row ID", "Sync Status", "Sync Message"]
DATE_COL = {"P1_Audience": "Date Added", "P2_Email_Activity": "Send Date", "P2_LinkedIn_Activity": "Week Start (Monday)",
            "P2_Smartlink_Activity": "Week Start (Monday)", "P2_Responses": "Received Date", "P3_Content": "First Sent Date",
            "P3_Linked_Content": "First Used Date", "P4_Meetings": "Meeting Date"}
INT_COLS = {"Total Sent", "Delivery Failed", "Delivered", "Unique Opens", "Overall Clicks", "Bot Clicks", "Unique User Clicks", "Landing Page Visits",
            "Landing Page Conversions", "Replies", "Positive Replies", "Unsubscribes", "Connection Requests Sent", "Accepted", "Pending",
            "Declined / Withdrawn", "Messages Sent", "Meeting Interest", "Views", "Unique Viewers", "Viewers Identified", "Total View Time (min)",
            "Avg View Time (sec)", "Times Sent (approx.)", "Deal Amount (USD)"}
CHOICES = {
    "Channel": {"Email", "LinkedIn"},
    "A/B Variant": {"None", "Variant A", "Variant B", "Variant C", "Overall"},
    "Link Type": {"Landing page", "Google Drive deck", "Google Drive flyer", "Sales Navigator Smart Link", "Video", "Other"},
    "Response Type": {"Positive", "Meeting interest", "Referral", "Neutral", "Deferral", "Objection", "Negative", "Out of office", "Unsubscribe"},
    "Meeting Status": {"Held", "Cancelled", "No-show", "Rescheduled"},
}
URL_COLS = {"Company Website", "LinkedIn Profile", "URL", "Google Drive Copy", "Smart Link URL", "Notes / Transcript (Google Doc link)",
            "Recording (Google Drive video link)", "Email Tool Report Link", "CRM Link", "CRM Opportunity Link", "Draft Doc Link"}
HYP_COLS = ("Campaign Name", "Hypothesis", "Hypothesis ID", "Result (from the app)")  # Campaigns tab J:M


def _col(n: int) -> str:
    s, n = "", n + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _blank(v: Any) -> bool:
    return v is None or str(v).strip() == ""


def _url_ok(v: str) -> bool:
    return bool(re.match(r"^https?://[^\s/$.?#].[^\s]*$", v.strip())) or bool(re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(/\S*)?$", v.strip().lower()))


# =============================================================================== provisioning
def provision_for_user(ctx: Ctx, user_id: str) -> list[str]:
    """Create missing sheets for the user's practices; set removed ones (or all, if deactivated) to read-only."""
    u = ctx.t("Users").get(user_id)
    if u is None:
        return []
    codes = active_practice_codes(ctx)
    current = _user_to_current(u)
    wanted = set(current.sheet_practices(codes)) if u["status"] != "Deactivated" else set()
    sources = ctx.t("Data_Sources").find(lambda s: s["user_id"] == user_id)
    done = []
    for s in sources:
        if u["status"] == "Deactivated" and s["status"] != "Revoked":
            ctx.ws.unshare(s["sheet_id"], u["email"])  # leavers lose all access to their sheets
            ctx.t("Data_Sources").update(s["source_id"], {"status": "Revoked"})
            done.append(f"revoked {s['practice']}")
        elif s["practice"] not in wanted and s["status"] == "Active":
            ctx.ws.share(s["sheet_id"], u["email"], "reader")
            ctx.t("Data_Sources").update(s["source_id"], {"status": "Read-only"})
            done.append(f"read-only {s['practice']}")
        elif s["practice"] in wanted and s["status"] in ("Read-only", "Revoked"):
            ctx.ws.share(s["sheet_id"], u["email"], "writer")
            ctx.t("Data_Sources").update(s["source_id"], {"status": "Active"})
    have = {s["practice"] for s in ctx.t("Data_Sources").find(lambda s: s["user_id"] == user_id)}
    for code in sorted(wanted - have):
        done.append(create_sheet(ctx, u, code)["source_id"])
    return done


def reconcile_lead_access(ctx: Ctx, practice: str, old_leads: list[str], new_leads: list[str]) -> int:
    """Practice leads get read access to every member's sheet in that practice; removed leads lose it."""
    users = {u["user_id"]: u for u in ctx.t("Users").find()}
    added = [users[i]["email"] for i in new_leads if i in users and users[i]["status"] == "Active"]
    removed = [users[i]["email"] for i in old_leads if i in users and i not in new_leads]
    n = 0
    for s in ctx.t("Data_Sources").find(lambda s: s["practice"] == practice and s["status"] != "Revoked"):
        owner = users.get(s["user_id"], {}).get("email", "")
        for email in removed:
            if email != owner:
                ctx.ws.unshare(s["sheet_id"], email)
                n += 1
        for email in added:
            if email != owner:
                ctx.ws.share(s["sheet_id"], email, "reader")
                n += 1
    return n


def create_sheet(ctx: Ctx, u: dict[str, Any], practice: str) -> dict[str, Any]:
    if not ctx.settings.sheet_template_id or not ctx.settings.data_sheets_folder_id:
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Sheet template or Drive folder is not configured")
    p = ctx.t("Practices").get(practice)
    pname = p["name"] if p else practice
    folder = ctx.ws.ensure_folder(pname, ctx.settings.data_sheets_folder_id)
    sheet_id = ctx.ws.copy_file(ctx.settings.sheet_template_id, f"{pname} – Campaign Data – {u['name']}", folder)
    ctx.ws.share(sheet_id, u["email"], "writer")
    for lead_id in (p or {}).get("lead_user_ids") or []:
        lead = ctx.t("Users").get(lead_id)
        if lead and lead["status"] == "Active" and lead["email"] != u["email"]:
            ctx.ws.share(sheet_id, lead["email"], "reader")
    ctx.ws.update_values(sheet_id, [("'README'!C2:C4", [[pname], [u["name"]], [f"{TEMPLATE_VERSION} · created {ctx.today().isoformat()}"]])])
    _protect(ctx, sheet_id)
    src = ctx.t("Data_Sources").insert({
        "source_id": new_id(ctx, "SRC"), "user_id": u["user_id"], "practice": practice, "sheet_id": sheet_id,
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit", "template_version": TEMPLATE_VERSION, "status": "Active",
        "last_sync_run_id": "", "last_synced_at": "", "last_modified": "", "created_at": now_iso(),
    })
    refresh_campaigns_tab(ctx, src)
    audit(ctx, SYSTEM, f"Data sheet created for {u['email']} ({practice})", "Data_Sources", src["source_id"])
    return src


def _protect(ctx: Ctx, sheet_id: str) -> None:
    """Only the service account may edit headers, system tabs, auto (formula) columns and write-back columns."""
    tabs = ctx.ws.sheet_tabs(sheet_id)
    editors = {"users": [ctx.ws.service_account_email]}
    reqs: list[dict[str, Any]] = []

    def prot(sid: int, r0: int | None, r1: int | None, c0: int | None, c1: int | None, desc: str) -> None:
        rng: dict[str, Any] = {"sheetId": sid}
        for k, v in (("startRowIndex", r0), ("endRowIndex", r1), ("startColumnIndex", c0), ("endColumnIndex", c1)):
            if v is not None:
                rng[k] = v
        reqs.append({"addProtectedRange": {"protectedRange": {"range": rng, "description": desc, "editors": editors}}})

    for name in ("README", "Lists", "FY_Week_Calendar"):
        if name in tabs:
            prot(tabs[name], None, None, None, None, "Maintained by Campaign Intelligence")
    if "Campaigns" in tabs:
        prot(tabs["Campaigns"], None, None, 0, 8, "Campaign list (maintained by the app)")
        prot(tabs["Campaigns"], 0, 1, None, None, "Headers")
        prot(tabs["Campaigns"], 1, None, 11, 13, "Written back by the app")
    for tab, spec in TAB_SPECS.items():
        if tab not in tabs:
            continue
        prot(tabs[tab], 0, 1, None, None, "Headers")
        cols = [h for h, _ in spec] + SYSTEM_COLS
        for i, (h, kind) in enumerate([(h, k) for h, k in spec] + [(c, "S") for c in SYSTEM_COLS]):
            if kind in ("A", "S"):
                prot(tabs[tab], 1, None, i, i + 1, f"{h} (automatic)")
        del cols
    ctx.ws.sheets_batch_update(sheet_id, reqs)


def refresh_campaigns_tab(ctx: Ctx, src: dict[str, Any]) -> None:
    """Write the practice's campaigns into columns A–H of the Campaigns tab (the drop-down source)."""
    p = ctx.t("Practices").get(src["practice"])
    pname = p["name"] if p else src["practice"]
    rows = [[c["campaign_id"], c["name"], pname, c.get("solution", ""), c.get("channels", ""), c["status"], c.get("owner_name", ""),
             f"https://docs.google.com/document/d/{c['brief_doc_id']}" if c.get("brief_doc_id") else ""]
            for c in sorted(ctx.t("Campaigns").find(lambda c: c["practice"] == src["practice"] and c["status"] != "Cancelled"),
                            key=lambda c: c["campaign_id"])]
    existing = ctx.ws.get_values(src["sheet_id"], "'Campaigns'!A2:H")
    pad = max(0, len(existing) - len(rows))
    ctx.ws.update_values(src["sheet_id"], [("'Campaigns'!A2:H", rows + [[""] * 8 for _ in range(pad)])])


def refresh_practice_tabs(ctx: Ctx, practice: str) -> None:
    for s in ctx.t("Data_Sources").find(lambda s: s["practice"] == practice and s["status"] == "Active"):
        refresh_campaigns_tab(ctx, s)


# =============================================================================== sync
@dataclass
class RowResult:
    key: str
    sheet_row: int
    status: str  # OK | Warning | Rejected | Awaiting approval
    message: str
    row_id: str


@dataclass
class SyncReport:
    run_id: str
    source_id: str
    counts: dict[str, int] = field(default_factory=lambda: {"read": 0, "stored": 0, "warnings": 0, "rejected": 0, "archived": 0,
                                                             "hypotheses_new": 0, "pending_approval": 0})
    errors: list[dict[str, Any]] = field(default_factory=list)
    status: str = "Completed"


def request_sync(ctx: Ctx, user: CurrentUser, source_id: str) -> dict[str, Any]:
    src = ctx.t("Data_Sources").get(source_id)
    if src is None or (src["user_id"] != user.user_id and not user.can(Perm.PLATFORM_ADMIN)):
        raise AppError(ErrorCode.NOT_FOUND, "Data sheet not found")
    if not ctx.kv.set_if_absent(f"sync-now:{source_id}", "1", 600) and not user.can(Perm.PLATFORM_ADMIN):
        raise AppError(ErrorCode.RATE_LIMITED, "This sheet was synced in the last 10 minutes; please wait", {"retry_after_s": 600})
    if ctx.enqueue:
        ctx.enqueue("sync_source", {"source_id": source_id, "force": True, "by": user.user_id})
    audit(ctx, user, f"Sync requested for {source_id}", "Data_Sources", source_id)
    return {"queued": True}


def sync_source(ctx: Ctx, source_id: str, force: bool = False) -> SyncReport | None:
    src = ctx.t("Data_Sources").get(source_id)
    if src is None or src["status"] != "Active":
        return None
    with ctx.kv.lock(f"sync:{source_id}", ttl_s=900, wait_s=1):
        meta = ctx.ws.file_meta(src["sheet_id"])
        modified = str(meta.get("modifiedTime", ""))
        if not force and modified and modified == src.get("last_modified"):
            return None
        report = SyncReport(new_id(ctx, "SYN"), source_id)
        started = now_iso()
        try:
            _sync(ctx, src, report)
        except AppError as exc:
            report.status = "Failed"
            report.errors.append({"tab": "*", "row": 0, "message": exc.message})
            if ctx.enqueue:
                ctx.enqueue("sync_failure_alert", {"source_id": source_id, "message": exc.message})
        ctx.t("Sync_Runs").insert({"run_id": report.run_id, "source_id": source_id, "kind": "force" if force else "scheduled",
                                   "started_at": started, "finished_at": now_iso(), "status": report.status, "counts": report.counts,
                                   "errors": report.errors[:200]})
        ctx.t("Data_Sources").update(source_id, {"last_sync_run_id": report.run_id, "last_synced_at": now_iso(),
                                                 "last_modified": str(ctx.ws.file_meta(src["sheet_id"]).get("modifiedTime", modified))})
        return report


def _sync(ctx: Ctx, src: dict[str, Any], report: SyncReport) -> None:
    ranges = [f"'{t}'!A1:AZ" for t in TAB_SPECS] + ["'Campaigns'!A1:M"]
    data = ctx.ws.batch_get(src["sheet_id"], ranges)
    campaigns = {c["campaign_id"]: c for c in ctx.t("Campaigns").find(lambda c: c["practice"] == src["practice"])}
    by_name = {c["name"].strip().lower(): c for c in campaigns.values()}
    updates: list[tuple[str, list[list[Any]]]] = []
    pending: dict[str, int] = {}
    for tab, spec in TAB_SPECS.items():
        values = data.get(f"'{tab}'!A1:AZ") or []
        if not values:
            report.errors.append({"tab": tab, "row": 1, "message": "Tab missing or empty"})
            continue
        header = [str(h).strip() for h in values[0]]
        need = [h for h, k in spec if k == "R"] + SYSTEM_COLS
        missing = [h for h in need if h not in header]
        if missing:
            report.status = "Completed with warnings"
            report.errors.append({"tab": tab, "row": 1, "message": f"Required columns missing: {', '.join(missing)} – tab skipped"})
            continue
        pos = {h: header.index(h) for h in header if h}
        user_cols = [h for h, k in spec if k in ("R", "C", "O") and h in pos]
        results, records, seen_ids = [], [], set()
        table = ctx.t(PHASE_TABLE_BY_TAB[tab])
        for i, raw in enumerate(values[1:], start=2):
            cell = {h: (raw[p] if p < len(raw) else "") for h, p in pos.items()}
            if all(_blank(cell.get(h)) for h in user_cols):
                continue
            report.counts["read"] += 1
            row_id = str(cell.get("Row ID") or "").strip()
            if not re.fullmatch(r"R[0-9a-f]{10}", row_id) or row_id in seen_ids:
                row_id = "R" + secrets.token_hex(5)
            seen_ids.add(row_id)
            key = f"{src['source_id']}:{tab}:{row_id}"
            status, msg, rec = _validate_row(ctx, tab, spec, cell, campaigns, by_name)
            if rec is not None:
                state = intake_state(ctx, rec["_campaign"], tab)
                if state == "blocked":
                    status, msg, rec = "Rejected", f"Campaign status ({rec['_campaign']['status']}) blocks this data", None
                elif state == "locked":
                    status, msg, rec = "Rejected", "Campaign is completed and locked; ask the Administrator to unlock it", None
                elif state == "correction":
                    status = "Awaiting approval"
                    msg = (msg + " · " if msg else "") + "Correction after completion – needs P2M approval"
            if rec is not None:
                cmp = rec.pop("_campaign")
                records.append({"row_key": key, "campaign_id": cmp["campaign_id"], "source_id": src["source_id"], "tab": tab, "sheet_row": i,
                                "fy": rec["fy"], "fy_week": rec["fy_week"], "row_date": rec["row_date"], "data": rec["data"],
                                "status": "pending_approval" if status == "Awaiting approval" else ("warning" if status == "Warning" else "ok"),
                                "message": msg[:500], "synced_at": now_iso(), "sync_run_id": report.run_id, "archived": False})
                if status == "Awaiting approval":
                    pending[cmp["campaign_id"]] = pending.get(cmp["campaign_id"], 0) + 1
            report.counts["rejected" if status == "Rejected" else "warnings" if status == "Warning" else "stored"] += 1
            if status == "Rejected":
                report.errors.append({"tab": tab, "row": i, "message": msg[:300]})
            results.append(RowResult(key, i, status, msg, row_id))
        if records:
            table.upsert_many(records)
        report.counts["stored"] += 0
        live = {r.key for r in results}
        stale = [r for r in table.find(lambda r, sid=src["source_id"], t=tab: r["source_id"] == sid and r["tab"] == t) if r["row_key"] not in live]
        for r in stale:
            table.archive(r["row_key"])
        report.counts["archived"] += len(stale)
        c_id, c_st, c_msg = _col(pos["Row ID"]), _col(pos["Sync Status"]), _col(pos["Sync Message"])
        for r in results:
            if c_st == _col(pos["Row ID"] + 1) and c_msg == _col(pos["Row ID"] + 2):
                updates.append((f"'{tab}'!{c_id}{r.sheet_row}:{c_msg}{r.sheet_row}", [[r.row_id, r.status, r.message[:300]]]))
            else:
                updates += [(f"'{tab}'!{c_id}{r.sheet_row}", [[r.row_id]]), (f"'{tab}'!{c_st}{r.sheet_row}", [[r.status]]),
                            (f"'{tab}'!{c_msg}{r.sheet_row}", [[r.message[:300]]])]
    updates += _sync_hypotheses(ctx, src, data.get("'Campaigns'!A1:M") or [], campaigns, by_name, report)
    for i in range(0, len(updates), 400):
        ctx.ws.update_values(src["sheet_id"], updates[i : i + 400])
    for cid, n in pending.items():
        _open_correction(ctx, cid, report.run_id, n, src["user_id"])
    report.counts["pending_approval"] = sum(pending.values())
    if report.counts["rejected"] and report.status == "Completed":
        report.status = "Completed with warnings"
    if ctx.enqueue:
        for cid in {r["campaign_id"] for r in ctx.t("Campaigns").find(lambda c: c["practice"] == src["practice"])}:
            ctx.enqueue("recompute_campaign", {"campaign_id": cid})


def _validate_row(ctx: Ctx, tab: str, spec: list[tuple[str, str]], cell: dict[str, Any], campaigns: dict[str, dict[str, Any]],
                  by_name: dict[str, dict[str, Any]]) -> tuple[str, str, dict[str, Any] | None]:
    if str(cell.get("Sync Message", "")).startswith(SAMPLE_MARK):
        return "Rejected", "Sample row – delete it before entering data", None
    cid = str(cell.get("Campaign ID") or "").strip()
    campaign = campaigns.get(cid) or by_name.get(str(cell.get("Campaign Name") or "").strip().lower())
    if campaign is None:
        return "Rejected", "Campaign Name is not a campaign of this practice – pick it from the drop-down", None
    missing = [h for h, k in spec if k == "R" and h not in ("Campaign Name",) and _blank(cell.get(h))]
    if missing:
        return "Rejected", f"Required value missing: {', '.join(missing)}", None
    warnings: list[str] = []
    d = parse_date(cell.get(DATE_COL[tab]))
    if d is None:
        return "Rejected", f"{DATE_COL[tab]} is not a valid date", None
    if d > ctx.today():
        return "Rejected", f"{DATE_COL[tab]} is in the future", None
    label = fy_week_label(d)
    if not _blank(cell.get("FY Week")) and str(cell.get("FY Week")).strip() != label:
        warnings.append(f"FY Week corrected to {label}")
    data: dict[str, Any] = {}
    for h, kind in spec:
        if kind not in ("R", "C", "O"):
            continue
        v = cell.get(h, "")
        if h in INT_COLS and not _blank(v):
            try:
                n = float(str(v).replace(",", ""))
                if n < 0 or n != int(n):
                    raise ValueError
                v = int(n)
            except ValueError:
                if kind == "R":
                    return "Rejected", f"{h} must be a whole number ≥ 0", None
                warnings.append(f"{h} ignored (not a whole number)")
                v = None
        elif h in CHOICES and not _blank(v) and str(v).strip() not in CHOICES[h]:
            if kind == "R":
                return "Rejected", f"{h} must be one of: {', '.join(sorted(CHOICES[h]))}", None
            warnings.append(f"{h} value not recognised")
        elif h in URL_COLS and not _blank(v) and not _url_ok(str(v)):
            if h in ("URL",):
                return "Rejected", f"{h} is not a valid link", None
            warnings.append(f"{h} is not a valid link")
            v = ""
        if isinstance(v, str):
            v = v.strip()[:20000]
        data[h] = v
    # tab-specific consistency checks
    if tab == "P2_Email_Activity":
        sent, deliv, clicks = data.get("Total Sent") or 0, data.get("Delivered") or 0, data.get("Unique User Clicks") or 0
        if deliv > sent:
            return "Rejected", "Delivered can't exceed Total Sent", None
        if clicks > deliv or (data.get("Positive Replies") or 0) > deliv:
            return "Rejected", "Clicks and positive replies can't exceed Delivered", None
        if (data.get("Landing Page Conversions") or 0) > (data.get("Landing Page Visits") or 0) > 0:
            warnings.append("Conversions exceed landing-page visits")
        if (data.get("Landing Page Visits") or 0) > clicks > 0:
            warnings.append("Landing-page visits exceed human clicks (tracking issue)")
    if tab == "P2_LinkedIn_Activity" and (data.get("Accepted") or 0) > (data.get("Connection Requests Sent") or 0):
        return "Rejected", "Accepted can't exceed Connection Requests Sent", None
    if tab == "P3_Linked_Content" and data.get("Link Type") == "Sales Navigator Smart Link" and _blank(data.get("Google Drive Copy")):
        warnings.append("Add the Google Drive copy of this Smart Link's deck so the app can read it")
    if tab == "P4_Meetings" and not _blank(data.get("Recording (Google Drive video link)")) and str(data.get("Recording Consent Obtained", "")).strip() != "Yes":
        warnings.append("Recording ignored: consent not confirmed (set Recording Consent Obtained = Yes)")
        data["Recording (Google Drive video link)"] = ""
    rec = {"_campaign": campaign, "fy": fy_label(d), "fy_week": fy_week(d), "row_date": d.isoformat(), "data": data}
    return ("Warning" if warnings else "OK"), "; ".join(warnings), rec


def _open_correction(ctx: Ctx, campaign_id: str, run_id: str, rows: int, user_id: str) -> None:
    ctx.t("Correction_Requests").insert({"request_id": new_id(ctx, "COR"), "campaign_id": campaign_id, "sync_run_id": run_id, "rows": rows,
                                         "status": "Pending", "requested_by": user_id, "decided_by": "", "created_at": now_iso(), "decided_at": ""})


def decide_correction(ctx: Ctx, user: CurrentUser, request_id: str, approve: bool) -> dict[str, Any]:
    user.require(Perm.APPROVE_CORRECTIONS)
    req = ctx.t("Correction_Requests").get(request_id)
    if req is None or req["status"] != "Pending":
        raise AppError(ErrorCode.NOT_FOUND, "Correction request not found")
    for name in PHASE_TABLE_BY_TAB.values():
        t = ctx.t(name)
        for r in t.find(lambda r: r["campaign_id"] == req["campaign_id"] and r["sync_run_id"] == req["sync_run_id"]
                        and r["status"] == "pending_approval"):
            if approve:
                t.update(r["row_key"], {"status": "ok", "message": "Correction approved"})
            else:
                t.archive(r["row_key"])
    rec = ctx.t("Correction_Requests").update(request_id, {"status": "Approved" if approve else "Rejected", "decided_by": user.user_id,
                                                           "decided_at": now_iso()})
    audit(ctx, user, f"Correction {request_id} {'approved' if approve else 'rejected'}", "Correction_Requests", request_id)
    if approve and ctx.enqueue:
        ctx.enqueue("recompute_campaign", {"campaign_id": req["campaign_id"], "revised": True})
    return rec


def _sync_hypotheses(ctx: Ctx, src: dict[str, Any], values: list[list[Any]], campaigns: dict[str, dict[str, Any]],
                     by_name: dict[str, dict[str, Any]], report: SyncReport) -> list[tuple[str, list[list[Any]]]]:
    """Campaigns tab, columns J–M: Campaign Name, Hypothesis (user) → Hypothesis ID, Result (written back)."""
    from app.services.insights import create_hypothesis, hypothesis_result_text

    updates: list[tuple[str, list[list[Any]]]] = []
    hyps = ctx.t("Hypotheses")
    owner = ctx.t("Users").get(src["user_id"])
    if owner is None:
        return updates
    author = _user_to_current(owner)
    seen_refs, created = set(), []
    for i, raw in enumerate(values[1:], start=2):
        cells = [(raw[j] if j < len(raw) else "") for j in range(9, 13)]
        name, stmt, hid = str(cells[0]).strip(), str(cells[1]).strip(), str(cells[2]).strip()
        if not name and not stmt:
            continue
        if stmt.startswith(("Offering on-model", "A 6-slide eyewear")) and hid in ("H-14", "H-15") and not hyps.get(hid):
            updates.append((f"'Campaigns'!L{i}:M{i}", [[hid, "Sample row – delete it"]]))
            continue
        campaign = by_name.get(name.lower())
        if campaign is None:
            updates.append((f"'Campaigns'!L{i}:M{i}", [["", "Rejected: pick a campaign of this practice"]]))
            continue
        if len(stmt) < 10:
            updates.append((f"'Campaigns'!L{i}:M{i}", [["", "Rejected: write the hypothesis as one sentence"]]))
            continue
        existing = hyps.get(hid) if hid else None
        if existing and existing.get("source_ref", "").startswith(src["source_id"] + ":"):
            seen_refs.add(existing["source_ref"])
            if existing["statement"] != stmt[:500]:
                hyps.update(hid, {"statement": stmt[:500], "updated_at": now_iso()})
            updates.append((f"'Campaigns'!L{i}:M{i}", [[hid, hypothesis_result_text(existing)]]))
            continue
        ref = f"{src['source_id']}:{hashlib.sha256((campaign['campaign_id'] + stmt.lower()).encode()).hexdigest()[:16]}"
        try:
            h = create_hypothesis(ctx, author, campaign["campaign_id"], stmt, source="Sheet", source_ref=ref, alert=False)
        except AppError as exc:
            dup = hyps.find(lambda x, ref=ref: x.get("source_ref") == ref)
            if dup:
                seen_refs.add(ref)
                updates.append((f"'Campaigns'!L{i}:M{i}", [[dup[0]["hypothesis_id"], hypothesis_result_text(dup[0])]]))
            else:
                updates.append((f"'Campaigns'!L{i}:M{i}", [["", f"Rejected: {exc.message}"]]))
            continue
        seen_refs.add(ref)
        created.append(h["hypothesis_id"])
        report.counts["hypotheses_new"] += 1
        updates.append((f"'Campaigns'!L{i}:M{i}", [[h["hypothesis_id"], "Testing · collecting data"]]))
    for h in hyps.find(lambda x: str(x.get("source_ref") or "").startswith(src["source_id"] + ":") and x.get("source") == "Sheet"):
        if h["source_ref"] not in seen_refs and h.get("status_note") != "Removed from sheet":
            hyps.update(h["hypothesis_id"], {"status_note": "Removed from sheet"})
    if created and ctx.enqueue:
        ctx.enqueue("hypothesis_alert", {"hypothesis_ids": created})
    return updates


def scheduled_sync_all(ctx: Ctx, force: bool = False) -> int:
    n = 0
    for s in ctx.t("Data_Sources").find(lambda s: s["status"] == "Active"):
        if ctx.enqueue:
            ctx.enqueue("sync_source", {"source_id": s["source_id"], "force": force})
            n += 1
    return n


def sheet_status_for_user(ctx: Ctx, user: CurrentUser) -> list[dict[str, Any]]:
    """My Data Sheets: per sheet, per campaign, whether rows exist for this FY week in P1/P2/P3, and rows to fix."""
    from app.store.schema import PHASE_TABLE_BY_TAB as P

    week = fy_week(ctx.today())
    fy = fy_label(ctx.today())
    out = []
    for s in ctx.t("Data_Sources").find(lambda s: s["user_id"] == user.user_id):
        camps = ctx.t("Campaigns").find(lambda c, pr=s["practice"]: c["practice"] == pr and c["status"] in ("Planned", "Active", "Paused"))
        rows = []
        for c in camps:
            st = {}
            for ph, tabs in (("p1", ["P1_Audience"]), ("p2", ["P2_Email_Activity", "P2_LinkedIn_Activity", "P2_Responses"]),
                             ("p3", ["P3_Content", "P3_Linked_Content"])):
                st[ph] = any(ctx.t(P[t]).find(lambda r, cid=c["campaign_id"], sid=s["source_id"]: r["campaign_id"] == cid and r["source_id"] == sid
                                              and r["fy"] == fy and r["fy_week"] == week) for t in tabs)
            rows.append({"campaign_id": c["campaign_id"], "name": c["name"], "status": c["status"], **st})
        run = ctx.t("Sync_Runs").get(s["last_sync_run_id"]) if s.get("last_sync_run_id") else None
        out.append({**s, "campaigns": rows, "last_run": run, "fy_week": fy_week_label(ctx.today())})
    return out
