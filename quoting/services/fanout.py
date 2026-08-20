"""
Proposal Approval Fan-Out

When a client approves a Proposal via the public token endpoint, this service:

Quoted proposals:
1. Ensures the linked Quote is in APPROVED status
2. Calls QuoteConverter.convert_to_order() atomically (CO + POs per vendor).
   The converter auto-creates a Project when the quote has none.
3. Marks the Proposal as CONVERTED (via QuoteConverter)
4. Auto-applies task template (PROD-8) when quote type is inferable
5. Creates an INFO badge for Jana: project ready for production planning
6. Emails the client a thank-you / "order in production" confirmation

No-quote proposals:
1. Auto-creates a Project
2. Creates an INFO badge routed to Michael and Caroline
3. Emails the client a thank-you confirmation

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
            return ProposalApprovalFanOut._execute_standalone(proposal)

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

        # Converter may have attached a newly created project on quote —
        # refresh so the badge parent FK is current.
        quote.refresh_from_db(fields=["project"])

        # --- 3. After commit: task template + Jana badge + client confirmation email ---
        from quoting.services.badges import create_proposal_approved_badge
        from quoting.services.email_service import send_proposal_approval_confirmation_email
        from quoting.services.task_template_apply import apply_task_template_for_quote

        proposal_id = proposal.pk
        quote_id = quote.pk
        order_id = client_order.pk
        po_ids = [po.pk for po in purchase_orders]

        def _notify():
            from client.models import Order as ClientOrder
            from purchase_order.models import Order as PurchaseOrder
            from quoting.models import Proposal, Quote

            p = Proposal.objects.select_related(
                "quote",
                "quote__client",
                "quote__prepared_by",
                "quote__project",
                "client",
            ).prefetch_related("quote__project__assignees").get(pk=proposal_id)

            q = Quote.objects.select_related(
                "client", "project", "ship_to_address"
            ).prefetch_related("line_items", "service_lines").get(pk=quote_id)

            if q.project_id:
                apply_task_template_for_quote(q.project, q)

            create_proposal_approved_badge(
                p,
                q,
                ClientOrder.objects.get(pk=order_id),
                list(PurchaseOrder.objects.filter(pk__in=po_ids)),
            )
            send_proposal_approval_confirmation_email(p)

        transaction.on_commit(_notify)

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
    def _execute_standalone(proposal) -> dict:
        """Create a project + Michael/Caroline badges for a no-quote approval.

        Does not create CO/POs, conversion Q&A, or task templates — those
        require a linked quote. Does send the client confirmation email.
        """
        from quoting.services.badges import create_standalone_proposal_approved_badge
        from quoting.services.email_service import send_proposal_approval_confirmation_email

        try:
            project = ProposalApprovalFanOut._create_project_for_standalone_proposal(
                proposal
            )
        except Exception as exc:
            logger.error(
                "Standalone proposal fan-out failed for proposal %s: %s",
                proposal.pk,
                exc,
            )
            return {"success": False, "error": str(exc)}

        proposal_id = proposal.pk
        project_id = project.pk

        def _notify():
            from project.models.project import Project
            from quoting.models import Proposal

            p = Proposal.objects.select_related("client").get(pk=proposal_id)
            created_project = Project.objects.get(pk=project_id)
            create_standalone_proposal_approved_badge(p, created_project)
            send_proposal_approval_confirmation_email(p)

        transaction.on_commit(_notify)

        logger.info(
            "Standalone proposal fan-out complete: proposal=%s project=%s",
            proposal.pk,
            project.pk,
        )
        return {
            "success": True,
            "standalone": True,
            "proposal_id": proposal.pk,
            "project_id": project.pk,
        }

    @staticmethod
    def _create_project_for_standalone_proposal(proposal):
        """Create a Project after a no-quote proposal is approved."""
        from project.constants import ProjectStatusChoices
        from project.models.project import Project

        title = proposal.display_title
        code = proposal.code or f"#{proposal.pk}"
        project = Project.objects.create(
            name=title[:255],
            client=proposal.client,
            status=ProjectStatusChoices.APPROVED_BY_OWNER,
            description=(
                f"Auto-created from proposal {code} approval (no linked quote)."
            ),
        )
        logger.info(
            "Auto-created project '%s' (id=%s) for standalone proposal %s",
            project.name,
            project.pk,
            code,
        )
        return project

    @staticmethod
    def ensure_project_for_quote(quote):
        """
        Ensure quote.project is set. Creates a minimal Project when missing.

        Quote.client is already a user.User (role=client), which matches Project.client.
        Project is created in APPROVED_BY_OWNER so conversion can proceed to production.
        Project lead defaults to the Production Lead (Jana), falling back to prepared_by.
        Returns the (existing or newly created) Project.
        """
        if quote.project_id:
            project = quote.project
            ProposalApprovalFanOut._ensure_project_lead(project, quote)
            ProposalApprovalFanOut._apply_conversion_context(project, quote)
            if quote.line_items.exists() or quote.service_lines.exists():
                from quoting.services.proposal_builder import determine_investment_section_type
                from quoting.services.task_template_apply import enrich_project_from_quote

                enrich_project_from_quote(
                    project, quote, determine_investment_section_type(quote)
                )
            return project

        from project.models.project import Project
        from project.constants import ProjectStatusChoices
        from quoting.models import ConversionInterview

        title = quote.title or f"Order from {quote.code}"
        description = f"Auto-created from quote {quote.code} conversion."
        priority = 3

        interview = ConversionInterview.objects.filter(quote=quote).first()
        answers = (interview.answers if interview else None) or {}
        if answers.get("is_rush"):
            priority = 1
        instructions = (answers.get("vendor_instructions") or "").strip()
        if instructions:
            description = f"{description}\n\nVendor instructions:\n{instructions}"

        project = Project.objects.create(
            name=title,
            client=quote.client,
            status=ProjectStatusChoices.APPROVED_BY_OWNER,
            description=description,
            priority=priority,
        )
        ProposalApprovalFanOut._ensure_project_lead(project, quote)
        from quoting.services.task_template_apply import enrich_project_from_quote

        quote_type = None
        if quote.line_items.exists() or quote.service_lines.exists():
            from quoting.services.proposal_builder import determine_investment_section_type

            quote_type = determine_investment_section_type(quote)
        if quote_type:
            enrich_project_from_quote(project, quote, quote_type)

        quote.project = project
        quote.save(update_fields=["project", "updated_at"])
        logger.info(
            "Auto-created project '%s' (id=%s) for quote %s",
            project.name,
            project.pk,
            quote.code,
        )
        return project

    @staticmethod
    def _apply_conversion_context(project, quote):
        """Apply rush / vendor instructions from conversion Q&A onto an existing project."""
        from quoting.models import ConversionInterview

        interview = ConversionInterview.objects.filter(quote=quote).first()
        answers = (interview.answers if interview else None) or {}
        update_fields = []

        if answers.get("is_rush") and project.priority != 1:
            project.priority = 1
            update_fields.append("priority")

        instructions = (answers.get("vendor_instructions") or "").strip()
        if instructions and instructions not in (project.description or ""):
            project.description = (
                f"{project.description.rstrip()}\n\nVendor instructions:\n{instructions}"
                if project.description
                else f"Vendor instructions:\n{instructions}"
            )
            update_fields.append("description")

        if update_fields:
            update_fields.append("updated_at")
            project.save(update_fields=update_fields)

    @staticmethod
    def _ensure_project_lead(project, quote):
        """
        Add a project lead if the project has no assignees.
        Prefers Production Lead (Jana), falls back to quote.prepared_by.
        """
        if project.assignees.exists():
            return

        from user.models import User
        from user.constants import UserRoleChoices

        lead = User.objects.filter(
            role=UserRoleChoices.PRODUCTION_LEAD, is_active=True
        ).first()
        if not lead and quote.prepared_by_id:
            lead = quote.prepared_by
        if lead:
            project.assignees.add(lead)
            logger.info(
                "Assigned project lead '%s' (id=%s) to project '%s' (id=%s)",
                lead.name, lead.pk, project.name, project.pk,
            )

    # Backwards-compatible alias used by older call sites / tests
    _auto_create_project = ensure_project_for_quote
