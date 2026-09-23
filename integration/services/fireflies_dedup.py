"""
Fireflies meeting deduplication

Match rule:
  overlapping time window (±5 min) + 2+ shared participants
→ link duplicate to canonical via FirefliesMeeting.canonical_meeting
→ skip intake + extraction on duplicates
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from django.utils import timezone

if TYPE_CHECKING:
    from integration.models import FirefliesMeeting

logger = logging.getLogger(__name__)

TIME_WINDOW = timedelta(minutes=5)
MIN_SHARED_PARTICIPANTS = 2


def _normalize_participant_token(value: str) -> str:
    return (value or "").strip().lower()


def participant_tokens(meeting: "FirefliesMeeting") -> set[str]:
    """
    Stable identity tokens for a meeting's participants.

    Prefers email; falls back to name when email is missing.
    """
    tokens: set[str] = set()
    raw = meeting.participants or []
    if not isinstance(raw, list):
        return tokens

    for entry in raw:
        if isinstance(entry, str):
            token = _normalize_participant_token(entry)
            if token:
                tokens.add(token)
            continue
        if not isinstance(entry, dict):
            continue
        email = _normalize_participant_token(entry.get("email") or "")
        name = _normalize_participant_token(entry.get("name") or "")
        if email:
            tokens.add(email)
        elif name:
            tokens.add(name)
    return tokens


def find_duplicate_meeting(
    meeting: "FirefliesMeeting",
    *,
    exclude_self: bool = True,
) -> "FirefliesMeeting | None":
    """
    Return the canonical meeting this recording duplicates, or None.

    Candidates must:
      - have a meeting_date within ±5 minutes of this meeting
      - share at least 2 participant tokens
      - not already be marked as a duplicate themselves (prefer roots)
    """
    if not meeting.meeting_date:
        return None

    from integration.models import FirefliesMeeting

    window_start = meeting.meeting_date - TIME_WINDOW
    window_end = meeting.meeting_date + TIME_WINDOW

    my_tokens = participant_tokens(meeting)

    qs = FirefliesMeeting.objects.filter(
        meeting_date__gte=window_start,
        meeting_date__lte=window_end,
        canonical_meeting__isnull=True,  # only match against canonical roots
    ).order_by("created_at", "id")

    if exclude_self and meeting.pk:
        qs = qs.exclude(pk=meeting.pk)

    for candidate in qs:
        shared = my_tokens & participant_tokens(candidate)
        if len(shared) >= MIN_SHARED_PARTICIPANTS:
            return candidate

    return None


def link_as_duplicate(
    meeting: "FirefliesMeeting",
    canonical: "FirefliesMeeting",
) -> "FirefliesMeeting":
    """
    Point `meeting` at `canonical` and mark it so intake/extraction are skipped.
    Does not delete the duplicate row.
    """
    if meeting.pk == canonical.pk:
        return meeting

    # If canonical itself was re-linked, follow to the root
    root = canonical
    seen: set[int] = set()
    while root.canonical_meeting_id and root.pk not in seen:
        seen.add(root.pk)
        root = root.canonical_meeting

    meeting.canonical_meeting = root
    meeting.processing_status = "completed"
    meeting.is_processed = True
    meeting.status = "processed"
    meeting.processing_result = {
        **(meeting.processing_result or {}),
        "deduplicated": True,
        "canonical_meeting_id": root.pk,
        "deduplicated_at": timezone.now().isoformat(),
    }
    meeting.save(
        update_fields=[
            "canonical_meeting",
            "processing_status",
            "is_processed",
            "status",
            "processing_result",
            "updated_at",
        ]
    )
    logger.info(
        "Meeting %s linked as duplicate of canonical %s",
        meeting.pk,
        root.pk,
    )
    return meeting


def resolve_canonical_or_self(meeting: "FirefliesMeeting") -> "FirefliesMeeting":
    """Return the canonical root for a meeting (or itself)."""
    if not meeting.canonical_meeting_id:
        return meeting
    root = meeting.canonical_meeting
    seen = {meeting.pk}
    while root and root.canonical_meeting_id and root.pk not in seen:
        seen.add(root.pk)
        root = root.canonical_meeting
    return root or meeting
