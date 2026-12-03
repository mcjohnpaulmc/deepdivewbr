"""Repository layer over the four Google Sheets (or memory, for tests and local runs).

Consistency across processes (API workers, Celery workers, scheduler):
* every write takes a Redis lock for that table, re-reads the tab, applies the
  change and bumps a Redis version counter;
* every read compares the cached copy's version with Redis and reloads when
  another process has written. Reads within one process are served from cache.
Values are written with ``valueInputOption=RAW``, so nothing typed into a
record is ever evaluated as a formula in the data-store spreadsheets.
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Protocol

from app.core.errors import AppError, ErrorCode
from app.core.kv import KV
from app.core.sanitize import clean_text
from app.store.google import Workspace
from app.store.schema import TABLES, TELEMETRY_COLUMNS, TableDef

Record = dict[str, Any]
Predicate = Callable[[Record], bool]


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------- typing
def to_cell(value: Any, typ: str) -> Any:
    if value is None:
        return ""
    if typ == "j":
        return json.dumps(value, separators=(",", ":"), default=str)[:45000]
    if typ == "b":
        return bool(value)
    if typ in ("i", "f"):
        return value if isinstance(value, int | float) else ""
    return clean_text(str(value))


def from_cell(value: Any, typ: str) -> Any:
    if typ == "j":
        if value in ("", None):
            return None
        try:
            return json.loads(value) if isinstance(value, str) else value
        except json.JSONDecodeError:
            return None
    if typ == "b":
        return value is True or str(value).upper() == "TRUE"
    if typ == "i":
        try:
            return int(float(value)) if value not in ("", None) else None
        except (TypeError, ValueError):
            return None
    if typ == "f":
        try:
            return float(value) if value not in ("", None) else None
        except (TypeError, ValueError):
            return None
    return "" if value is None else str(value)


def _col_letter(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class Table(Protocol):
    d: TableDef

    def get(self, key: str) -> Record | None: ...
    def find(self, pred: Predicate | None = None) -> list[Record]: ...
    def insert(self, rec: Record) -> Record: ...
    def insert_many(self, recs: list[Record]) -> None: ...
    def update(self, key: str, changes: Record) -> Record: ...
    def upsert_many(self, recs: list[Record]) -> tuple[int, int]: ...
    def archive(self, key: str) -> None: ...


def _normalise(d: TableDef, rec: Record) -> Record:
    out = {c: rec.get(c) for c in d.names}
    out["archived"] = bool(rec.get("archived", False))
    return out


class MemoryTable:
    def __init__(self, d: TableDef) -> None:
        self.d = d
        self._rows: dict[str, Record] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> Record | None:
        r = self._rows.get(str(key))
        return None if r is None or r.get("archived") else copy.deepcopy(r)

    def find(self, pred: Predicate | None = None) -> list[Record]:
        with self._lock:
            return [copy.deepcopy(r) for r in self._rows.values() if not r.get("archived") and (pred is None or pred(r))]

    def insert(self, rec: Record) -> Record:
        self.insert_many([rec])
        return self.get(str(rec[self.d.key])) or rec

    def insert_many(self, recs: list[Record]) -> None:
        with self._lock:
            for rec in recs:
                k = str(rec[self.d.key])
                if k in self._rows:
                    raise AppError(ErrorCode.CONFLICT, f"{self.d.name}: duplicate key")
            for rec in recs:
                self._rows[str(rec[self.d.key])] = _normalise(self.d, copy.deepcopy(rec))

    def update(self, key: str, changes: Record) -> Record:
        if self.d.append_only:
            raise AppError(ErrorCode.NOT_PERMITTED, f"{self.d.name} is append-only")
        with self._lock:
            row = self._rows.get(str(key))
            if row is None:
                raise AppError(ErrorCode.NOT_FOUND, "Record not found")
            row.update({k: copy.deepcopy(v) for k, v in changes.items() if k != self.d.key and k in row})
            return copy.deepcopy(row)

    def upsert_many(self, recs: list[Record]) -> tuple[int, int]:
        ins = upd = 0
        with self._lock:
            for rec in recs:
                k = str(rec[self.d.key])
                if k in self._rows:
                    self._rows[k].update({c: copy.deepcopy(v) for c, v in rec.items() if c in self._rows[k]})
                    upd += 1
                else:
                    self._rows[k] = _normalise(self.d, copy.deepcopy(rec))
                    ins += 1
        return ins, upd

    def archive(self, key: str) -> None:
        self.update(key, {"archived": True})


class SheetsTable:
    def __init__(self, d: TableDef, ws: Workspace, sheet_id: str, kv: KV) -> None:
        self.d, self.ws, self.sheet_id, self.kv = d, ws, sheet_id, kv
        self._rows: list[Record] = []
        self._index: dict[str, int] = {}
        self._header: list[str] = []
        self._by_key: dict[str, Record] = {}
        self._version: str | None = "never"
        self._lock = threading.RLock()

    # ---- internal
    def _remote_version(self) -> str:
        return self.kv.get(f"tblver:{self.d.name}") or "0"

    def _load(self, force: bool = False) -> None:
        remote = self._remote_version()
        if not force and remote == self._version:
            return
        values = self.ws.get_values(self.sheet_id, f"'{self.d.name}'!A1:ZZ")
        header = [str(h) for h in (values[0] if values else [])]
        missing = [c for c in self.d.names if c not in header]
        if missing:
            raise AppError(ErrorCode.SHEET_TEMPLATE_MISMATCH, f"Data store tab {self.d.name} is missing columns {missing}; run the bootstrap")
        pos = {c: header.index(c) for c in self.d.names}
        rows, index = [], {}
        for i, raw in enumerate(values[1:]):
            rec = {c: from_cell(raw[p] if p < len(raw) else "", self.d.type_of(c)) for c, p in pos.items()}
            key = str(rec.get(self.d.key) or "")
            if not key:
                continue
            rows.append(rec)
            index[key] = i + 2  # sheet row number
        self._rows, self._index, self._header, self._version = rows, index, header, remote
        self._by_key = {str(r[self.d.key]): r for r in rows}

    def _row_values(self, rec: Record) -> list[Any]:
        return [to_cell(rec.get(h), self.d.type_of(h)) if h in self.d.names else "" for h in self._header]

    def _bump(self) -> None:
        self.kv.incr(f"tblver:{self.d.name}")
        self._version = None  # force reload on next read

    # ---- reads
    def get(self, key: str) -> Record | None:
        with self._lock:
            self._load()
            found = self._by_key.get(str(key))
            rec = copy.deepcopy(found) if found is not None else None
        return None if rec is None or rec.get("archived") else rec

    def find(self, pred: Predicate | None = None) -> list[Record]:
        with self._lock:
            self._load()
            rows = self._rows
            return [copy.deepcopy(r) for r in rows if not r.get("archived") and (pred is None or pred(r))]

    # ---- writes
    def insert(self, rec: Record) -> Record:
        self.insert_many([rec])
        return _normalise(self.d, rec)

    def insert_many(self, recs: list[Record]) -> None:
        if not recs:
            return
        with self.kv.lock(f"tbl:{self.d.name}"), self._lock:
            self._load(force=True)
            dupes = [r[self.d.key] for r in recs if str(r[self.d.key]) in self._index]
            if dupes:
                raise AppError(ErrorCode.CONFLICT, f"{self.d.name}: duplicate key")
            self.ws.append_values(self.sheet_id, f"'{self.d.name}'!A1", [self._row_values(_normalise(self.d, r)) for r in recs])
            self._bump()

    def update(self, key: str, changes: Record) -> Record:
        if self.d.append_only:
            raise AppError(ErrorCode.NOT_PERMITTED, f"{self.d.name} is append-only")
        with self.kv.lock(f"tbl:{self.d.name}"), self._lock:
            self._load(force=True)
            idx = self._index.get(str(key))
            if idx is None:
                raise AppError(ErrorCode.NOT_FOUND, "Record not found")
            cur = self._by_key[str(key)]
            cur = dict(cur, **{k: v for k, v in changes.items() if k != self.d.key and k in self.d.names})
            last = _col_letter(len(self._header) - 1)
            self.ws.update_values(self.sheet_id, [(f"'{self.d.name}'!A{idx}:{last}{idx}", [self._row_values(cur)])])
            self._bump()
            return copy.deepcopy(cur)

    def upsert_many(self, recs: list[Record]) -> tuple[int, int]:
        if not recs:
            return 0, 0
        with self.kv.lock(f"tbl:{self.d.name}", ttl_s=120), self._lock:
            self._load(force=True)
            last = _col_letter(len(self._header) - 1)
            by_key = self._by_key
            updates, inserts = [], []
            for rec in recs:
                k = str(rec[self.d.key])
                if k in self._index:
                    merged = dict(by_key[k], **{c: v for c, v in rec.items() if c in self.d.names})
                    updates.append((f"'{self.d.name}'!A{self._index[k]}:{last}{self._index[k]}", [self._row_values(merged)]))
                else:
                    inserts.append(self._row_values(_normalise(self.d, rec)))
            for i in range(0, len(updates), 500):
                self.ws.update_values(self.sheet_id, updates[i : i + 500])
            if inserts:
                self.ws.append_values(self.sheet_id, f"'{self.d.name}'!A1", inserts)
            self._bump()
            return len(inserts), len(updates)

    def archive(self, key: str) -> None:
        self.update(key, {"archived": True})


class Telemetry(Protocol):
    def append(self, events: list[Record]) -> None: ...
    def read(self, months: int = 2) -> list[Record]: ...
    def purge_older_than(self, months: int) -> int: ...


class MemoryTelemetry:
    def __init__(self) -> None:
        self.rows: list[Record] = []

    def append(self, events: list[Record]) -> None:
        self.rows.extend(copy.deepcopy(events))

    def read(self, months: int = 2) -> list[Record]:
        return copy.deepcopy(self.rows)

    def purge_older_than(self, months: int) -> int:
        return 0


def _month_tabs(n: int, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    y, m, out = now.year, now.month, []
    for _ in range(n):
        out.append(f"Activity_{y}_{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


class SheetsTelemetry:
    """Activity log in a dedicated spreadsheet, one tab per month; tabs older than the retention period are deleted."""

    def __init__(self, ws: Workspace, sheet_id: str) -> None:
        self.ws, self.sheet_id = ws, sheet_id

    def _ensure(self, tab: str) -> None:
        if tab not in self.ws.sheet_tabs(self.sheet_id):
            self.ws.sheets_batch_update(self.sheet_id, [{"addSheet": {"properties": {"title": tab}}}])
            self.ws.update_values(self.sheet_id, [(f"'{tab}'!A1", [TELEMETRY_COLUMNS])])

    def append(self, events: list[Record]) -> None:
        if not events:
            return
        tab = _month_tabs(1)[0]
        self._ensure(tab)
        rows = [[clean_text(str(e.get(c, "") or ""), 500) for c in TELEMETRY_COLUMNS] for e in events]
        self.ws.append_values(self.sheet_id, f"'{tab}'!A1", rows)

    def read(self, months: int = 2) -> list[Record]:
        tabs = self.ws.sheet_tabs(self.sheet_id)
        out: list[Record] = []
        for tab in _month_tabs(months):
            if tab in tabs:
                vals = self.ws.get_values(self.sheet_id, f"'{tab}'!A2:P")
                out.extend({c: (r[i] if i < len(r) else "") for i, c in enumerate(TELEMETRY_COLUMNS)} for r in vals)
        return out

    def purge_older_than(self, months: int) -> int:
        keep = set(_month_tabs(months))
        old = {t: i for t, i in self.ws.sheet_tabs(self.sheet_id).items() if t.startswith("Activity_") and t not in keep}
        if old:
            self.ws.sheets_batch_update(self.sheet_id, [{"deleteSheet": {"sheetId": i}} for i in old.values()])
        return len(old)


class Store:
    """All tables by name: ``store.t('Campaigns')``."""

    def __init__(self, tables: dict[str, Table], telemetry: Telemetry) -> None:
        self._tables = tables
        self.telemetry = telemetry

    def t(self, name: str) -> Table:
        return self._tables[name]

    @classmethod
    def memory(cls) -> Store:
        return cls({n: MemoryTable(d) for n, d in TABLES.items()}, MemoryTelemetry())

    @classmethod
    def sheets(cls, ws: Workspace, kv: KV, book_ids: dict[str, str], telemetry_id: str) -> Store:
        return cls({n: SheetsTable(d, ws, book_ids[d.book], kv) for n, d in TABLES.items()}, SheetsTelemetry(ws, telemetry_id))


def bootstrap_sheets(ws: Workspace, book_ids: dict[str, str]) -> list[str]:
    """Create missing tabs and append missing header columns. Safe to run repeatedly."""
    done = []
    for d in TABLES.values():
        sid = book_ids[d.book]
        tabs = ws.sheet_tabs(sid)
        if d.name not in tabs:
            ws.sheets_batch_update(sid, [{"addSheet": {"properties": {"title": d.name, "gridProperties": {"frozenRowCount": 1}}}}])
            ws.update_values(sid, [(f"'{d.name}'!A1", [d.names])])
            done.append(f"created {d.name}")
            continue
        header = [str(h) for h in (ws.get_values(sid, f"'{d.name}'!A1:ZZ1") or [[]])[0]]
        missing = [c for c in d.names if c not in header]
        if missing:
            ws.update_values(sid, [(f"'{d.name}'!{_col_letter(len(header))}1", [missing])])
            done.append(f"{d.name}: added {missing}")
    return done


def chunks[T](items: Iterable[T], n: int) -> Iterable[list[T]]:
    buf: list[T] = []
    for it in items:
        buf.append(it)
        if len(buf) == n:
            yield buf
            buf = []
    if buf:
        yield buf
