"""
Proposal Approval Fan-Out

When a client approves a Proposal via the public token endpoint, this service:
1. Ensures the linked Quote is in APPROVED status
2. Calls QuoteConverter.convert_to_order() atomically (CO + POs per vendor).
   The converter auto-creates a Project when the quote has none.
3. Marks the Proposal as CONVERTED (via QuoteConverter)

Called from PublicProposalViewSet after Proposal.mark_approved().
"""

from __future__ import annotations

import logging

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
        from quoting.models import QuoteStatusChoices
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

        # --- 2. Convert to Order + POs ---
        # QuoteConverter auto-creates a Project when quote.project is missing,
        # then marks quote.status=CONVERTED and Proposal.status=CONVERTED.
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
    def ensure_project_for_quote(quote):
        """
        Ensure quote.project is set. Creates a minimal Project when missing.

        Quote.client is already a user.User (role=client), which matches Project.client.
        Project is created in OWNER_APPROVED so conversion can proceed to production.
        Returns the (existing or newly created) Project.
        """
        if quote.project_id:
            return quote.project

        from project.models.project import Project
        from project.constants import ProjectStatusChoices

        title = quote.title or f"Order from {quote.code}"
        project = Project.objects.create(
            name=title,
            client=quote.client,
            status=ProjectStatusChoices.APPROVED_BY_OWNER,
            description=f"Auto-created from quote {quote.code} conversion.",
        )
        quote.project = project
        quote.save(update_fields=["project", "updated_at"])
        logger.info(
            "Auto-created project '%s' (id=%s) for quote %s",
            project.name,
            project.pk,
            quote.code,
        )
        return project

    # Backwards-compatible alias used by older call sites / tests
    _auto_create_project = ensure_project_for_quote
