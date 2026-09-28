"""
Stable newest-first ordering for Fireflies context extracted items.
"""

from __future__ import annotations

import re

_UNKNOWN_SECONDS = -1

_DISPLAY_TIME_RE = re.compile(
    r"^(?:(?P<hours>\d+):)?(?P<minutes>\d{1,2}):(?P<seconds>\d{2})$"
)


def parse_display_timestamp(value: str) -> int | None:
    """Parse display times like M:SS, MM:SS, or H:MM:SS into total seconds."""
    raw = (value or "").strip()
    if not raw:
        return None
    match = _DISPLAY_TIME_RE.match(raw)
    if not match:
        return None
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes"))
    seconds = int(match.group("seconds"))
    return hours * 3600 + minutes * 60 + seconds


def _coerce_timestamp_seconds(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def effective_timestamp_seconds(item: dict) -> int:
    """Seconds into meeting for sorting; unknown times sort last (newest-first lists)."""
    coerced = _coerce_timestamp_seconds(item.get("timestamp_seconds"))
    if coerced is not None and coerced >= 0:
        return coerced
    parsed = parse_display_timestamp(str(item.get("timestamp") or ""))
    if parsed is not None:
        return parsed
    return _UNKNOWN_SECONDS


def sort_extracted_items_newest_first(items: list[dict]) -> list[dict]:
    """Newest-first by meeting time; stable tie-break on item_id."""
    return sorted(
        items,
        key=lambda i: (
            -effective_timestamp_seconds(i),
            str(i.get("item_id") or ""),
        ),
    )
