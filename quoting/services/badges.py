from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from rest_framework.exceptions import ValidationError

from ai_agents.models import Badge, BadgeType
from user.constants import UserRoleChoices
from user.lookups import get_jana_user
from user.models import User

RULE_KEY_PROPOSAL_APPROVED_READY = "proposal_approved_ready"
RULE_KEY_CONVERSION_QA_PENDING = "conversion_qa_pending"


def _resolve_jana():
    try:
        return get_jana_user()
    except ValidationError:
        return User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD, is_active=True
        ).first()


def create_conversion_qa_badge(proposal):
    """WARNING badge: Jana must answer conversion Q&A before convert."""
    try:
        jana = _resolve_jana()
        if not jana:
            return None

        ct = ContentType.objects.get_for_model(proposal)
        if Badge.objects.filter(
            content_type=ct,
            object_id=proposal.pk,
            rule_key=RULE_KEY_CONVERSION_QA_PENDING,
            resolved_at__isnull=True,
        ).exists():
            return None

        client = proposal.client or (
            proposal.quote.client if proposal.quote_id else None
        )
        client_name = getattr(client, "name", None) or "client"

        badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            content_type=ct,
            object_id=proposal.pk,
            description=(
                f"Conversion Q&A needed: {proposal.display_title} for {client_name}. "
                f"Answer ship-to / rush / vendor questions before production starts."
            ),
            rule_key=RULE_KEY_CONVERSION_QA_PENDING,
            owner=jana,
            resolution_data={"proposal_id": proposal.pk, "quote_id": proposal.quote_id},
        )
        badge.routed_to.set([jana])
        return badge
    except Exception:
        return None


def resolve_conversion_qa_badge(proposal):
    try:
        ct = ContentType.objects.get_for_model(proposal)
        for badge in Badge.objects.filter(
            content_type=ct,
            object_id=proposal.pk,
            rule_key=RULE_KEY_CONVERSION_QA_PENDING,
            resolved_at__isnull=True,
        ):
            badge.resolve(method="auto", note="Conversion Q&A completed")
    except Exception:
        return None


def create_proposal_approved_badge(proposal, quote, client_order, purchase_orders):
    """INFO badge for Jana after proposal approval + CO/PO conversion."""
    try:
        if not client_order:
            return None

        jana = _resolve_jana()
        if not jana:
            return None

        parent = quote.project or client_order
        if not parent:
            return None

        ct = ContentType.objects.get_for_model(parent)
        if Badge.objects.filter(
            content_type=ct,
            object_id=parent.pk,
            rule_key=RULE_KEY_PROPOSAL_APPROVED_READY,
            resolved_at__isnull=True,
        ).exists():
            return None

        client_name = getattr(quote.client, "name", None) or "client"
        co_code = getattr(client_order, "code", None) or f"CO-{client_order.pk}"
        po_codes = ", ".join(
            getattr(po, "po_number", None) or f"PO-{po.code}"
            for po in purchase_orders
        ) or "no POs"

        badge = Badge.objects.create(
            badge_type=BadgeType.INFO,
            content_type=ct,
            object_id=parent.pk,
            description=(
                f"Proposal approved: {proposal.display_title} for {client_name}. "
                f"{co_code} and {po_codes} created. "
                f"Project ready for production planning."
            ),
            rule_key=RULE_KEY_PROPOSAL_APPROVED_READY,
            owner=jana,
            resolution_data={
                "proposal_id": proposal.pk,
                "quote_id": quote.pk,
                "order_id": client_order.pk,
                "po_ids": [po.pk for po in purchase_orders],
                "project_id": quote.project_id,
            },
        )
        badge.routed_to.set([jana])
        return badge
    except Exception:
        return None
