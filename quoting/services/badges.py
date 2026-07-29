from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from rest_framework.exceptions import ValidationError

from ai_agents.models import Badge, BadgeType
from user.constants import UserRoleChoices
from user.lookups import get_jana_user
from user.models import User

RULE_KEY_PROPOSAL_APPROVED_READY = "proposal_approved_ready"


def _resolve_jana():
    try:
        return get_jana_user()
    except ValidationError:
        return User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD, is_active=True
        ).first()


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
