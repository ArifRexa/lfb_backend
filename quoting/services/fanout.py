"""
Proposal Approval Fan-Out

When a client approves a Proposal via the public token endpoint, this service:
1. Ensures the linked Quote is in APPROVED status
2. Auto-creates a minimal Project if the Quote has none (required by client.Order)
3. Calls QuoteConverter.convert_to_order() atomically (CO + POs per vendor)
4. Marks the Proposal as CONVERTED

Called from PublicProposalViewSet after Proposal.mark_approved().
"""

from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction

logger = logging.getLogger(__name__)


class ProposalApprovalFanOut:
    """
    Executes the full fan-out when a client approves a Proposal.

    Usage (inside a transaction.atomic() block in the view):
        result = ProposalApprovalFanOut.execute(proposal)
        # result: {"order_id": ..., "order_code": ..., "po_count": ...}
    """

    @staticmethod
    @transaction.atomic
    def execute(proposal) -> dict:
        from quoting.models import QuoteStatusChoices, ProposalStatusChoices
        from quoting.services.pricing_engine import QuoteConverter

        if proposal.quote_id is None:
            return {
                "success": True,
                "skipped": True,
                "proposal_id": proposal.pk,
                "reason": "no_linked_quote",
            }

        quote = proposal.quote

        # --- 1. Ensure Quote is APPROVED ---
        if quote.status != QuoteStatusChoices.APPROVED:
            if quote.status in (QuoteStatusChoices.CONVERTED, QuoteStatusChoices.EXPIRED):
                return {
                    "success": False,
                    "error": f"Quote {quote.code} is already {quote.status} — cannot fan-out.",
                }
            quote.status = QuoteStatusChoices.APPROVED
            quote.save(update_fields=["status", "updated_at"])
            logger.info("Proposal fan-out: set quote %s → approved", quote.code)

        # --- 2. Auto-create Project if missing ---
        if not quote.project:
            quote.project = ProposalApprovalFanOut._auto_create_project(quote)
            quote.save(update_fields=["project", "updated_at"])
            logger.info(
                "Proposal fan-out: auto-created project '%s' for quote %s",
                quote.project.name,
                quote.code,
            )

        # --- 3. Convert to Order + POs ---
        # QuoteConverter also marks quote.status=CONVERTED and Proposal.status=CONVERTED internally.
        try:
            result = QuoteConverter.convert_to_order(quote)
        except ValueError as exc:
            logger.error("Proposal fan-out: QuoteConverter failed for %s: %s", quote.code, exc)
            return {"success": False, "error": str(exc)}

        client_order = result["client_order"]
        purchase_orders = result.get("purchase_orders", [])

        logger.info(
            "Proposal fan-out complete: proposal=%s quote=%s order_id=%s po_count=%s",
            proposal.pk,
            quote.code,
            client_order.pk,
            len(purchase_orders),
        )

        return {
            "success": True,
            "proposal_id": proposal.pk,
            "quote_code": quote.code,
            "order_id": client_order.pk,
            "purchase_order_count": len(purchase_orders),
        }

    @staticmethod
    def _auto_create_project(quote):
        """
        Create a minimal Project from the Quote so client.Order gets its required FK.

        The project is created in OWNER_APPROVED status (bypasses pending review)
        so the CO can go straight to production.
        """
        from project.models.project import Project
        from project.constants import ProjectStatusChoices

        client_user = None
        if quote.client:
            # quote.client is a ClientUser; Project.client wants a User (the actual login user)
            try:
                client_user = quote.client.user
            except AttributeError:
                client_user = None

        title = quote.title or f"Order from {quote.code}"
        project = Project.objects.create(
            name=title,
            client=client_user,
            status=ProjectStatusChoices.OWNER_APPROVED,
            description=f"Auto-created from proposal approval of {quote.code}.",
        )
        return project
