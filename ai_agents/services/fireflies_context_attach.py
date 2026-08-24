"""
Attach Fireflies meetings to Scout objects (Phase 1 link flow).
"""

from __future__ import annotations

from dataclasses import dataclass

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


class MeetingIdentifierError(ValueError):
    """Raised when the request does not include a valid meeting identifier."""


class MeetingUrlNotSupportedError(ValueError):
    """Raised when only meeting_url is provided (no verified parser in Phase 1)."""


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
    ) -> AttachLinkResult:
        resolve_target_object(app_label, content_type, object_id)
        target_ct = resolve_target_content_type(app_label, content_type)

        meeting, meeting_created = cls._resolve_meeting(
            meeting_db_id=meeting_db_id,
            fireflies_id=fireflies_id,
            meeting_url=meeting_url,
        )

        injection, injection_created = FirefliesContextInjection.objects.get_or_create(
            meeting=meeting,
            content_type=target_ct,
            object_id=object_id,
            defaults={
                "status": FirefliesContextInjectionStatus.PENDING,
                "initiation_source": FirefliesContextInitiationSource.LINK,
                "initiated_by": user,
            },
        )

        from integration.tasks import index_fireflies_participants_task

        index_fireflies_participants_task.delay(meeting.id)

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
            raise MeetingUrlNotSupportedError(
                "meeting_url resolution is not supported in Phase 1. "
                "Pass meeting_db_id or fireflies_id instead."
            )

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
