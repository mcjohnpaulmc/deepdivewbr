"""Local development seed (CI_DEV_MODE=true, CI_ENVIRONMENT=dev only).

Builds an in-memory Google Workspace with the data-sheet template, users for
every role, campaigns in several practices, and filled-in data sheets, then
runs the real sync and analysis pipeline so every screen has data.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.auth.access import ALL
from app.services.common import Ctx
from app.services.sheets import SYSTEM_COLS, TAB_SPECS, sync_source
from app.store.google import MIME_DOC, FakeWorkspace
from app.store.tables import now_iso

USERS = [
    ("USR-000001", "admin@mobius.example", "Platform Admin", "Administrator", ALL, "Platform"),
    ("USR-000002", "anika.kumar@mobius.example", "Anika Kumar", "P2M", ALL, "P2M"),
    ("USR-000003", "priya.raman@mobius.example", "Priya Raman", "Sales", ["DSV"], "NA Sales"),
    ("USR-000004", "sarah.williams@mobius.example", "Sarah Williams", "Sales", ["RET"], "NA Sales"),
    ("USR-000005", "meera.shah@mobius.example", "Meera Shah", "Marketing", ["RET", "DIG", "TMB"], "Marketing"),
    ("USR-000006", "sanjay.menon@mobius.example", "Sanjay Menon", "Sales / Business Head", ALL, "Leadership"),
    ("USR-000007", "arjun.mehta@mobius.example", "Arjun Mehta", "Sales", ["REA"], "EMEA Sales"),
]
CAMPAIGNS = [
    ("CMP-RET-2026-0001", "RET", "NeoModel – Fashion & Apparel (USA/EU)", "NeoModel (on-model imagery)", "Fashion & Apparel", "USA, EU", "USR-000004", "Active"),
    ("CMP-RET-2026-0002", "RET", "NeoModel – Eyewear & Accessories (EU)", "NeoModel (on-model imagery)", "Fashion & Apparel, Eyewear", "EU", "USR-000004", "Planned"),
    ("CMP-DSV-2026-0001", "DSV", "Aftermarket Parts Data – NA Distributors", "XDAS Automotive", "Automotive aftermarket", "North America", "USR-000003", "Active"),
    ("CMP-REA-2026-0001", "REA", "Lease Abstraction – US CRE Finance Teams", "Lease Catalyst", "Real Estate", "USA", "USR-000007", "Active"),
    ("CMP-DIG-2026-0001", "DIG", "Document Intelligence – EU Manufacturing Ops", "Intellecta DMS", "Manufacturing", "EU", "USR-000005", "Active"),
    ("CMP-P2M-2026-0001", "P2M", "AI Data Ops Webinar – Global Operations Leaders", "Mobius Platform", "Cross-industry", "Global", "USR-000002", "Planned"),
]


def _template(ws: FakeWorkspace) -> str:
    tabs: dict[str, list[list[Any]]] = {
        "README": [["", "Campaign Intelligence – Sales Data Sheet"], ["", "Practice", ""], ["", "Salesperson", ""], ["", "Template version", ""]],
        "Campaigns": [["Campaign ID", "Campaign Name", "Practice", "Solution", "Channel", "Status", "Owner", "Brief (Google Doc)", "", "Campaign Name",
                       "Hypothesis", "Hypothesis ID", "Result (from the app)"]],
        "Lists": [["Channel"], ["Email"], ["LinkedIn"]],
        "FY_Week_Calendar": [["FY", "FY Week"]],
    }
    for tab, spec in TAB_SPECS.items():
        tabs[tab] = [[h for h, _ in spec] + SYSTEM_COLS]
    return ws.new_book(tabs, "Campaign_Data_Sheet_Template_v1.6.1")


def _row(tab: str, values: dict[str, Any]) -> list[Any]:
    return [values.get(h, "") for h, _ in TAB_SPECS[tab]] + ["", "", ""]


def seed(ctx: Ctx) -> None:
    if ctx.t("Users").get("USR-000001"):
        return
    ws: FakeWorkspace = ctx.ws  # type: ignore[assignment]
    ctx.settings.sheet_template_id = _template(ws)
    ctx.settings.data_sheets_folder_id = ws.ensure_folder("CI Data Sheets", "root")
    for uid, email, name, role, pr, team in USERS:
        ctx.t("Users").insert({"user_id": uid, "email": email, "name": name, "role": role, "practices": pr, "team": team, "team_lead": False,
                               "sensitive": role in ("P2M", "Administrator"), "status": "Active", "google_sub": "", "session_version": 1,
                               "created_at": now_iso(), "created_by": "seed", "last_login_at": ""})
    ctx.t("ID_Sequence").insert({"seq_key": "USR", "value": len(USERS)})
    today = ctx.today()
    for cid, pr, name, sol, ind, geo, owner, status in CAMPAIGNS:
        ctx.t("Campaigns").insert({"campaign_id": cid, "practice": pr, "name": name, "solution": sol, "solution_pitch": "", "objective": "",
                                   "industries": ind, "geography": geo, "company_size": "", "revenue_band": "", "target_titles": "VP, Director, Head",
                                   "seniority": "Director and above", "channels": "Email + LinkedIn", "start_date": (today - timedelta(days=60)).isoformat(),
                                   "owner_id": owner, "owner_name": next(u[2] for u in USERS if u[0] == owner), "sales_team": "", "status": status,
                                   "field_source": {}, "brief_doc_id": "", "brief_revision": "", "created_by": "seed", "created_at": now_iso(),
                                   "updated_at": now_iso(), "completed_at": "", "unlocked_until": "", "moved_from": ""})
    for p in ("RET", "DSV", "REA", "DIG", "P2M"):
        year = today.year
        ctx.t("ID_Sequence").insert({"seq_key": f"CMP-{p}-{year}", "value": 2 if p == "RET" else 1})
    from app.services.sheets import provision_for_user

    for uid, *_ in USERS:
        provision_for_user(ctx, uid)
    flyer = ws.add_doc("NeoModel one-page flyer\nTurn flat-lays into on-model photos in 48 hours.\nTry 3 SKUs free.", "application/pdf", "Flyer")
    notes = ws.add_doc("Discovery call with Coastline Swim Co.\nParticipants: CEO, Head of eCommerce.\nPain: too many product shoots each season.\n"
                       "They want ghost mannequin and flat-lay from on-model.\nNext step: send pricing and a 10-SKU sample.", MIME_DOC, "Notes")
    _fill_retail(ctx, ws, today, flyer, notes)
    for s in ctx.t("Data_Sources").find():
        sync_source(ctx, s["source_id"], force=True)


def _fill_retail(ctx: Ctx, ws: FakeWorkspace, today: Any, flyer: str, notes: str) -> None:
    src = next(s for s in ctx.t("Data_Sources").find() if s["practice"] == "RET" and s["user_id"] == "USR-000004")
    book = ws.books[src["sheet_id"]]
    camp = "NeoModel – Fashion & Apparel (USA/EU)"
    d = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731
    aud = []
    for i in range(40):
        aud.append(_row("P1_Audience", {"Campaign Name": camp, "Date Added": d(50), "Company Name": f"Brand {i % 18}", "Company Website": f"brand{i % 18}.com",
                                        "Contact Name": f"Contact {i}", "Job Title": ["Director of eCommerce", "Head of Creative", "Marketing Manager", "VP Digital"][i % 4],
                                        "Seniority": ["Director", "Head", "Manager", "VP"][i % 4], "Industry": "Fashion & Apparel", "Geography": ["USA", "EU"][i % 2],
                                        "Contact Email": f"c{i}@brand{i % 18}.com", "Company Size": "201-500"}))
    book["P1_Audience"] += aud
    email = []
    for wk in range(6):
        for var, subj in (("Variant A", "Cancel your next product shoot"), ("Variant B", "Need more visuals for your catalog?")):
            email.append(_row("P2_Email_Activity", {"Campaign Name": camp, "Send Date": d(45 - wk * 7), "Geo": "USA", "Batch": f"Batch {wk + 1}", "A/B Variant": var,
                                                    "Email Stage": "Initial", "Subject Line": subj, "Total Sent": 320, "Delivered": 316, "Unique Opens": 180,
                                                    "Unique User Clicks": 9 if var == "Variant A" else 2, "Landing Page Visits": 8 if var == "Variant A" else 2,
                                                    "Landing Page Conversions": 0, "Positive Replies": 1 if var == "Variant A" else 0}))
            email.append(_row("P2_Email_Activity", {"Campaign Name": camp, "Send Date": d(42 - wk * 7), "Geo": "USA", "Batch": f"Batch {wk + 1}", "A/B Variant": var,
                                                    "Email Stage": "Followup1", "Subject Line": "Re: " + subj, "Total Sent": 300, "Delivered": 298,
                                                    "Unique Opens": 120, "Unique User Clicks": 2, "Positive Replies": 0}))
    book["P2_Email_Activity"] += email
    book["P2_Responses"] += [_row("P2_Responses", {"Campaign Name": camp, "Received Date": d(20), "Channel": "Email", "Stage Replied To": "Initial",
                                                   "Company Name": "Coastline Swim Co.", "Reply Text": "We're interested in on-body to ghost mannequin / flat.",
                                                   "Response Type": "Meeting interest", "Meeting Requested": "Yes", "Deal Amount (USD)": 25000})]
    msgs = []
    for i in range(6):
        msgs.append(_row("P3_Content", {"Campaign Name": camp, "First Sent Date": d(45), "Channel": "Email", "Message Stage": ["Initial", "Followup1", "Followup2"][i % 3],
                                        "Variant": ["Variant A", "Variant B"][i % 2], "Subject Line": "Cancel your next product shoot",
                                        "Message Body": "Hi {FirstName}, every new colourway means another shoot. NeoModel turns flat-lays into on-model photos in 48 hours. "
                                                        "Send 3 SKUs and we'll return samples free.", "CTA": "Send 3 SKUs for a free sample",
                                        "Links in Message": "NeoModel one-page flyer"}))
    book["P3_Content"] += msgs
    book["P3_Linked_Content"] += [_row("P3_Linked_Content", {"Campaign Name": camp, "First Used Date": d(45), "Channel": "Email", "Link Type": "Google Drive flyer",
                                                             "Link Name": "NeoModel one-page flyer", "URL": f"https://drive.google.com/file/d/{flyer}/view"})]
    book["P4_Meetings"] += [_row("P4_Meetings", {"Campaign Name": camp, "Meeting Date": d(15), "Company Name": "Coastline Swim Co.", "Meeting Type": "Discovery",
                                                 "Meeting Status": "Held", "Notes / Transcript (Google Doc link)": f"https://docs.google.com/document/d/{notes}/edit",
                                                 "Next Step": "Send pricing and a 10-SKU sample", "POC Interest": "Yes"})]
    camp_tab = book["Campaigns"]
    while len(camp_tab) < 2:
        camp_tab.append([])
    row = camp_tab[1] + [""] * (13 - len(camp_tab[1]))
    row[9], row[10] = camp, "Offering on-model to ghost-mannequin conversion gets more positive replies"
    camp_tab[1] = row
