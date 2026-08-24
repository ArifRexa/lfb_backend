"""
Shared helpers for persisting Fireflies transcript data onto FirefliesMeeting rows.

Used by webhook, link-attach, and markdown-upload ingestion paths.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from integration.models import FirefliesMeeting


def save_meeting_from_parsed_data(
    meeting: "FirefliesMeeting",
    parsed: dict,
) -> "FirefliesMeeting":
    """
    Apply FirefliesService.parse_transcript_data() output to a meeting instance.

    Does not call save() — callers control persistence and side effects
    (participant indexing, intake routing, etc.).
    """
    from user.models import User

    meeting.title = parsed.get("title")
    meeting.meeting_date = parsed.get("meeting_date")
    meeting.meeting_url = parsed.get("meeting_url")
    meeting.duration_minutes = parsed.get("duration_minutes")
    meeting.transcript_text = parsed.get("transcript_text")
    meeting.transcript_json = parsed.get("transcript_json")
    meeting.summary = parsed.get("summary")
    meeting.action_items = parsed.get("action_items")
    meeting.questions = parsed.get("questions")
    meeting.topics = parsed.get("topics")
    meeting.participants = parsed.get("participants")
    meeting.organizer_email = parsed.get("organizer_email")
    meeting.recording_url = parsed.get("recording_url")

    organizer_email = meeting.organizer_email
    if organizer_email:
        recorded_by = User.objects.filter(
            email__iexact=organizer_email,
            is_active=True,
        ).first()
        if recorded_by:
            meeting.recorded_by = recorded_by

    return meeting


def upsert_meeting_from_parsed_data(
    fireflies_id: str,
    parsed: dict,
    *,
    ingestion_source: str = "link_attach",
) -> tuple["FirefliesMeeting", bool]:
    """
    Create or update a FirefliesMeeting from parsed transcript data.

    Context-injection paths (link attach, markdown) use this instead of the
    webhook intake pipeline. New rows are created with ``status=processed`` so
    intake badges and action-item extraction are not triggered.
    """
    from integration.models import FirefliesMeeting

    meeting, created = FirefliesMeeting.objects.get_or_create(
        fireflies_id=fireflies_id,
        defaults={
            "event_type": "transcription_completed",
            "ingestion_source": ingestion_source,
            "status": "processed",
            "processing_status": "pending",
        },
    )
    save_meeting_from_parsed_data(meeting, parsed)
    meeting.ingestion_source = ingestion_source
    if created:
        meeting.status = "processed"
    meeting.save()
    return meeting, created
