"""
Upload Markdown transcripts as Fireflies context for Scout objects (Phase 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from django.utils import timezone

from ai_agents.services.fireflies_context_attach import AttachLinkResult
from ai_agents.services.fireflies_context_entities import (
    resolve_target_content_type,
    resolve_target_object,
)
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from integration.services.fireflies_markdown_ingest import (
    MarkdownIngestError,
    parse_markdown_transcript,
)


class FirefliesContextMarkdownUploadService:
    """Create a synthetic FirefliesMeeting from markdown and attach an injection."""

    @classmethod
    def upload_markdown(
        cls,
        *,
        user,
        app_label: str,
        content_type: str,
        object_id: int,
        file_bytes: bytes,
        title: str | None = None,
        meeting_date: datetime | None = None,
        auto_extract: bool = True,
    ) -> AttachLinkResult:
        resolve_target_object(app_label, content_type, object_id)
        target_ct = resolve_target_content_type(app_label, content_type)

        parsed = parse_markdown_transcript(file_bytes, title=title)
        when = meeting_date or timezone.now()
        fireflies_id = f"md-{uuid4()}"

        meeting = FirefliesMeeting.objects.create(
            fireflies_id=fireflies_id,
            event_type="transcription_completed",
            ingestion_source="markdown_upload",
            title=parsed.title,
            meeting_date=when,
            transcript_text=parsed.text,
            participants=[],
            recorded_by=user,
            status="processed",
            processing_status="pending",
        )

        injection, created = FirefliesContextInjection.objects.get_or_create(
            meeting=meeting,
            content_type=target_ct,
            object_id=object_id,
            defaults={
                "status": FirefliesContextInjectionStatus.PENDING,
                "initiation_source": FirefliesContextInitiationSource.MARKDOWN,
                "initiated_by": user,
            },
        )

        from integration.tasks import index_fireflies_participants_task

        index_fireflies_participants_task.delay(meeting.id)

        if auto_extract:
            from integration.tasks import extract_fireflies_context_injection_task

            extract_fireflies_context_injection_task.delay(injection.id)

        return AttachLinkResult(
            meeting_db_id=meeting.id,
            fireflies_id=meeting.fireflies_id,
            injection_id=injection.id,
            title=meeting.title,
            meeting_date=meeting.meeting_date.isoformat()
            if meeting.meeting_date
            else None,
            created=created,
        )


__all__ = [
    "FirefliesContextMarkdownUploadService",
    "MarkdownIngestError",
]
