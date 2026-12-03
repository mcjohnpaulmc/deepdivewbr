from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.errors import AppError
from app.services.analysis import email_totals, overall, weighted, z_test
from app.services.campaigns import change_status, create_campaign, read_brief
from app.services.insights import create_override, evaluate_hypothesis
from app.services.sheets import TAB_SPECS, decide_correction, sync_source
from app.services.users import load_current
from tests.conftest import P2M, SALES_REA, SALES_RET


def _src(ctx):
    return next(s for s in ctx.t("Data_Sources").find() if s["practice"] == "RET" and s["user_id"] == SALES_RET)


def _row(tab, values):
    return [values.get(h, "") for h, _ in TAB_SPECS[tab]] + ["", "", ""]


def _resp_row(**kw):
    base = {"Campaign Name": "NeoModel – Fashion & Apparel (USA/EU)", "Received Date": "2026-11-20", "Channel": "Email", "Company Name": "X Co",
            "Reply Text": "Interested", "Response Type": "Positive"}
    base.update(kw)
    return _row("P2_Responses", base)


def _status(book, tab, row_idx):
    hdr = book[tab][0]
    r = book[tab][row_idx]
    return r[hdr.index("Sync Status")], r[hdr.index("Sync Message")], r[hdr.index("Row ID")]


def test_validation_and_write_back(ctx):
    src = _src(ctx)
    book = ctx.ws.books[src["sheet_id"]]
    tomorrow = (ctx.today() + timedelta(days=1)).isoformat()
    book["P2_Responses"] += [
        _resp_row(**{"Reply Text": ""}),  # required missing
        _resp_row(**{"Received Date": tomorrow}),  # future date
        _resp_row(**{"Campaign Name": "Aftermarket Parts Data – NA Distributors"}),  # other practice
        _resp_row(**{"Response Type": "Maybe"}),  # invalid choice
        _resp_row(**{"Reply Text": "=HYPERLINK(\"http://evil\")"}),  # stored as text, never a formula
    ]
    start = len(book["P2_Responses"]) - 5
    sync_source(ctx, src["source_id"], force=True)
    msgs = [_status(book, "P2_Responses", start + i) for i in range(5)]
    assert msgs[0][0] == "Rejected" and "Reply Text" in msgs[0][1]
    assert msgs[1][0] == "Rejected" and "future" in msgs[1][1]
    assert msgs[2][0] == "Rejected" and "practice" in msgs[2][1]
    assert msgs[3][0] == "Rejected" and "Response Type" in msgs[3][1]
    assert msgs[4][0] == "OK" and msgs[4][2].startswith("R")
    stored = ctx.t("Responses").get(f"{src['source_id']}:P2_Responses:{msgs[4][2]}")
    assert stored["data"]["Reply Text"].startswith("=HYPERLINK")  # data store uses RAW writes; exports neutralise


def test_row_ids_stable_and_deleted_rows_archived(ctx):
    src = _src(ctx)
    book = ctx.ws.books[src["sheet_id"]]
    n_before = len(ctx.t("Audience").find())
    first_id = _status(book, "P1_Audience", 1)[2]
    sync_source(ctx, src["source_id"], force=True)
    assert _status(book, "P1_Audience", 1)[2] == first_id
    assert len(ctx.t("Audience").find()) == n_before
    del book["P1_Audience"][1]
    sync_source(ctx, src["source_id"], force=True)
    assert len(ctx.t("Audience").find()) == n_before - 1


def test_email_consistency_and_fy_week_correction(ctx):
    src = _src(ctx)
    book = ctx.ws.books[src["sheet_id"]]
    base = {"Campaign Name": "NeoModel – Fashion & Apparel (USA/EU)", "Send Date": "2026-11-24", "Geo": "USA", "Batch": "B9", "A/B Variant": "None",
            "Email Stage": "Initial", "Subject Line": "S", "Total Sent": 10, "Delivered": 20, "Unique User Clicks": 1, "Positive Replies": 0}
    book["P2_Email_Activity"] += [_row("P2_Email_Activity", base), _row("P2_Email_Activity", {**base, "Delivered": 10, "FY Week": "W01"})]
    n = len(book["P2_Email_Activity"])
    sync_source(ctx, src["source_id"], force=True)
    assert "exceed Total Sent" in _status(book, "P2_Email_Activity", n - 2)[1]
    st = _status(book, "P2_Email_Activity", n - 1)
    assert st[0] == "Warning" and "FY26-27 W35" in st[1]


def test_status_rules_and_corrections(ctx):
    p2m = load_current(ctx, P2M, 1)
    src = _src(ctx)
    book = ctx.ws.books[src["sheet_id"]]
    planned = "NeoModel – Eyewear & Accessories (EU)"
    book["P2_Responses"].append(_resp_row(**{"Campaign Name": planned}))
    sync_source(ctx, src["source_id"], force=True)
    assert "blocks" in _status(book, "P2_Responses", len(book["P2_Responses"]) - 1)[1]
    change_status(ctx, p2m, "CMP-RET-2026-0001", "Completed")
    book["P2_Responses"].append(_resp_row(**{"Company Name": "Late Co"}))
    sync_source(ctx, src["source_id"], force=True)
    assert _status(book, "P2_Responses", len(book["P2_Responses"]) - 1)[0] == "Awaiting approval"
    req = ctx.t("Correction_Requests").find(lambda r: r["status"] == "Pending")[0]
    decide_correction(ctx, p2m, req["request_id"], True)
    assert any(r["data"]["Company Name"] == "Late Co" and r["status"] == "ok" for r in ctx.t("Responses").find())
    with pytest.raises(AppError):
        change_status(ctx, p2m, "CMP-RET-2026-0001", "Active")  # Completed is final


def test_sheet_hypotheses_and_duplicates(ctx):
    src = _src(ctx)
    book = ctx.ws.books[src["sheet_id"]]
    hyps = [h for h in ctx.t("Hypotheses").find() if h["source"] == "Sheet"]
    assert len(hyps) == 1 and book["Campaigns"][1][11] == hyps[0]["hypothesis_id"]
    book["Campaigns"].append([""] * 9 + ["NeoModel – Fashion & Apparel (USA/EU)", "offering ON-MODEL to ghost-mannequin conversion gets more positive replies", "", ""])
    book["Campaigns"].append([""] * 9 + ["Unknown campaign", "Some statement that is long enough", "", ""])
    sync_source(ctx, src["source_id"], force=True)
    assert len([h for h in ctx.t("Hypotheses").find() if h["source"] == "Sheet"]) == 1  # duplicate rejected
    assert book["Campaigns"][-1][12].startswith("Rejected")
    alerts = [m for m in ctx.ws.sent if "hypothesis" in m["subject"].lower()]
    assert alerts and all("<script" not in m["html"] for m in alerts)


def test_campaign_from_brief_id_format_and_name_uniqueness(ctx):
    sales = load_current(ctx, SALES_RET, 1)
    doc = ctx.ws.add_doc("NeoModel Fashion retail brief for USA\nICP: fashion brands\nHypotheses\n- Leading with cost wins replies\n\nEnd")
    b = read_brief(ctx, sales, f"https://docs.google.com/document/d/{doc}/edit")
    assert b["extracted"]["brief_hypotheses"][0]["statement"].startswith("Leading with cost")
    c = create_campaign(ctx, sales, {"brief_id": b["brief_id"], "practice": "RET", "name": "Retail Q1 Push", "owner_id": SALES_RET,
                                     "hypotheses": [{"statement": "Leading with cost wins replies", "source": "Brief"}]})
    assert c["campaign_id"] == f"CMP-RET-{ctx.today().year}-0003"
    with pytest.raises(AppError):
        create_campaign(ctx, sales, {"brief_id": b["brief_id"], "practice": "RET", "name": "Again", "owner_id": SALES_RET})  # brief reused
    with pytest.raises(AppError):
        create_campaign(ctx, sales, {"brief_id": read_brief(ctx, sales, doc)["brief_id"], "practice": "DSV", "name": "Other practice", "owner_id": SALES_RET})


def test_brief_url_must_be_google():
    from app.store.google import file_id_from_url

    with pytest.raises(AppError):
        file_id_from_url("https://evil.example/d/abcdefghijklmnopqrstuvwxyz")
    assert file_id_from_url("https://docs.google.com/document/d/abcdefghijklmnopqrstuvwxyz12/edit") == "abcdefghijklmnopqrstuvwxyz12"


def test_scoring_math():
    assert weighted({"a": 50.0, "b": None}, {"a": 30, "b": 70}) == (50.0, 30)
    assert z_test(50, 1000, 20, 1000) is not None and z_test(50, 1000, 20, 1000) > 1.96
    rows = [{"row_date": "2026-11-01", "data": {"Batch": "1", "Geo": "US", "Email Stage": "Initial", "A/B Variant": v, "Delivered": d}}
            for v, d in (("Variant A", 50), ("Variant B", 50), ("Overall", 100))]
    assert [r["A/B Variant"] for r in email_totals(rows)] == ["Overall"]


def test_overall_insufficient_below_half(ctx):
    assert overall(ctx, {"p1": 80.0, "p2": None, "p3": None, "p4": None})["band"] == "Insufficient Data"
    assert overall(ctx, {"p1": 80.0, "p2": 80.0, "p3": None, "p4": None})["band"] == "Continue / Scale"


def test_override_requires_reason_and_persists(ctx):
    p2m = load_current(ctx, P2M, 1)
    with pytest.raises(AppError):
        create_override(ctx, p2m, "phase_score", "CMP-RET-2026-0001:p2", "score", 90, "no")
    create_override(ctx, p2m, "phase_score", "CMP-RET-2026-0001:p2", "score", 90, "Data from another tool confirms")
    p2 = next(r for r in ctx.t("Phase_Scores").find() if r["score_key"] == "CMP-RET-2026-0001:p2")
    assert p2["score"] == 90.0


def test_hypothesis_evaluation_supported(ctx):
    sales = load_current(ctx, SALES_RET, 1)
    from app.services.insights import create_hypothesis

    h = create_hypothesis(ctx, sales, "CMP-RET-2026-0001", "Variant A subject gets more clicks than Variant B", alert=False)
    ctx.t("Hypotheses").update(h["hypothesis_id"], {"metric": {"metric": "click_through_rate", "test_filter": "Variant A", "direction": "higher"},
                                                    "min_sample": 300})
    res = evaluate_hypothesis(ctx, h["hypothesis_id"])
    assert res["result"] == "Supported" and "z =" in res["evidence"]


def test_service_account_cannot_be_used_to_read_others_files(ctx):
    sales_rea = load_current(ctx, SALES_REA, 1)
    secret = ctx.ws.add_doc("DSV board notes: confidential pricing and roadmap for next year " * 3, readers={"priya.raman@mobius.example"})
    with pytest.raises(AppError) as ei:
        read_brief(ctx, sales_rea, f"https://docs.google.com/document/d/{secret}/edit")
    assert ei.value.code.value == "GOOGLE_FILE_NOT_ACCESSIBLE"
    priya = load_current(ctx, "USR-000003", 1)
    assert read_brief(ctx, priya, secret)["doc_name"]  # the person who can open it in Drive is fine


def test_campaign_owner_must_be_in_practice(ctx):
    sales = load_current(ctx, SALES_RET, 1)
    doc = ctx.ws.add_doc("NeoModel Fashion retail brief for USA\nICP: fashion brands\nHypotheses\n- Leading with cost wins replies\n\nEnd")
    for bad_owner in ("USR-000003", "USR-000006"):  # DSV Sales; Sales / Business Head
        with pytest.raises(AppError):
            create_campaign(ctx, sales, {"brief_id": read_brief(ctx, sales, doc)["brief_id"], "practice": "RET", "name": f"Owner test {bad_owner}",
                                         "owner_id": bad_owner})


def test_uploads_respect_campaign_status_and_bound_xlsx(ctx):
    import io

    from openpyxl import Workbook

    from app.services.campaigns import change_status
    from app.services.uploads import _rows, upload
    from tests.conftest import P2M
    p2m = load_current(ctx, P2M, 1)
    change_status(ctx, p2m, "CMP-DSV-2026-0001", "Cancelled", "test")
    from app.services.sheets import TAB_SPECS as SPECS
    camp = ctx.t("Campaigns").get("CMP-DSV-2026-0001")
    heads = [h for h, _k in SPECS["P1_Audience"]]
    sample = {"Campaign Name": camp["name"], "Date Added": "2026-11-02", "Contact Email": "ann@acme.com", "Company Website": "acme.com",
              "Seniority": "C-level"}
    vals = [sample.get(h, "x") for h in heads]
    csv_ = (",".join(heads) + "\n" + ",".join(vals) + "\n").encode()
    r = upload(ctx, p2m, "P1_Audience", "DSV", "a.csv", csv_)
    assert r["counts"]["stored"] == 0 and "Campaign status (Cancelled)" in r["errors"][0]["message"]
    wb = Workbook()
    ws = wb.active
    for _i in range(50):
        ws.append(["x"] * 3)
    ws.cell(row=1, column=16000, value="far")  # declares a huge width
    buf = io.BytesIO()
    wb.save(buf)
    rows = _rows("xlsx", buf.getvalue())
    assert max(len(r) for r in rows) <= 80


def test_deactivated_lead_loses_access_and_reactivation_restores_sheets(ctx):
    from app.services.users import update_practice, update_user
    from tests.conftest import ADMIN, MKT
    admin, p2m = load_current(ctx, ADMIN, 1), load_current(ctx, P2M, 1)
    update_practice(ctx, p2m, "RET", {"lead_user_ids": [MKT]})
    sarah_sheet = next(s for s in ctx.t("Data_Sources").find() if s["user_id"] == SALES_RET and s["practice"] == "RET")
    meera = ctx.t("Users").get(MKT)["email"]
    assert ctx.ws.files[sarah_sheet["sheet_id"]].shared.get(meera) == "reader"
    update_user(ctx, admin, MKT, {"status": "Deactivated"})
    assert meera not in ctx.ws.files[sarah_sheet["sheet_id"]].shared
    assert ctx.t("Practices").get("RET")["lead_user_ids"] == []
    update_user(ctx, admin, SALES_RET, {"status": "Deactivated"})
    assert ctx.t("Data_Sources").get(sarah_sheet["source_id"])["status"] == "Revoked"
    update_user(ctx, admin, SALES_RET, {"status": "Active"})
    assert ctx.t("Data_Sources").get(sarah_sheet["source_id"])["status"] == "Active"


def test_large_narrow_xlsx_accepted():
    import io

    from openpyxl import Workbook

    from app.services.uploads import _rows
    wb = Workbook()
    ws = wb.active
    for i in range(20_001):
        ws.append([i, "x"])
    buf = io.BytesIO()
    wb.save(buf)
    assert len(_rows("xlsx", buf.getvalue())) == 20_001
