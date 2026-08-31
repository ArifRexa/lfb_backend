"""
Proactive Fireflies meeting suggestions for Scout objects (Phase 1).

Entity lookup via participant index overlap only — not Phase 2 matching.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from ai_agents.services.fireflies_context_entities import (
    EntityRef,
    collect_related_entity_refs,
    resolve_target_content_type,
    resolve_target_object,
)
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextSuggestionDismissal,
    FirefliesMeetingParticipantIndex,
)


@dataclass
class FirefliesContextSuggestion:
    has_suggestion: bool
    meeting_db_id: int | None = None
    fireflies_id: str | None = None
    title: str | None = None
    meeting_date: str | None = None
    matched_participant_name: str | None = None
    matched_participant_email: str | None = None

    def to_dict(self) -> dict:
        if not self.has_suggestion:
            return {"has_suggestion": False}
        return {
            "has_suggestion": True,
            "meeting_db_id": self.meeting_db_id,
            "fireflies_id": self.fireflies_id,
            "title": self.title,
            "meeting_date": self.meeting_date,
            "matched_participant_name": self.matched_participant_name,
            "matched_participant_email": self.matched_participant_email,
        }


class FirefliesContextSuggestionService:
    """Find at most one proactive meeting suggestion for a Scout object."""

    WINDOW_HOURS = 48

    @classmethod
    def get_suggestion(
        cls,
        *,
        user,
        app_label: str,
        content_type: str,
        object_id: int,
    ) -> FirefliesContextSuggestion:
        target = resolve_target_object(app_label, content_type, object_id)
        target_ct = resolve_target_content_type(app_label, content_type)
        entity_refs = collect_related_entity_refs(target)

        if not entity_refs:
            return FirefliesContextSuggestion(has_suggestion=False)

        excluded_meeting_ids = cls._excluded_meeting_ids(
            user=user,
            target_ct=target_ct,
            object_id=object_id,
        )
        overlap_q = cls._overlap_query(entity_refs)
        if overlap_q is None:
            return FirefliesContextSuggestion(has_suggestion=False)

        cutoff = timezone.now() - timedelta(hours=cls.WINDOW_HOURS)
        candidates = (
            FirefliesMeetingParticipantIndex.objects.filter(overlap_q)
            .exclude(meeting_id__in=excluded_meeting_ids)
            .select_related("meeting")
            .annotate(
                effective_date=Coalesce("meeting_date", "meeting__created_at"),
            )
            .filter(effective_date__gte=cutoff)
            .order_by("-effective_date", "-id")
        )

        seen_meetings: set[int] = set()
        for entry in candidates:
            if entry.meeting_id in seen_meetings:
                continue
            seen_meetings.add(entry.meeting_id)
            meeting = entry.meeting
            meeting_date = entry.effective_date
            return FirefliesContextSuggestion(
                has_suggestion=True,
                meeting_db_id=meeting.id,
                fireflies_id=meeting.fireflies_id,
                title=meeting.title,
                meeting_date=meeting_date.isoformat() if meeting_date else None,
                matched_participant_name=entry.participant_name or None,
                matched_participant_email=entry.participant_email or None,
            )

        return FirefliesContextSuggestion(has_suggestion=False)

    @classmethod
    def _excluded_meeting_ids(cls, *, user, target_ct: ContentType, object_id: int) -> set[int]:
        injected = set(
            FirefliesContextInjection.objects.filter(
                content_type=target_ct,
                object_id=object_id,
            ).values_list("meeting_id", flat=True)
        )
        dismissed = set(
            FirefliesContextSuggestionDismissal.objects.filter(
                user=user,
                content_type=target_ct,
                object_id=object_id,
            ).values_list("meeting_id", flat=True)
        )
        return injected | dismissed

    @classmethod
    def _overlap_query(cls, entity_refs: set[EntityRef]) -> Q | None:
        overlap = Q()
        has_clause = False

        entity_pairs = {
            (ref.entity_type, ref.entity_id)
            for ref in entity_refs
            if ref.kind == "entity"
        }
        for entity_type, entity_id in entity_pairs:
            overlap |= Q(
                matched_entity_type=entity_type,
                matched_entity_id=entity_id,
            )
            has_clause = True

        for ref in entity_refs:
            if ref.kind == "email" and ref.email:
                overlap |= Q(participant_email__iexact=ref.email)
                has_clause = True

        return overlap if has_clause else None
