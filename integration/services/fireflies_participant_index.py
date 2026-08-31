"""
Persist Fireflies meeting participant → Scout entity matches for proactive suggestions.

Phase 1 scope: email-exact and existing name matchers only (no company or transcript search).
"""

from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass
from typing import Iterable

from django.db.models import Q

from integration.models import (
    FirefliesMeeting,
    FirefliesMeetingParticipantIndex,
    MatchedEntityType,
    ParticipantMatchMethod,
)
from integration.services.fireflies_matching import _client_name_variants
from integration.services.fireflies_participant_matching import FirefliesParticipantMatcher
from user.constants import UserRoleChoices

logger = logging.getLogger(__name__)

_METHOD_PRIORITY = {
    ParticipantMatchMethod.EMAIL_EXACT: 0,
    ParticipantMatchMethod.ALIAS: 1,
    ParticipantMatchMethod.FIRST_NAME: 2,
    ParticipantMatchMethod.NAME_FRAGMENT: 3,
    ParticipantMatchMethod.FUZZY: 4,
}


@dataclass(frozen=True)
class _EntityMatch:
    entity_type: str
    entity_id: int
    match_method: str
    confidence: float


class FirefliesParticipantIndexService:
    """Index meeting participants against staff, client, and vendor entities."""

    @classmethod
    def index_meeting(cls, meeting_id: int) -> int:
        """
        Idempotently upsert participant index rows for a meeting.

        Returns the number of index rows written (create or update).
        """
        try:
            meeting = FirefliesMeeting.objects.get(pk=meeting_id)
        except FirefliesMeeting.DoesNotExist:
            logger.warning("Participant index skipped: meeting %s not found", meeting_id)
            return 0

        written = 0
        for participant in cls._iter_participants(meeting):
            name = (participant.get("name") or "").strip()
            email = (participant.get("email") or "").strip()
            participant_key = cls._participant_key(email, name)
            if not participant_key:
                continue

            matches = cls._find_matches(name, email)
            for match in matches:
                _, _created = FirefliesMeetingParticipantIndex.objects.update_or_create(
                    meeting=meeting,
                    participant_key=participant_key,
                    matched_entity_type=match.entity_type,
                    matched_entity_id=match.entity_id,
                    defaults={
                        "participant_name": name,
                        "participant_email": email,
                        "match_method": match.match_method,
                        "confidence": match.confidence,
                        "meeting_date": meeting.meeting_date,
                    },
                )
                written += 1

        logger.info(
            "Participant index for meeting %s: %s row(s) written",
            meeting_id,
            written,
        )
        return written

    @classmethod
    def _participant_key(cls, email: str, name: str) -> str | None:
        if email:
            return email.lower()
        if name:
            return name.lower()
        return None

    @classmethod
    def _iter_participants(cls, meeting: FirefliesMeeting) -> Iterable[dict]:
        """Yield participant dicts plus organizer email when not already listed."""
        seen_keys: set[str] = set()
        for raw in meeting.participants or []:
            if not isinstance(raw, dict):
                continue
            name = (raw.get("name") or "").strip()
            email = (raw.get("email") or "").strip()
            key = cls._participant_key(email, name)
            if key:
                seen_keys.add(key)
            yield raw

        organizer_email = (meeting.organizer_email or "").strip()
        if organizer_email:
            org_key = organizer_email.lower()
            if org_key not in seen_keys:
                yield {"name": "", "email": organizer_email}

    @classmethod
    def _find_matches(cls, name: str, email: str) -> list[_EntityMatch]:
        by_entity: dict[tuple[str, int], _EntityMatch] = {}

        def _add(match: _EntityMatch) -> None:
            key = (match.entity_type, match.entity_id)
            existing = by_entity.get(key)
            if existing is None or _METHOD_PRIORITY[match.match_method] < _METHOD_PRIORITY[
                existing.match_method
            ]:
                by_entity[key] = match

        if email:
            for match in cls._email_matches(email):
                _add(match)

        if name:
            for match in cls._name_matches(name):
                _add(match)

        return list(by_entity.values())

    @classmethod
    def _email_matches(cls, email: str) -> list[_EntityMatch]:
        from client.models import ClientMembership, ClientProfile
        from purchase_order.models import Vendor
        from user.models import User

        normalized = email.strip().lower()
        if not normalized or "@" not in normalized:
            return []

        matches: list[_EntityMatch] = []

        for user in User.objects.filter(email__iexact=normalized, is_active=True):
            if user.role == UserRoleChoices.CLIENT:
                matches.append(
                    _EntityMatch(
                        MatchedEntityType.CLIENT_USER,
                        user.id,
                        ParticipantMatchMethod.EMAIL_EXACT,
                        1.0,
                    )
                )
            else:
                matches.append(
                    _EntityMatch(
                        MatchedEntityType.USER,
                        user.id,
                        ParticipantMatchMethod.EMAIL_EXACT,
                        1.0,
                    )
                )

        for profile in ClientProfile.objects.filter(email__iexact=normalized):
            matches.append(
                _EntityMatch(
                    MatchedEntityType.CLIENT_PROFILE,
                    profile.id,
                    ParticipantMatchMethod.EMAIL_EXACT,
                    1.0,
                )
            )

        for membership in ClientMembership.objects.filter(
            user__email__iexact=normalized,
            user__is_active=True,
        ).select_related("user"):
            matches.append(
                _EntityMatch(
                    MatchedEntityType.CLIENT_USER,
                    membership.user_id,
                    ParticipantMatchMethod.EMAIL_EXACT,
                    1.0,
                )
            )

        for vendor in Vendor.objects.filter(
            Q(email__iexact=normalized) | Q(primary_contact_email__iexact=normalized)
        ):
            matches.append(
                _EntityMatch(
                    MatchedEntityType.VENDOR,
                    vendor.id,
                    ParticipantMatchMethod.EMAIL_EXACT,
                    1.0,
                )
            )

        return matches

    @classmethod
    def _name_matches(cls, name: str) -> list[_EntityMatch]:
        from user.models import User

        matches: list[_EntityMatch] = []
        staff_match = cls._staff_name_match(name)
        if staff_match:
            matches.append(staff_match)

        participant_name_lower = name.lower()
        for client in User.objects.filter(role=UserRoleChoices.CLIENT, is_active=True):
            for fragment in _client_name_variants(client):
                if fragment in participant_name_lower:
                    matches.append(
                        _EntityMatch(
                            MatchedEntityType.CLIENT_USER,
                            client.id,
                            ParticipantMatchMethod.NAME_FRAGMENT,
                            1.0,
                        )
                    )
                    break

        return matches

    @classmethod
    def _staff_name_match(cls, name: str) -> _EntityMatch | None:
        from integration.models import ParticipantAlias
        from user.models import User

        if not name or not name.strip():
            return None

        cleaned = name.strip()

        alias = (
            ParticipantAlias.objects.filter(alias__iexact=cleaned)
            .select_related("user")
            .first()
        )
        if alias:
            entity_type = (
                MatchedEntityType.CLIENT_USER
                if alias.user.role == UserRoleChoices.CLIENT
                else MatchedEntityType.USER
            )
            return _EntityMatch(
                entity_type,
                alias.user.id,
                ParticipantMatchMethod.ALIAS,
                1.0,
            )

        first_name = cleaned.split()[0].strip()
        if first_name:
            staff_candidates = list(
                User.objects.filter(
                    name__istartswith=first_name,
                    is_active=True,
                ).exclude(role=UserRoleChoices.CLIENT)
            )
            if len(staff_candidates) == 1:
                return _EntityMatch(
                    MatchedEntityType.USER,
                    staff_candidates[0].id,
                    ParticipantMatchMethod.FIRST_NAME,
                    1.0,
                )

        return cls._fuzzy_staff_match_unique(cleaned)

    @classmethod
    def _fuzzy_staff_match_unique(cls, name: str) -> _EntityMatch | None:
        from user.models import User

        name_lower = name.lower()
        best_score = 0.0
        best_user_ids: list[int] = []

        for user in User.objects.filter(is_active=True).exclude(
            role=UserRoleChoices.CLIENT
        ).only("id", "name"):
            full_name = (user.name or "").strip().lower()
            if not full_name:
                continue
            score = difflib.SequenceMatcher(None, name_lower, full_name).ratio()
            if score > best_score:
                best_score = score
                best_user_ids = [user.id]
            elif score == best_score and score > 0:
                best_user_ids.append(user.id)

        if (
            best_user_ids
            and len(best_user_ids) == 1
            and best_score >= FirefliesParticipantMatcher.FUZZY_THRESHOLD
        ):
            return _EntityMatch(
                MatchedEntityType.USER,
                best_user_ids[0],
                ParticipantMatchMethod.FUZZY,
                best_score,
            )
        return None
