"""
Participant matching for Fireflies meetings.

Matches names from Fireflies speech-to-text transcripts to Scout users using:
1. ParticipantAlias table (known transcription errors)
2. Exact first-name match
3. Fuzzy word-overlap matching
"""

import difflib
import logging
from typing import Optional

from django.db.models import Q

logger = logging.getLogger(__name__)


class FirefliesParticipantMatcher:
    """
    Matches transcript participant names to Scout/HRM user accounts.

    Fireflies speech-to-text frequently mis-transcribes names:
    "Yemen" -> Yeamin, "Timmy" -> Temi, "Severe"/"Sabir" -> Sabbir.
    """

    FUZZY_THRESHOLD = 0.6

    @classmethod
    def match_participant(cls, name: str) -> Optional["user.User"]:
        """
        Match a participant name to a Scout user.

        Returns the matched User or None if no match found.
        Unmatched participants => badge goes to meeting organizer (recorded_by).
        """
        from integration.models import ParticipantAlias
        from user.models import User

        if not name or not name.strip():
            return None

        name = name.strip()

        alias = (
            ParticipantAlias.objects.filter(alias__iexact=name)
            .select_related("user")
            .first()
        )
        if alias:
            logger.debug("Participant match via alias: %s -> %s", name, alias.user)
            return alias.user

        user = cls._match_by_first_name(name)
        if user:
            logger.debug("Participant match via first name: %s -> %s", name, user)
            return user

        user = cls._match_by_fuzzy(name)
        if user:
            logger.debug("Participant match via fuzzy: %s -> %s", name, user)
            return user

        logger.debug("No participant match for: %s", name)
        return None

    @classmethod
    def _match_by_first_name(cls, name: str) -> Optional["user.User"]:
        from user.models import User

        first_name = name.split()[0].strip()
        return User.objects.filter(
            name__istartswith=first_name,
            is_active=True,
        ).first()

    @classmethod
    def _match_by_fuzzy(cls, name: str) -> Optional["user.User"]:
        from user.models import User

        name_lower = name.lower()
        users = User.objects.filter(is_active=True).only("id", "name")

        best_score = 0.0
        best_user = None

        for user in users:
            full_name = (user.name or "").strip().lower()
            if not full_name:
                continue
            score = difflib.SequenceMatcher(None, name_lower, full_name).ratio()
            if score > best_score:
                best_score = score
                best_user = user

        if best_score >= cls.FUZZY_THRESHOLD:
            return best_user
        return None