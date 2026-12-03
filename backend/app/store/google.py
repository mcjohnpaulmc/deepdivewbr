"""Google Workspace access (Sheets, Drive, Docs, Gmail) through one service account.

The browser never talks to Google APIs; only the backend does, with a service
account that can open only files shared with it or created by it. Gmail uses
domain-wide delegation limited to ``gmail.send`` for the no-reply sender.

``FakeWorkspace`` implements the same interface in memory for tests and local
development.
"""

from __future__ import annotations

import base64
import io
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.mime.text import MIMEText
from typing import Any, Protocol

from app.core.errors import AppError, ErrorCode

SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
GMAIL_SCOPE = ["https://www.googleapis.com/auth/gmail.send"]
ACL_SCOPE = ["https://www.googleapis.com/auth/drive.metadata.readonly"]
FILE_ID = re.compile(r"(?:/d/|id=|/folders/)([A-Za-z0-9_-]{20,})")
MIME_DOC = "application/vnd.google-apps.document"
MIME_SLIDES = "application/vnd.google-apps.presentation"
MIME_SHEET = "application/vnd.google-apps.spreadsheet"
MIME_FOLDER = "application/vnd.google-apps.folder"



def _delegation_error(exc: Exception) -> AppError:
    """Turn a failed delegated-token request into a clear error.

    ``unauthorized_client`` means the Workspace admin has not authorised ``drive.metadata.readonly`` for the service account
    (README section 1, step 4). That is a set-up problem, so it must not look like "this person can't open the file".
    Anything else (e.g. ``invalid_grant``: the mailbox is suspended or doesn't exist) really does mean no access.
    """
    if "unauthorized_client" in str(exc):
        return AppError(ErrorCode.UPSTREAM_UNAVAILABLE,
                        "Google Drive access checks are not set up: a Workspace admin must authorise the service account for "
                        "drive.metadata.readonly under domain-wide delegation (see README section 1)")
    return AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "Google would not let the app check Drive access for this person (is their account active?)")


def file_id_from_url(url: str) -> str:
    """Extract a Drive/Docs file ID from a link. Only the ID is used; the URL itself is never fetched."""
    text = (url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", text):
        return text
    if not re.match(r"^https://(docs|drive)\.google\.com/", text):
        raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "Paste a docs.google.com or drive.google.com link")
    m = FILE_ID.search(text)
    if not m:
        raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "Could not find a file ID in the link")
    return m.group(1)


class Workspace(Protocol):
    service_account_email: str

    # Sheets
    def get_values(self, sheet_id: str, range_: str) -> list[list[Any]]: ...
    def batch_get(self, sheet_id: str, ranges: list[str]) -> dict[str, list[list[Any]]]: ...
    def update_values(self, sheet_id: str, updates: list[tuple[str, list[list[Any]]]]) -> None: ...
    def append_values(self, sheet_id: str, range_: str, rows: list[list[Any]]) -> None: ...
    def sheet_tabs(self, sheet_id: str) -> dict[str, int]: ...
    def sheets_batch_update(self, sheet_id: str, requests: list[dict[str, Any]]) -> None: ...
    # Drive
    def file_meta(self, file_id: str) -> dict[str, Any]: ...
    def copy_file(self, file_id: str, name: str, parent_id: str) -> str: ...
    def ensure_folder(self, name: str, parent_id: str) -> str: ...
    def share(self, file_id: str, email: str, role: str) -> None: ...
    def user_can_read(self, file_id: str, email: str) -> bool: ...
    def unshare(self, file_id: str, email: str) -> None: ...
    def export_text(self, file_id: str) -> str: ...
    def download(self, file_id: str, max_bytes: int, sink: Callable[[bytes], None]) -> None: ...
    # Gmail
    def send_mail(self, sender: str, to: list[str], subject: str, html: str) -> None: ...


def _http_status(exc: Exception) -> int:
    return int(getattr(getattr(exc, "resp", None), "status", 0) or 0)


def _retry[T](fn: Callable[[], T], attempts: int = 5) -> T:
    """Exponential backoff on 429/5xx; 403/404 become a clear 'not accessible' error."""
    for i in range(attempts):
        try:
            return fn()
        except AppError:
            raise
        except Exception as exc:
            status = _http_status(exc)
            if status in (403, 404):
                raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "The Google file isn't shared with the app or doesn't exist") from exc
            if status not in (0, 429, 500, 502, 503, 504) or i == attempts - 1:
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Google service temporarily unavailable") from exc
            time.sleep(min(30.0, 0.5 * 2**i))
    raise AssertionError("unreachable")


class GoogleWorkspace:  # pragma: no cover - requires Google network access
    def __init__(self, service_account_json: str, mail_sender: str = "") -> None:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        info = json.loads(service_account_json)
        self._info = info
        self.service_account_email = str(info.get("client_email", ""))
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
        self._sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
        self._drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        self._gmail = None
        if mail_sender:
            delegated = service_account.Credentials.from_service_account_info(info, scopes=GMAIL_SCOPE).with_subject(mail_sender)
            self._gmail = build("gmail", "v1", credentials=delegated, cache_discovery=False)
        self._lock = threading.Lock()  # googleapiclient objects are not thread-safe

    def _x(self, req: Any) -> Any:
        with self._lock:
            return _retry(req.execute)

    def get_values(self, sheet_id: str, range_: str) -> list[list[Any]]:
        r = self._x(self._sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=range_, valueRenderOption="UNFORMATTED_VALUE",
                                                               dateTimeRenderOption="FORMATTED_STRING"))
        return list(r.get("values", []))

    def batch_get(self, sheet_id: str, ranges: list[str]) -> dict[str, list[list[Any]]]:
        r = self._x(self._sheets.spreadsheets().values().batchGet(spreadsheetId=sheet_id, ranges=ranges, valueRenderOption="UNFORMATTED_VALUE",
                                                                    dateTimeRenderOption="FORMATTED_STRING"))
        return {rng: vr.get("values", []) for rng, vr in zip(ranges, r.get("valueRanges", []), strict=False)}

    def update_values(self, sheet_id: str, updates: list[tuple[str, list[list[Any]]]]) -> None:
        if not updates:
            return
        body = {"valueInputOption": "RAW", "data": [{"range": r, "values": v} for r, v in updates]}
        self._x(self._sheets.spreadsheets().values().batchUpdate(spreadsheetId=sheet_id, body=body))

    def append_values(self, sheet_id: str, range_: str, rows: list[list[Any]]) -> None:
        self._x(self._sheets.spreadsheets().values().append(spreadsheetId=sheet_id, range=range_, valueInputOption="RAW",
                                                             insertDataOption="INSERT_ROWS", body={"values": rows}))

    def sheet_tabs(self, sheet_id: str) -> dict[str, int]:
        r = self._x(self._sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(title,sheetId)"))
        return {s["properties"]["title"]: int(s["properties"]["sheetId"]) for s in r.get("sheets", [])}

    def sheets_batch_update(self, sheet_id: str, requests: list[dict[str, Any]]) -> None:
        if requests:
            self._x(self._sheets.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": requests}))

    def file_meta(self, file_id: str) -> dict[str, Any]:
        r: dict[str, Any] = self._x(self._drive.files().get(fileId=file_id, supportsAllDrives=True,
                                                            fields="id,name,mimeType,size,modifiedTime,version,webViewLink,trashed"))
        if r.get("trashed"):
            raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "The Google file is in the trash")
        return r

    def copy_file(self, file_id: str, name: str, parent_id: str) -> str:
        # writersCanShare=False: only the app (owner) can change who has access, so sheet access stays in step with app roles.
        r = self._x(self._drive.files().copy(fileId=file_id, supportsAllDrives=True, fields="id",
                                             body={"name": name, "parents": [parent_id], "writersCanShare": False}))
        return str(r["id"])

    def ensure_folder(self, name: str, parent_id: str) -> str:
        safe = name.replace("\\", "\\\\").replace("'", "\\'")
        q = f"name = '{safe}' and '{parent_id}' in parents and mimeType = '{MIME_FOLDER}' and trashed = false"
        r = self._x(self._drive.files().list(q=q, fields="files(id)", supportsAllDrives=True, includeItemsFromAllDrives=True))
        if r.get("files"):
            return str(r["files"][0]["id"])
        r = self._x(self._drive.files().create(body={"name": name, "mimeType": MIME_FOLDER, "parents": [parent_id]}, fields="id",
                                               supportsAllDrives=True))
        return str(r["id"])

    def share(self, file_id: str, email: str, role: str) -> None:
        """Grant or change a user's role (create, or update when a permission already exists — Drive can't downgrade via create)."""
        perms = self._x(self._drive.permissions().list(fileId=file_id, supportsAllDrives=True, fields="permissions(id,emailAddress,role)"))
        existing = next((p for p in perms.get("permissions", []) if str(p.get("emailAddress", "")).lower() == email.lower()), None)
        if existing:
            if existing.get("role") != role and existing.get("role") != "owner":
                self._x(self._drive.permissions().update(fileId=file_id, permissionId=existing["id"], body={"role": role}, supportsAllDrives=True))
            return
        body = {"type": "user", "role": role, "emailAddress": email}
        self._x(self._drive.permissions().create(fileId=file_id, body=body, sendNotificationEmail=False, supportsAllDrives=True))

    def unshare(self, file_id: str, email: str) -> None:
        perms = self._x(self._drive.permissions().list(fileId=file_id, supportsAllDrives=True, fields="permissions(id,emailAddress,role)"))
        for p in perms.get("permissions", []):
            if str(p.get("emailAddress", "")).lower() == email.lower() and p.get("role") != "owner":
                self._x(self._drive.permissions().delete(fileId=file_id, permissionId=p["id"], supportsAllDrives=True))

    def user_can_read(self, file_id: str, email: str) -> bool:
        """Ask Drive *as that user* (domain-wide delegation, drive.metadata.readonly) whether they can open the file.

        The service account can read many files; this stops anyone using it to read files they could not open themselves.
        """
        from google.auth.exceptions import RefreshError
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError

        creds = service_account.Credentials.from_service_account_info(self._info, scopes=ACL_SCOPE).with_subject(email)
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        try:
            r = drive.files().get(fileId=file_id, supportsAllDrives=True, fields="id,trashed").execute(num_retries=2)
        except RefreshError as exc:
            raise _delegation_error(exc) from exc
        except HttpError as exc:
            if exc.resp.status in (401, 403, 404):
                return False
            raise
        return not r.get("trashed")

    def export_text(self, file_id: str) -> str:
        meta = self.file_meta(file_id)
        mime = meta.get("mimeType", "")
        if mime in (MIME_DOC, MIME_SLIDES):
            data = self._x(self._drive.files().export(fileId=file_id, mimeType="text/plain"))
            return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        if mime == "application/pdf":
            buf = io.BytesIO()
            self.download(file_id, 25 * 1024 * 1024, buf.write)
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(buf.getvalue()))
            return "\n\n".join(f"[page {i + 1}]\n{(p.extract_text() or '').strip()}" for i, p in enumerate(reader.pages[:80]))
        if mime.startswith("text/"):
            buf = io.BytesIO()
            self.download(file_id, 5 * 1024 * 1024, buf.write)
            return buf.getvalue().decode("utf-8", errors="replace")
        raise AppError(ErrorCode.GOOGLE_FILE_WRONG_TYPE, f"Can't read text from this file type ({mime or 'unknown'})")

    def download(self, file_id: str, max_bytes: int, sink: Callable[[bytes], None]) -> None:
        from googleapiclient.http import MediaIoBaseDownload

        meta = self.file_meta(file_id)
        if int(meta.get("size") or 0) > max_bytes:
            raise AppError(ErrorCode.FILE_TOO_LARGE, "The file is larger than the allowed limit")

        class _Sink(io.RawIOBase):
            total = 0

            def writable(self) -> bool:
                return True

            def write(self, b: Any) -> int:
                _Sink.total += len(b)
                if _Sink.total > max_bytes:
                    raise AppError(ErrorCode.FILE_TOO_LARGE, "The file is larger than the allowed limit")
                sink(bytes(b))
                return len(b)

        request = self._drive.files().get_media(fileId=file_id, supportsAllDrives=True)
        downloader = MediaIoBaseDownload(_Sink(), request, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            with self._lock:
                _, done = _retry(downloader.next_chunk)

    def send_mail(self, sender: str, to: list[str], subject: str, html: str) -> None:
        if self._gmail is None:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Gmail sender not configured")
        msg = MIMEText(html, "html", "utf-8")
        msg["To"] = ", ".join(to)
        msg["From"] = sender
        msg["Subject"] = subject
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        self._x(self._gmail.users().messages().send(userId="me", body={"raw": raw}))


# ----------------------------------------------------------------------------------------------
@dataclass
class FakeFile:
    name: str
    mime: str
    content: str = ""
    parents: list[str] = field(default_factory=list)
    shared: dict[str, str] = field(default_factory=dict)
    readers: set[str] = field(default_factory=lambda: {"*"})  # "*" = anyone in the domain
    version: int = 1
    size: int = 0


class FakeWorkspace:
    """In-memory Sheets/Drive/Gmail used by tests and local development."""

    service_account_email = "ci-app@project.iam.gserviceaccount.com"

    def __init__(self) -> None:
        self.books: dict[str, dict[str, list[list[Any]]]] = {}
        self.files: dict[str, FakeFile] = {}
        self.sent: list[dict[str, Any]] = []
        self.calls = 0
        self._lock = threading.Lock()
        self._n = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n:06d}" + "x" * 16

    def new_book(self, tabs: dict[str, list[list[Any]]] | None = None, name: str = "Book") -> str:
        sid = self._id("sheet")
        self.books[sid] = {k: [list(r) for r in v] for k, v in (tabs or {}).items()}
        self.files[sid] = FakeFile(name, MIME_SHEET)
        return sid

    @staticmethod
    def _parse(range_: str) -> tuple[str, int, int, int | None]:
        tab, _, cells = range_.partition("!")
        tab = tab.strip("'")
        m = re.match(r"([A-Z]+)(\d*)(?::([A-Z]+)(\d*))?$", cells or "A1")
        if not m:
            return tab, 0, 0, None

        def col(s: str) -> int:
            n = 0
            for ch in s:
                n = n * 26 + ord(ch) - 64
            return n - 1

        r0 = int(m.group(2) or 1) - 1
        return tab, r0, col(m.group(1)), (col(m.group(3)) if m.group(3) else None)

    def get_values(self, sheet_id: str, range_: str) -> list[list[Any]]:
        self.calls += 1
        tab, r0, c0, c1 = self._parse(range_)
        grid = self.books[sheet_id].get(tab)
        if grid is None:
            raise AppError(ErrorCode.SHEET_TEMPLATE_MISMATCH, f"Tab {tab} not found")
        out = []
        for row in grid[r0:]:
            part = row[c0 : (c1 + 1 if c1 is not None else None)]
            out.append(list(part))
        while out and not any(str(v) != "" for v in out[-1]):
            out.pop()
        return out

    def batch_get(self, sheet_id: str, ranges: list[str]) -> dict[str, list[list[Any]]]:
        return {r: self.get_values(sheet_id, r) for r in ranges}

    def update_values(self, sheet_id: str, updates: list[tuple[str, list[list[Any]]]]) -> None:
        self.calls += 1
        with self._lock:
            for rng, rows in updates:
                tab, r0, c0, _ = self._parse(rng)
                grid = self.books[sheet_id].setdefault(tab, [])
                for i, row in enumerate(rows):
                    while len(grid) <= r0 + i:
                        grid.append([])
                    line = grid[r0 + i]
                    while len(line) < c0 + len(row):
                        line.append("")
                    line[c0 : c0 + len(row)] = row

    def append_values(self, sheet_id: str, range_: str, rows: list[list[Any]]) -> None:
        self.calls += 1
        with self._lock:
            tab, *_ = self._parse(range_)
            grid = self.books[sheet_id].setdefault(tab, [])
            while grid and not any(str(v) != "" for v in grid[-1]):
                grid.pop()
            grid.extend([list(r) for r in rows])

    def sheet_tabs(self, sheet_id: str) -> dict[str, int]:
        return {t: i for i, t in enumerate(self.books[sheet_id])}

    def sheets_batch_update(self, sheet_id: str, requests: list[dict[str, Any]]) -> None:
        for req in requests:
            if "addSheet" in req:
                self.books[sheet_id].setdefault(req["addSheet"]["properties"]["title"], [])
            if "deleteSheet" in req:
                tabs = list(self.books[sheet_id])
                idx = req["deleteSheet"]["sheetId"]
                if idx < len(tabs):
                    del self.books[sheet_id][tabs[idx]]

    def file_meta(self, file_id: str) -> dict[str, Any]:
        f = self.files.get(file_id)
        if f is None:
            raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "The Google file isn't shared with the app or doesn't exist")
        return {"id": file_id, "name": f.name, "mimeType": f.mime, "version": str(f.version), "size": str(f.size or len(f.content)),
                "modifiedTime": f"2026-12-0{min(f.version, 9)}T00:00:00Z", "webViewLink": f"https://docs.google.com/fake/{file_id}"}

    def copy_file(self, file_id: str, name: str, parent_id: str) -> str:
        src = self.books[file_id]
        new = self.new_book({k: [list(r) for r in v] for k, v in src.items()}, name)
        self.files[new].parents = [parent_id]
        return new

    def ensure_folder(self, name: str, parent_id: str) -> str:
        for fid, f in self.files.items():
            if f.mime == MIME_FOLDER and f.name == name and parent_id in f.parents:
                return fid
        fid = self._id("folder")
        self.files[fid] = FakeFile(name, MIME_FOLDER, parents=[parent_id])
        return fid

    def share(self, file_id: str, email: str, role: str) -> None:
        self.files[file_id].shared[email] = role

    def add_doc(self, text: str, mime: str = MIME_DOC, name: str = "Doc", readers: set[str] | None = None) -> str:
        fid = self._id("doc")
        self.files[fid] = FakeFile(name, mime, text, readers=set(readers) if readers is not None else {"*"})
        return fid

    def unshare(self, file_id: str, email: str) -> None:
        self.files[file_id].shared.pop(email, None)

    def user_can_read(self, file_id: str, email: str) -> bool:
        f = self.files.get(file_id)
        return f is not None and ("*" in f.readers or email.lower() in f.readers or email.lower() in f.shared)

    def export_text(self, file_id: str) -> str:
        f = self.files.get(file_id)
        if f is None:
            raise AppError(ErrorCode.GOOGLE_FILE_NOT_ACCESSIBLE, "The Google file isn't shared with the app or doesn't exist")
        if f.mime.startswith("video/"):
            raise AppError(ErrorCode.GOOGLE_FILE_WRONG_TYPE, "Can't read text from this file type")
        return f.content

    def download(self, file_id: str, max_bytes: int, sink: Callable[[bytes], None]) -> None:
        f = self.files[file_id]
        data = f.content.encode()
        if len(data) > max_bytes or (f.size and f.size > max_bytes):
            raise AppError(ErrorCode.FILE_TOO_LARGE, "The file is larger than the allowed limit")
        sink(data)

    def send_mail(self, sender: str, to: list[str], subject: str, html: str) -> None:
        self.sent.append({"from": sender, "to": list(to), "subject": subject, "html": html})
