"""Table definitions for the Google Sheets data store (spec §5).

Each table lives in one tab of one of four spreadsheets. Columns are typed so
values round-trip correctly: s=text, i=int, f=float, b=bool, j=JSON.
Every table has ``archived``: records are archived, never hard-deleted
(telemetry is the exception: monthly tabs older than the retention period are
removed).
"""

from __future__ import annotations

from dataclasses import dataclass

MASTER, CONFIG, LOGS = "master", "config", "logs"


@dataclass(frozen=True)
class TableDef:
    name: str
    book: str
    key: str
    columns: tuple[tuple[str, str], ...]
    append_only: bool = False

    @property
    def names(self) -> list[str]:
        return [c for c, _ in self.columns]

    def type_of(self, col: str) -> str:
        return dict(self.columns).get(col, "s")


def _cols(spec: str) -> tuple[tuple[str, str], ...]:
    out = []
    for part in spec.split():
        name, _, typ = part.partition(":")
        out.append((name, typ or "s"))
    out.append(("archived", "b"))
    return tuple(out)


PHASE_ROW_COLS = "row_key campaign_id source_id tab sheet_row:i fy fy_week:i row_date data:j status message synced_at sync_run_id"

TABLES: dict[str, TableDef] = {
    t.name: t
    for t in [
        # ---- config spreadsheet ----
        TableDef("Users", CONFIG, "user_id", _cols(
            "user_id email name role practices:j team team_lead:b sensitive:b status google_sub session_version:i "
            "created_at created_by last_login_at")),
        TableDef("Practices", CONFIG, "code", _cols("code name description lead_user_ids:j active:b created_at")),
        TableDef("Settings", CONFIG, "key", _cols("key value:j version:i updated_by updated_at")),
        TableDef("Access_Requests", CONFIG, "request_id", _cols("request_id email name requested_at status decided_by")),
        TableDef("Data_Sources", CONFIG, "source_id", _cols(
            "source_id user_id practice sheet_id sheet_url template_version status last_sync_run_id last_synced_at last_modified created_at")),
        TableDef("ID_Sequence", CONFIG, "seq_key", _cols("seq_key value:i")),
        # ---- master spreadsheet ----
        TableDef("Campaigns", MASTER, "campaign_id", _cols(
            "campaign_id practice name solution solution_pitch objective industries geography company_size revenue_band "
            "target_titles seniority channels start_date owner_id owner_name sales_team status field_source:j brief_doc_id "
            "brief_revision created_by created_at updated_at completed_at unlocked_until moved_from")),
        TableDef("Briefs", MASTER, "brief_id", _cols(
            "brief_id doc_id doc_revision extracted:j hypotheses:j created_by created_at campaign_id")),
        TableDef("Audience", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Email_Activity", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("LinkedIn_Activity", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Smartlink_Activity", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Responses", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Content_Messages", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Linked_Content", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Meetings", MASTER, "row_key", _cols(PHASE_ROW_COLS)),
        TableDef("Hypotheses", MASTER, "hypothesis_id", _cols(
            "hypothesis_id campaign_id statement source rec_id phase metric:j baseline:j min_sample:i result evidence "
            "created_by created_at updated_at source_ref status_note")),
        TableDef("Recommendations", MASTER, "rec_id", _cols(
            "rec_id campaign_id phase impact title evidence action angles:j status hypothesis_ids:j gap_key created_at")),
        TableDef("Overrides", MASTER, "override_id", _cols(
            "override_id entity entity_id field ai_value:j value:j reason user_id created_at active:b")),
        TableDef("Decisions", MASTER, "decision_id", _cols(
            "decision_id campaign_id ai_recommendation decision accepted:b owner_id owner_name comments created_at")),
        TableDef("Content_Scores", MASTER, "score_id", _cols(
            "score_id campaign_id channel message_key scores:j overall:f findings:j sample_reason model prompt_version created_at")),
        TableDef("Link_Snapshots", MASTER, "snapshot_id", _cols(
            "snapshot_id link_key campaign_id captured_at content_hash text status message final_url revision")),
        TableDef("Link_Scores", MASTER, "score_id", _cols(
            "score_id link_key snapshot_id campaign_id scores:j overall:f findings:j model created_at")),
        TableDef("Meeting_Analyses", MASTER, "meeting_key", _cols(
            "meeting_key campaign_id status message sources:j fields:j score:f transcript_ref model created_at")),
        TableDef("Phase_Scores", MASTER, "score_key", _cols(
            "score_key campaign_id phase score:f coverage:i dims:j metrics:j status computed_at")),
        TableDef("Funnel_Diagnoses", MASTER, "diag_id", _cols(
            "diag_id campaign_id link_key pattern rates:j explanation focus created_at")),
        TableDef("Correction_Requests", MASTER, "request_id", _cols(
            "request_id campaign_id sync_run_id rows:i status requested_by decided_by created_at decided_at")),
        # ---- logs spreadsheet ----
        TableDef("Audit_Log", LOGS, "audit_id", _cols("audit_id at user_id action entity entity_id detail:j"), append_only=True),
        TableDef("AI_Usage_Log", LOGS, "call_id", _cols(
            "call_id timestamp_utc campaign_id phase task_type model prompt_version input_tokens:i cached_tokens:i output_tokens:i "
            "audio_minutes:f cost_usd:f latency_ms:i status cache_hit:b triggered_by"), append_only=True),
        TableDef("Notification_Log", LOGS, "notif_id", _cols("notif_id at kind recipients:j subject status ref"), append_only=True),
        TableDef("Sync_Runs", LOGS, "run_id", _cols("run_id source_id kind started_at finished_at status counts:j errors:j")),
        TableDef("Uploads", LOGS, "upload_id", _cols("upload_id user_id tab filename sha256 status counts:j created_at")),
    ]
}

TELEMETRY_COLUMNS = ["event_id", "at", "user_id", "email", "role", "practices", "session_id", "category", "event", "route", "entity",
                     "campaign_id", "outcome", "duration_ms", "ip", "ua"]

# Sheet tab → phase-row table
PHASE_TABLE_BY_TAB = {
    "P1_Audience": "Audience",
    "P2_Email_Activity": "Email_Activity",
    "P2_LinkedIn_Activity": "LinkedIn_Activity",
    "P2_Smartlink_Activity": "Smartlink_Activity",
    "P2_Responses": "Responses",
    "P3_Content": "Content_Messages",
    "P3_Linked_Content": "Linked_Content",
    "P4_Meetings": "Meetings",
}
