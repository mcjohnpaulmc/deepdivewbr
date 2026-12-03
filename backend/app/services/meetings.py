"""P4: meetings from the data sheet, Google Doc notes / transcripts and Drive recordings (spec §4.8).

Recordings: downloaded by the worker to a private temporary directory (size
limit), audio extracted and split with ffmpeg (no shell, fixed arguments,
timeout), transcribed, then the temporary files are deleted. Only the audio is
used and consent must be confirmed in the sheet. Transcripts are kept only in
the private S3 bucket (encrypted) when configured; the data store holds the
extracted fields.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess  # nosec B404 - fixed ffmpeg/ffprobe arguments, no shell
import tempfile
from pathlib import Path
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.services.analysis import rows, weighted
from app.services.common import Ctx, get_setting, require_drive_access, row_owner_email
from app.store.google import file_id_from_url
from app.store.tables import now_iso

DOC_COL, VIDEO_COL = "Notes / Transcript (Google Doc link)", "Recording (Google Drive video link)"
FIELD_ORDER = ["participants", "pain_points", "requirements", "current_process", "solution_fit", "technical_fit", "budget_readiness",
               "decision_authority", "urgency", "objections", "competitors", "next_steps", "poc_interest"]


def _run(cmd: list[str], timeout: int) -> str:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, f"{cmd[0]} is not installed on the worker")
    res = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603  # nosec B603
    if res.returncode != 0:
        raise AppError(ErrorCode.FILE_REJECTED, "The recording could not be processed")
    return res.stdout


VIDEO_FORMATS = {"mov", "mp4", "m4a", "matroska", "webm", "mp3", "wav"}  # ffprobe format names allowed in


def transcribe_video(ctx: Ctx, file_id: str, campaign_id: str) -> str:
    with tempfile.TemporaryDirectory(prefix="ci-rec-") as tmp:
        src = Path(tmp) / "input.bin"
        with src.open("wb") as fh:
            ctx.ws.download(file_id, ctx.settings.max_video_mb * 1024 * 1024, fh.write)
        safe = ["-protocol_whitelist", "file", "-probesize", "50M"]  # local file only: a crafted playlist can't make ffmpeg fetch URLs
        probe = _run(["ffprobe", "-v", "error", *safe, "-show_entries", "format=format_name,duration", "-of", "default=nw=1", str(src)], 120)
        info = dict(line.split("=", 1) for line in probe.splitlines() if "=" in line)
        fmt = next((f for f in str(info.get("format_name", "")).split(",") if f in VIDEO_FORMATS), "")
        if not fmt:
            raise AppError(ErrorCode.FILE_REJECTED, "Only MP4, MOV, MKV, WebM, M4A, MP3 or WAV recordings can be transcribed")
        try:
            duration = float(info.get("duration") or 0)
        except ValueError:
            duration = 0.0
        if duration <= 0 or duration > 3 * 3600:
            raise AppError(ErrorCode.FILE_REJECTED, "Recordings must be between 1 second and 3 hours")
        _run(["ffmpeg", "-nostdin", "-v", "error", *safe, "-f", fmt, "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", "-f", "segment",
              "-segment_time", "600", str(Path(tmp) / "part%03d.mp3")], 1800)
        src.unlink(missing_ok=True)
        parts = sorted(Path(tmp).glob("part*.mp3"))
        texts = [ctx.ai.transcribe(p, minutes=min(10.0, duration / 60 - 10 * i), campaign_id=campaign_id) for i, p in enumerate(parts)]
        return "\n".join(texts)


def _store_transcript(ctx: Ctx, key: str, text: str) -> str:
    if ctx.s3 is None or not ctx.settings.s3_bucket:
        return ""
    obj = f"transcripts/{hashlib.sha256(key.encode()).hexdigest()}.txt"
    ctx.s3.put_object(Bucket=ctx.settings.s3_bucket, Key=obj, Body=text.encode(), ServerSideEncryption="AES256", ContentType="text/plain")
    return obj


def _level(f: dict[str, Any], mapping: dict[str, float]) -> float | None:
    v = str(f.get("value") or "").lower()
    if not v or v.startswith("not "):
        return None
    for k, s in mapping.items():
        if k in v:
            return s
    return 70.0 if f.get("basis") == "Inferred" else 100.0


def meeting_score(ctx: Ctx, sheet: dict[str, Any], fields: dict[str, Any]) -> float | None:
    w = get_setting(ctx, "p4_weights")
    has = lambda k: bool(str((fields.get(k) or {}).get("value") or "").strip()) and not str(fields[k]["value"]).lower().startswith("not ")  # noqa: E731
    next_step = 100.0 if str(sheet.get("Next Step") or "").strip() or has("next_steps") else 0.0
    poc_sheet = str(sheet.get("POC Interest") or "")
    poc = 100.0 if poc_sheet == "Yes" else 0.0 if poc_sheet == "No" else _level(fields.get("poc_interest") or {}, {"no": 0, "proposed": 100, "yes": 100})
    dims = {
        "completion": 100.0,
        "stakeholder": 100.0 if has("decision_authority") else 60.0 if has("participants") else None,
        "pain_point": _level(fields.get("pain_points") or {}, {}),
        "solution_fit": _level(fields.get("solution_fit") or {}, {"high": 100, "medium": 60, "low": 30}),
        "next_step": next_step,
        "poc": poc,
    }
    s, _ = weighted(dims, w)
    return s


def analyse_meetings(ctx: Ctx, campaign_id: str, user_id: str = "system") -> int:
    n = 0
    for m in rows(ctx, "Meetings", campaign_id):
        d = m["data"]
        if d.get("Meeting Status") != "Held":
            continue
        doc, video = str(d.get(DOC_COL) or ""), str(d.get(VIDEO_COL) or "")
        if not doc and not video:
            ctx.t("Meeting_Analyses").upsert_many([{"meeting_key": m["row_key"], "campaign_id": campaign_id, "status": "No notes",
                                                    "message": "Link a Google Doc (notes/transcript) or a recording to analyse this meeting",
                                                    "sources": {}, "fields": {}, "score": None, "transcript_ref": "", "model": "",
                                                    "created_at": now_iso(), "archived": False}])
            continue
        try:
            sources: dict[str, str] = {}
            text = ""
            owner = row_owner_email(ctx, m)
            if doc:  # a transcript or notes Doc is preferred when both exist
                fid = file_id_from_url(doc)
                require_drive_access(ctx, fid, owner)
                sources["doc"] = f"{fid}@{ctx.ws.file_meta(fid).get('version', '')}"
            if video and not doc:
                vid = file_id_from_url(video)
                require_drive_access(ctx, vid, owner)
                sources["video"] = f"{vid}@{ctx.ws.file_meta(vid).get('version', '')}"
            prior = ctx.t("Meeting_Analyses").get(m["row_key"])
            sig = json.dumps(sources, sort_keys=True) + json.dumps({k: d.get(k) for k in ("Next Step", "POC Interest")}, sort_keys=True)
            if prior and prior.get("status") == "Analysed" and prior.get("sources", {}).get("_sig") == sig:
                continue
            text = ctx.ws.export_text(file_id_from_url(doc)) if doc else transcribe_video(ctx, file_id_from_url(video), campaign_id)
            if len(text.strip()) < 40:
                raise AppError(ErrorCode.VALIDATION_FAILED, "The notes are too short to analyse")
            header = (f"Sheet values entered by the salesperson (keep these; AI fills only blanks): attendees: {d.get('Client Attendees (name – title)', '')}; "
                      f"next step: {d.get('Next Step', '')}; POC interest: {d.get('POC Interest', '')}")
            res = ctx.ai.run("meeting_extract", text, header=header, campaign_id=campaign_id, phase="P4", user_id=user_id)
            out = res.output.model_dump()
            fields = {k: out[k] for k in FIELD_ORDER}
            for k, v in (("next_steps", d.get("Next Step")), ("participants", d.get("Client Attendees (name – title)"))):
                if str(v or "").strip():
                    fields[k] = {"value": str(v)[:2000], "basis": "Stated", "confidence": 1.0, "source": "sheet"}
            for k, ev in (out.get("evidence") or {}).items():
                if k in fields:
                    fields[k]["evidence"] = str(ev)[:300]
            ref = _store_transcript(ctx, m["row_key"], text)
            ctx.t("Meeting_Analyses").upsert_many([{"meeting_key": m["row_key"], "campaign_id": campaign_id, "status": "Analysed", "message": "",
                                                    "sources": {**sources, "_sig": sig}, "fields": fields, "score": meeting_score(ctx, d, fields),
                                                    "transcript_ref": ref, "model": res.model, "created_at": now_iso(), "archived": False}])
            n += 1
        except AppError as exc:
            ctx.t("Meeting_Analyses").upsert_many([{"meeting_key": m["row_key"], "campaign_id": campaign_id, "status": "Failed", "message": exc.message[:300],
                                                    "sources": {}, "fields": {}, "score": None, "transcript_ref": "", "model": "", "created_at": now_iso(),
                                                    "archived": False}])
    return n
