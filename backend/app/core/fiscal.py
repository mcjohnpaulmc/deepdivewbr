"""Financial-year weeks (spec §4.16).

The financial year runs 1 April – 31 March. Weeks run Monday–Sunday. Week 1
runs from 1 April to the first Sunday; dates before 1 April belong to the
previous FY. Label: ``FY26-27 W36``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta


def fy_start_year(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def fy_label(d: date) -> str:
    y = fy_start_year(d)
    return f"FY{y % 100:02d}-{(y + 1) % 100:02d}"


def fy_week(d: date) -> int:
    start = date(fy_start_year(d), 4, 1)
    monday_before = start - timedelta(days=start.weekday())
    return (d - monday_before).days // 7 + 1


def fy_week_label(d: date) -> str:
    return f"{fy_label(d)} W{fy_week(d):02d}"


def fy_week_range(fy_start: int, week: int) -> tuple[date, date]:
    start = date(fy_start, 4, 1)
    monday = start - timedelta(days=start.weekday()) + timedelta(weeks=week - 1)
    first = max(monday, start)
    last = min(monday + timedelta(days=6), date(fy_start + 1, 3, 31))
    return first, last


def parse_date(value: object) -> date | None:
    """Accept ISO dates, Sheets serial numbers and common written forms; return None if unparseable."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, int | float):
        if 20000 < float(value) < 80000:  # Google Sheets / Excel serial date
            return date(1899, 12, 30) + timedelta(days=int(value))
        return None
    text = str(value).strip()
    for candidate in (text, text[:10]):
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d-%B-%Y", "%d %B %Y"):
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None
