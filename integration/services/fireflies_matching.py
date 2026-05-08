"""
Match Fireflies meetings to clients so proposals can pull the right transcripts.

Three confidence tiers (per the demo spec):
  HIGH      — a meeting participant's email or name matches a known client contact.
  POSSIBLE  — the client name / company appears in the transcript body.
  NO_MATCH  — neither. Not surfaced unless explicitly requested.

This module does not touch the Fireflies API — it matches against
FirefliesMeeting rows that are already in our DB (populated by the existing
webhook + Celery pipeline).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import Iterable

from django.db.models import Q, QuerySet
from django.utils import timezone

from integration.models.fireflies import FirefliesMeeting
from user.models import User


class MatchTier(str, Enum):
    HIGH = "high"
    POSSIBLE = "possible"
    NO_MATCH = "no_match"


@dataclass
class TranscriptMatch:
    meeting: FirefliesMeeting
    tier: MatchTier
    reasons: list[str]

    def to_dict(self) -> dict:
        participants = self.meeting.participants or []
        return {
            "fireflies_id": self.meeting.fireflies_id,
            "meeting_db_id": self.meeting.pk,
            "title": self.meeting.title,
            "meeting_date": self.meeting.meeting_date.isoformat()
            if self.meeting.meeting_date
            else None,
            "duration_minutes": self.meeting.duration_minutes,
            "organizer_email": self.meeting.organizer_email,
            "participants": participants,
            "match_tier": self.tier.value,
            "match_reasons": self.reasons,
            "summary_preview": (self.meeting.summary or "")[:300],
        }


def _recent_meetings_qs(days: int = 30, limit: int = 50) -> QuerySet:
    cutoff = timezone.now() - timedelta(days=max(1, days))
    return (
        FirefliesMeeting.objects.filter(meeting_date__gte=cutoff)
        .order_by("-meeting_date")[: max(1, min(limit, 200))]
    )


def _client_emails(client: User) -> set[str]:
    """All emails we consider as belonging to this client."""
    emails = {(client.email or "").lower()}
    # Users often have a `company_email` or similar on some deployments —
    # opportunistically include any lowercase email-like attr.
    for attr in ("company_email", "secondary_email"):
        value = getattr(client, attr, None)
        if isinstance(value, str) and "@" in value:
            emails.add(value.lower())
    emails.discard("")
    return emails


def _client_name_variants(client: User) -> list[str]:
    """Name fragments to search for in transcript bodies."""
    fragments: list[str] = []
    for attr in ("name", "company_name", "business_name"):
        value = getattr(client, attr, None)
        if isinstance(value, str) and len(value) >= 3:
            fragments.append(value.strip().lower())
    # split the name into parts for sub-match (first name / last name)
    if getattr(client, "name", None):
        for part in str(client.name).split():
            if len(part) >= 3:
                fragments.append(part.lower())
    # de-dup but preserve order
    seen: set[str] = set()
    unique: list[str] = []
    for frag in fragments:
        if frag and frag not in seen:
            seen.add(frag)
            unique.append(frag)
    return unique


def _participant_match(meeting: FirefliesMeeting, client: User) -> tuple[bool, list[str]]:
    """HIGH-tier check — participant email/name matches the client."""
    participants = meeting.participants or []
    emails = _client_emails(client)
    name_frags = _client_name_variants(client)
    reasons: list[str] = []

    for participant in participants:
        if not isinstance(participant, dict):
            continue
        p_email = (participant.get("email") or "").lower()
        p_name = (participant.get("name") or "").lower()
        if p_email and p_email in emails:
            reasons.append(f"participant email match: {p_email}")
        if p_name:
            for frag in name_frags:
                if frag in p_name:
                    reasons.append(f"participant name match: '{frag}' in '{p_name}'")
                    break

    organizer = (meeting.organizer_email or "").lower()
    if organizer and organizer in emails:
        reasons.append(f"organizer email match: {organizer}")

    return bool(reasons), reasons


def _body_mention_match(
    meeting: FirefliesMeeting, client: User
) -> tuple[bool, list[str]]:
    """POSSIBLE-tier check — client/company name appears in transcript body or title."""
    name_frags = _client_name_variants(client)
    if not name_frags:
        return False, []

    title = (meeting.title or "").lower()
    summary = (meeting.summary or "").lower()
    body = (meeting.transcript_text or "").lower()
    reasons: list[str] = []
    for frag in name_frags:
        if frag in title:
            reasons.append(f"'{frag}' in title")
        elif frag in summary:
            reasons.append(f"'{frag}' in summary")
        elif frag in body:
            reasons.append(f"'{frag}' in transcript body")
    return bool(reasons), reasons


def classify_meeting(meeting: FirefliesMeeting, client: User) -> TranscriptMatch:
    """Return the highest applicable tier for one meeting ↔ client pair."""
    hit, reasons = _participant_match(meeting, client)
    if hit:
        return TranscriptMatch(meeting, MatchTier.HIGH, reasons)
    hit, reasons = _body_mention_match(meeting, client)
    if hit:
        return TranscriptMatch(meeting, MatchTier.POSSIBLE, reasons)
    return TranscriptMatch(meeting, MatchTier.NO_MATCH, [])


def match_recent_meetings_for_client(
    client: User,
    days: int = 30,
    limit: int = 50,
    include_no_match: bool = False,
) -> list[TranscriptMatch]:
    """Classify recent meetings; omit NO_MATCH unless explicitly asked.

    The demo spec: "(1) High confidence — participant name matches a known
    client contact. (2) Possible — client/company name appears in transcript
    body. (3) No match — shown only if Michael requests."
    """
    meetings = list(_recent_meetings_qs(days=days, limit=limit))
    classified = [classify_meeting(m, client) for m in meetings]
    if include_no_match:
        return classified
    return [m for m in classified if m.tier != MatchTier.NO_MATCH]


def unmatched_recent_meetings(days: int = 30, limit: int = 50) -> Iterable[FirefliesMeeting]:
    """Recent meetings with no linked project/proposal — useful for the
    'check the third one' flow where a transcript with a generic title has
    no obvious participant match."""
    return _recent_meetings_qs(days=days, limit=limit).filter(
        Q(linked_project__isnull=True) & Q(proposals__isnull=True)
    ).distinct()
