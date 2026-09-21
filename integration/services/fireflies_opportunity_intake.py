"""A9 — Fireflies new-prospect detection and structured opportunity offer."""

from __future__ import annotations

import logging
from typing import Any

from integration.services.fireflies_matching import MatchTier, classify_meeting
from project.services.opportunity_intake import create_opportunity_from_intake
from user.constants import UserRoleChoices
from user.models import User

logger = logging.getLogger(__name__)

PROSPECT_OFFER_RULE_KEY = "fireflies_prospect_opportunity_offer"
PROSPECT_NOTE = "New prospect detected"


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


def build_prospect_opportunity_offer(meeting) -> dict[str, Any]:
    """Structured offer payload for UI / badge resolution."""
    title = meeting.title or "New prospect opportunity"
    summary = (meeting.summary or "").strip()[:2000]
    return {
        "offer_type": "create_opportunity_from_meeting",
        "meeting_id": meeting.id,
        "suggested_title": title,
        "suggested_scope_summary": summary or "Discovered on Fireflies call — review transcript.",
        "suggested_source": "fireflies_prospect",
        "follow_up_questions": [
            {
                "key": "client_relationship",
                "question": "Is this a new client or an existing Scout client?",
            },
            {
                "key": "timeline",
                "question": "Rush or standard timeline? Any hard deadline?",
            },
            {
                "key": "scope_size",
                "question": "Rough scope size for this opportunity?",
            },
        ],
        "accept_endpoint": f"/api/v1/integration/fireflies/meetings/{meeting.id}/prospect-opportunity/",
    }


def _prospect_offer_badge_exists(meeting) -> bool:
    from django.contrib.contenttypes.models import ContentType

    from ai_agents.models import ActionItemBadge

    ct = ContentType.objects.get_for_model(meeting)
    return ActionItemBadge.objects.filter(
        rule_key=PROSPECT_OFFER_RULE_KEY,
        content_type=ct,
        object_id=meeting.pk,
        resolved_at__isnull=True,
    ).exists()


def enrich_intake_badge_for_prospect(meeting, badge) -> None:
    """
    Attach structured new-prospect opportunity offer (A9).

    Keeps the intake badge on ``fireflies_intake``; adds a separate offer badge
    with actions so normal client-assignment intake still works.
    """
    if not meeting_suggests_new_opportunity(meeting):
        return
    if _prospect_offer_badge_exists(meeting):
        return

    offer = build_prospect_opportunity_offer(meeting)
    if PROSPECT_NOTE not in (badge.description or ""):
        badge.description = (
            f"{badge.description or ''}\n\n"
            f"{PROSPECT_NOTE} — no matching client/project. "
            f"Suggested opportunity: «{offer['suggested_title']}». "
            "Use «Create opportunity from meeting» on the linked offer badge."
        ).strip()
        badge.save(update_fields=["description", "updated_at"])

    from ai_agents.models import ActionItemBadge

    ActionItemBadge.objects.create(
        badge_type="bravo",
        description=(
            f"{PROSPECT_NOTE} — offer to create opportunity from "
            f"«{offer['suggested_title']}»."
        ),
        rule_key=PROSPECT_OFFER_RULE_KEY,
        content_type=badge.content_type,
        object_id=meeting.pk,
        owner=badge.owner,
        source="fireflies",
        source_meeting=meeting,
        title=f"Prospect opportunity: {offer['suggested_title'][:80]}",
        action_status="pending",
        priority="medium",
        confidence=1.0,
        resolution_data={"prospect_opportunity_offer": offer},
        suggested_action="Create opportunity from this meeting transcript",
        suggested_tool="create_opportunity_from_fireflies_prospect",
    )
    logger.info(
        "Meeting %s flagged with structured prospect opportunity offer (intake badge %s)",
        meeting.id,
        badge.id,
    )


def accept_prospect_opportunity_offer(
    meeting,
    *,
    client_id: int,
    title: str | None = None,
    intake_answers: dict | None = None,
    scope_summary: str | None = None,
) -> dict[str, Any]:
    """Create Opportunity from a prospect meeting offer (HTTP or badge handler)."""
    if not meeting_suggests_new_opportunity(meeting):
        return {"success": False, "error": "Meeting is not eligible for prospect opportunity offer"}
    offer = build_prospect_opportunity_offer(meeting)
    payload = {
        "client_id": client_id,
        "title": (title or offer["suggested_title"]).strip(),
        "scope_summary": scope_summary or offer["suggested_scope_summary"],
        "source": offer["suggested_source"],
        "context_document": (meeting.summary or "")[:8000],
        "fireflies_meeting_id": meeting.id,
        "intake_answers": intake_answers or {},
        "is_net_new": True,
        "needs_proposal": True,
    }
    return create_opportunity_from_intake(payload)
