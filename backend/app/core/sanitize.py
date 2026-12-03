"""Neutralise values before they are written to Google Sheets or exported.

A string starting with = + - @ (or a tab / carriage return) is executed as a
formula by Google Sheets, Excel and CSV viewers. Every value written by the
repositories and every export passes through ``sanitize_record``.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")
_CONTROL = {"Cc", "Cf"}
MAX_CELL_CHARS = 45_000  # Google Sheets limit is 50,000 characters per cell


def neutralise_formula(value: str) -> str:
    if value.startswith(_FORMULA_PREFIXES) and not _NUMBER.match(value):
        return "'" + value
    return value


def clean_text(value: str, max_len: int = MAX_CELL_CHARS) -> str:
    """Strip control characters (keeping newlines and tabs) and cap the length."""
    cleaned = "".join(ch for ch in value if ch in "\n\t" or unicodedata.category(ch) not in _CONTROL)
    return cleaned.strip()[:max_len]


def sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return neutralise_formula(clean_text(value))
    return value


def sanitize_record(record: dict[str, Any]) -> dict[str, Any]:
    return {key: sanitize_value(val) for key, val in record.items()}
