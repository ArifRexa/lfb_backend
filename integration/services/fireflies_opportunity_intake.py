"""A9 — Fireflies new-prospect detection for opportunity intake offer."""

from __future__ import annotations

import logging

from integration.services.fireflies_matching import MatchTier, classify_meeting
from user.constants import UserRoleChoices
from user.models import User

logger = logging.getLogger(__name__)


def meeting_suggests_new_opportunity(meeting) -> bool:
    """
    True when the meeting has no project and no HIGH/POSSIBLE client match
    — new-prospect intake path.
    """
    if getattr(meeting, "project_id", None):
        return False

    for client in User.objects.filter(role=UserRoleChoices.CLIENT, is_active=True).iterator(
        chunk_size=200
    ):
        if classify_meeting(meeting, client).tier in (MatchTier.HIGH, MatchTier.POSSIBLE):
            return False
    return True


def enrich_intake_badge_for_prospect(meeting, badge) -> None:
    """Append prospect hint to intake badge description (no auto-create)."""
    if not meeting_suggests_new_opportunity(meeting):
        return
    note = (
        " No matching client/project detected — consider creating a new Opportunity "
        "from this meeting via Bravo."
    )
    if note.strip() not in (badge.description or ""):
        badge.description = (badge.description or "") + note
        badge.save(update_fields=["description", "updated_at"])
        logger.info("Meeting %s flagged for new-prospect opportunity intake", meeting.id)
