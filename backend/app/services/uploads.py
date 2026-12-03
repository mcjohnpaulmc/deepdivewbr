"""File upload fallback (P2M and Administrator only): CSV/XLSX shaped like a data-sheet tab.

Checks: size limit, type detected from content (not the extension), zip-bomb
guard for XLSX, optional ClamAV scan, safe XML parsing (openpyxl uses
defusedxml when installed), then the same row validation as sheet sync.
"""

from __future__ import annotations

import csv
import hashlib
import io
import itertools
import logging
import socket
import struct
import zipfile
from typing import Any

from app.auth.access import CurrentUser, Perm
from app.core.errors import AppError, ErrorCode
from app.services.campaigns import intake_state
from app.services.common import Ctx, audit, new_id
from app.services.sheets import TAB_SPECS, _validate_row
from app.store.schema import PHASE_TABLE_BY_TAB
from app.store.tables import now_iso

MAX_UNZIPPED = 100 * 1024 * 1024

log = logging.getLogger("ci.uploads")


def _detect(data: bytes, filename: str) -> str:
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
                total = sum(i.file_size for i in z.infolist())
                if total > MAX_UNZIPPED or (len(data) and total / len(data) > 200):
                    raise AppError(ErrorCode.FILE_REJECTED, "The file expands to an unsafe size")
                if "xl/workbook.xml" in names:
                    return "xlsx"
        except zipfile.BadZipFile as exc:
            raise AppError(ErrorCode.FILE_REJECTED, "The file is damaged") from exc
        raise AppError(ErrorCode.FILE_TYPE_NOT_ALLOWED, "Only CSV or XLSX files are accepted")
    if b"\x00" in data[:4096]:
        raise AppError(ErrorCode.FILE_TYPE_NOT_ALLOWED, "Only CSV or XLSX files are accepted")
    try:
        data[:65536].decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError(ErrorCode.FILE_TYPE_NOT_ALLOWED, "CSV files must be UTF-8") from exc
    if not filename.lower().endswith(".csv"):
        raise AppError(ErrorCode.FILE_TYPE_MISMATCH, "The file content doesn't match its extension")
    return "csv"


def _clamav(ctx: Ctx, data: bytes) -> None:
    host = ctx.settings.clamav_host
    if not host:
        if ctx.settings.is_production:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Malware scanning is not configured")
        return
    try:
        with socket.create_connection((host, ctx.settings.clamav_port), timeout=30) as s:
            s.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), 64 * 1024):
                chunk = data[i : i + 64 * 1024]
                s.sendall(struct.pack(">I", len(chunk)) + chunk)
            s.sendall(struct.pack(">I", 0))
            reply = s.recv(4096).decode(errors="replace")
    except OSError as exc:  # scanner down: fail closed
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "The malware scanner is unavailable; try again shortly") from exc
    if "FOUND" in reply or "OK" not in reply:
        raise AppError(ErrorCode.FILE_REJECTED, "The file was rejected by the malware scan")


MAX_COLS = 80
MAX_CELLS = 1_000_000


def _rows(kind: str, data: bytes) -> list[list[Any]]:
    if kind == "csv":
        return [list(r)[:MAX_COLS] for r in itertools.islice(csv.reader(io.StringIO(data.decode("utf-8-sig"))), 20001)]
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    # The file's declared dimensions are attacker-controlled (e.g. A1:XFD…), and read-only mode pads every row to them.
    # Ignore them and read a bounded number of columns and cells.
    ws.reset_dimensions()
    out = []
    cells = 0
    for i, r in enumerate(ws.iter_rows(values_only=True, max_col=MAX_COLS)):
        if i > 20000:
            break
        row = ["" if v is None else v for v in r]
        while row and row[-1] == "":
            row.pop()  # trailing blanks don't count towards the cell budget
        cells += len(row)
        if cells > MAX_CELLS:
            raise AppError(ErrorCode.FILE_TOO_LARGE, "The file has too many cells")
        out.append(row)
    wb.close()
    return out


def upload(ctx: Ctx, user: CurrentUser, tab: str, practice: str, filename: str, data: bytes) -> dict[str, Any]:
    user.require(Perm.FILE_UPLOAD)
    if tab not in TAB_SPECS:
        raise AppError(ErrorCode.VALIDATION_FAILED, "Unknown tab")
    if len(data) > ctx.settings.max_upload_mb * 1024 * 1024:
        raise AppError(ErrorCode.FILE_TOO_LARGE, f"Files are limited to {ctx.settings.max_upload_mb} MB")
    kind = _detect(data, filename)
    _clamav(ctx, data)
    sha = hashlib.sha256(data).hexdigest()
    if ctx.t("Uploads").find(lambda u: u["sha256"] == sha and u["tab"] == tab and u["status"] == "Completed"):
        raise AppError(ErrorCode.CONFLICT, "This file has already been processed")
    values = _rows(kind, data)
    if not values:
        raise AppError(ErrorCode.VALIDATION_FAILED, "The file is empty")
    header = [str(h).strip() for h in values[0]]
    spec = TAB_SPECS[tab]
    missing = [h for h, k in spec if k == "R" and h not in header]
    if missing:
        raise AppError(ErrorCode.SHEET_TEMPLATE_MISMATCH, f"Required columns missing: {', '.join(missing)}")
    campaigns = {c["campaign_id"]: c for c in ctx.t("Campaigns").find(lambda c: c["practice"] == practice and user.has_practice(c["practice"]))}
    by_name = {c["name"].strip().lower(): c for c in campaigns.values()}
    upload_id = new_id(ctx, "UPL")
    records, errors, counts = [], [], {"read": 0, "stored": 0, "warnings": 0, "rejected": 0}
    for i, raw in enumerate(values[1:], start=2):
        cell = {h: (raw[j] if j < len(raw) else "") for j, h in enumerate(header) if h}
        if all(str(v).strip() == "" for v in cell.values()):
            continue
        counts["read"] += 1
        status, msg, rec = _validate_row(ctx, tab, spec, cell, campaigns, by_name)
        if rec is None:
            counts["rejected"] += 1
            errors.append({"row": i, "message": msg})
            continue
        state = intake_state(ctx, rec["_campaign"], tab)
        if state != "ok":  # same campaign-status rules as sheet sync; corrections after completion must go through the sheet
            counts["rejected"] += 1
            errors.append({"row": i, "message": f"Campaign status ({rec['_campaign']['status']}) does not accept uploaded {tab} rows"})
            continue
        cmp = rec.pop("_campaign")
        counts["warnings" if status == "Warning" else "stored"] += 1
        records.append({"row_key": f"{upload_id}:{tab}:{i}", "campaign_id": cmp["campaign_id"], "source_id": upload_id, "tab": tab, "sheet_row": i,
                        "fy": rec["fy"], "fy_week": rec["fy_week"], "row_date": rec["row_date"], "data": rec["data"],
                        "status": "warning" if status == "Warning" else "ok", "message": msg[:500], "synced_at": now_iso(),
                        "sync_run_id": upload_id, "archived": False})
    ctx.t(PHASE_TABLE_BY_TAB[tab]).upsert_many(records)
    ctx.t("Uploads").insert({"upload_id": upload_id, "user_id": user.user_id, "tab": tab, "filename": filename[:200], "sha256": sha,
                             "status": "Completed", "counts": counts, "created_at": now_iso()})
    if ctx.s3 is not None and ctx.settings.s3_bucket:
        try:  # the archive copy is best-effort; the rows are already stored and audited either way
            ctx.s3.put_object(Bucket=ctx.settings.s3_bucket, Key=f"uploads/{upload_id}", Body=data, ServerSideEncryption="AES256")
        except Exception:
            log.exception("upload_archive_failed", extra={"fields": {"upload_id": upload_id}})
    audit(ctx, user, f"File uploaded for {tab}: {counts}", "Uploads", upload_id)
    if ctx.enqueue:
        for cid in {r["campaign_id"] for r in records}:
            ctx.enqueue("recompute_campaign", {"campaign_id": cid})
    return {"upload_id": upload_id, "counts": counts, "errors": errors[:500]}
