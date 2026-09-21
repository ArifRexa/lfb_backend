"""Shared opportunity intake completion for B12 API and A9 Bravo tools."""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction

from project.constants import OpportunityTypeChoices, UrgencyChoices

logger = logging.getLogger(__name__)

_MERCH_ALIASES = {"merch", "merchandise"}


def _coerce_opportunity_type(raw: str | None) -> str:
    value = (raw or "other").strip().lower()
    if value in _MERCH_ALIASES:
        return OpportunityTypeChoices.MERCHANDISE
    valid = {c for c, _ in OpportunityTypeChoices.choices}
    if value in valid:
        return value
    return OpportunityTypeChoices.OTHER


def _coerce_urgency(raw: str | None) -> str:
    value = (raw or UrgencyChoices.NORMAL).strip().lower()
    valid = {c for c, _ in UrgencyChoices.choices}
    return value if value in valid else UrgencyChoices.NORMAL


def create_opportunity_from_intake(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Create an Opportunity from validated intake payload.

    PM routing + PM badge fire via Opportunity.save() and post_save signals.
    """
    from integration.models import FirefliesMeeting
    from project.models import Opportunity
    from user.constants import UserRoleChoices
    from user.models import User

    client_id = payload.get("client_id")
    title = (payload.get("title") or "").strip()
    if not client_id:
        return {"success": False, "error": "client_id is required"}
    if not title:
        return {"success": False, "error": "title is required"}

    try:
        client = User.objects.get(id=int(client_id), role=UserRoleChoices.CLIENT)
    except (User.DoesNotExist, ValueError, TypeError):
        return {"success": False, "error": f"Client with ID {client_id} not found"}

    opportunity_type = _coerce_opportunity_type(payload.get("opportunity_type"))
    urgency = _coerce_urgency(payload.get("urgency"))

    opp = Opportunity(
        client=client,
        title=title,
        opportunity_type=opportunity_type,
        scope_summary=(payload.get("scope_summary") or "").strip(),
        urgency=urgency,
        vertical=(payload.get("vertical") or "").strip(),
        source=(payload.get("source") or "").strip(),
        is_net_new=payload.get("is_net_new", True),
        needs_proposal=payload.get("needs_proposal", True),
        notes=(payload.get("notes") or "").strip(),
        context_document=(payload.get("context_document") or "").strip(),
        intake_answers=payload.get("intake_answers") or {},
    )

    budget = payload.get("estimated_budget")
    if budget is not None:
        try:
            opp.estimated_budget = Decimal(str(budget))
        except (InvalidOperation, ValueError):
            pass

    target = payload.get("target_date")
    if target:
        if isinstance(target, date):
            opp.target_date = target
        else:
            try:
                opp.target_date = date.fromisoformat(str(target)[:10])
            except ValueError:
                pass

    project_hours = payload.get("estimated_project_hours")
    if project_hours is not None:
        try:
            opp.estimated_project_hours = Decimal(str(project_hours)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            pass

    meeting_id = payload.get("fireflies_meeting_id")
    with transaction.atomic():
        opp.save()
        if meeting_id:
            try:
                meeting = FirefliesMeeting.objects.get(pk=int(meeting_id))
                opp.fireflies_meetings.add(meeting)
            except (FirefliesMeeting.DoesNotExist, ValueError, TypeError):
                logger.warning("Intake: fireflies_meeting_id %s not found", meeting_id)

    pm = opp.assigned_pm
    return {
        "success": True,
        "opportunity_id": opp.id,
        "code": opp.full_code,
        "title": opp.title,
        "status": opp.status,
        "opportunity_type": opp.opportunity_type,
        "client": {"id": client.id, "name": client.name},
        "assigned_pm": (
            {"id": pm.id, "name": pm.name} if pm else None
        ),
        "message": f"Opportunity {opp.full_code} created successfully.",
        "_context_update": {
            "opportunity": {"id": opp.id, "code": opp.full_code, "title": opp.title},
        },
    }
