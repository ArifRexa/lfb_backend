"""
Attach Fireflies meetings to Scout objects (link / proactive flows).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from ai_agents.services.fireflies_context_entities import (
    TargetObjectNotFoundError,
    UnsupportedTargetError,
    resolve_target_content_type,
    resolve_target_object,
)
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesContextSuggestionDismissal,
    FirefliesMeeting,
)
from integration.services.fireflies_meeting_persistence import (
    upsert_meeting_from_parsed_data,
)
from integration.services.fireflies_service import FirefliesService

FIREFLIES_URL_ID_PATTERN = re.compile(
    r"(?:view|transcript|meetings?)/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)


class MeetingIdentifierError(ValueError):
    """Raised when the request does not include a valid meeting identifier."""


class MeetingUrlNotSupportedError(ValueError):
    """Raised when meeting_url cannot be parsed to a Fireflies ID."""


class MeetingNotFoundError(LookupError):
    """Raised when a meeting cannot be found locally or via the Fireflies API."""


@dataclass
class AttachLinkResult:
    meeting_db_id: int
    fireflies_id: str
    injection_id: int
    title: str | None
    meeting_date: str | None
    created: bool

    def to_dict(self) -> dict:
        return {
            "meeting_db_id": self.meeting_db_id,
            "fireflies_id": self.fireflies_id,
            "injection_id": self.injection_id,
            "title": self.title,
            "meeting_date": self.meeting_date,
            "created": self.created,
        }


@dataclass
class DismissResult:
    dismissal_id: int
    created: bool

    def to_dict(self) -> dict:
        return {
            "dismissal_id": self.dismissal_id,
            "created": self.created,
        }


class FirefliesContextAttachService:
    """Resolve meetings and create context injection records."""

    @classmethod
    def attach_link(
        cls,
        *,
        user,
        app_label: str,
        content_type: str,
        object_id: int,
        meeting_db_id: int | None = None,
        fireflies_id: str | None = None,
        meeting_url: str | None = None,
        from_proactive: bool = False,
        auto_extract: bool = True,
    ) -> AttachLinkResult:
        resolve_target_object(app_label, content_type, object_id)
        target_ct = resolve_target_content_type(app_label, content_type)

        meeting, meeting_created = cls._resolve_meeting(
            meeting_db_id=meeting_db_id,
            fireflies_id=fireflies_id,
            meeting_url=meeting_url,
        )

        initiation = (
            FirefliesContextInitiationSource.PROACTIVE
            if from_proactive
            else FirefliesContextInitiationSource.LINK
        )

        injection, injection_created = FirefliesContextInjection.objects.get_or_create(
            meeting=meeting,
            content_type=target_ct,
            object_id=object_id,
            defaults={
                "status": FirefliesContextInjectionStatus.PENDING,
                "initiation_source": initiation,
                "initiated_by": user,
            },
        )

        if not injection_created:
            update_fields = []
            if from_proactive:
                injection.initiation_source = FirefliesContextInitiationSource.PROACTIVE
                update_fields.append("initiation_source")
            if not injection.initiated_by_id:
                injection.initiated_by = user
                update_fields.append("initiated_by")
            if update_fields:
                update_fields.append("updated_at")
                injection.save(update_fields=update_fields)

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
            created=injection_created or meeting_created,
        )

    @classmethod
    def dismiss_suggestion(
        cls,
        *,
        user,
        app_label: str,
        content_type: str,
        object_id: int,
        meeting_db_id: int,
    ) -> DismissResult:
        resolve_target_object(app_label, content_type, object_id)
        target_ct = resolve_target_content_type(app_label, content_type)

        try:
            meeting = FirefliesMeeting.objects.get(pk=meeting_db_id)
        except FirefliesMeeting.DoesNotExist as exc:
            raise MeetingNotFoundError(
                f"FirefliesMeeting with id={meeting_db_id} does not exist"
            ) from exc

        dismissal, created = FirefliesContextSuggestionDismissal.objects.get_or_create(
            user=user,
            meeting=meeting,
            content_type=target_ct,
            object_id=object_id,
        )
        return DismissResult(dismissal_id=dismissal.id, created=created)

    @classmethod
    def parse_fireflies_id_from_url(cls, url: str) -> str | None:
        """Extract Fireflies meeting ID from a share/view URL."""
        normalized = (url or "").strip()
        if not normalized:
            return None

        path = urlparse(normalized).path.strip("/")
        if path:
            segment = path.split("/")[-1]
            if segment and segment not in ("view", "transcript", "meetings"):
                if "::" in segment:
                    candidate = segment.rsplit("::", 1)[-1].strip()
                    if candidate:
                        return candidate
                return segment

        match = FIREFLIES_URL_ID_PATTERN.search(normalized)
        if match:
            return match.group(1)
        return None

    @classmethod
    def _resolve_meeting(
        cls,
        *,
        meeting_db_id: int | None,
        fireflies_id: str | None,
        meeting_url: str | None,
    ) -> tuple[FirefliesMeeting, bool]:
        normalized_ff_id = (fireflies_id or "").strip()
        normalized_url = (meeting_url or "").strip()

        if meeting_db_id:
            if normalized_ff_id or normalized_url:
                raise MeetingIdentifierError(
                    "Provide only one of meeting_db_id, fireflies_id, or meeting_url."
                )
            try:
                return FirefliesMeeting.objects.get(pk=meeting_db_id), False
            except FirefliesMeeting.DoesNotExist as exc:
                raise MeetingNotFoundError(
                    f"FirefliesMeeting with id={meeting_db_id} does not exist"
                ) from exc

        if normalized_ff_id:
            meeting = FirefliesMeeting.objects.filter(
                fireflies_id=normalized_ff_id,
            ).first()
            if meeting:
                return meeting, False
            return cls._fetch_and_upsert_meeting(normalized_ff_id)

        if normalized_url:
            parsed_id = cls.parse_fireflies_id_from_url(normalized_url)
            if not parsed_id:
                raise MeetingUrlNotSupportedError(
                    "Could not parse fireflies_id from meeting_url."
                )
            meeting = FirefliesMeeting.objects.filter(fireflies_id=parsed_id).first()
            if meeting:
                return meeting, False
            meeting, created = cls._fetch_and_upsert_meeting(parsed_id)
            if meeting.meeting_url != normalized_url:
                meeting.meeting_url = normalized_url
                meeting.save(update_fields=["meeting_url", "updated_at"])
            return meeting, created

        raise MeetingIdentifierError(
            "Provide one of meeting_db_id, fireflies_id, or meeting_url."
        )

    @classmethod
    def _fetch_and_upsert_meeting(cls, fireflies_id: str) -> tuple[FirefliesMeeting, bool]:
        raw = FirefliesService.fetch_transcript(fireflies_id)
        if not raw:
            raise MeetingNotFoundError(
                f"Could not fetch transcript for fireflies_id={fireflies_id}"
            )
        parsed = FirefliesService.parse_transcript_data(raw)
        return upsert_meeting_from_parsed_data(
            fireflies_id,
            parsed,
            ingestion_source="link_attach",
        )
