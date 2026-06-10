"""
Deterministic handlers for proposal workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.

Handlers for two workflows:
- prepare_proposal (ProjectProposal versioning — existing)
- create_quote_proposal (quoting.Proposal from Quote — new)
"""

import logging

logger = logging.getLogger(__name__)


def load_proposal(workflow_state: dict) -> dict:
    """
    Load proposal details into workflow state.
    No LLM — direct DB query.
    """
    from ai_agents.tools.proposal_tools import GetProposalDetailsTool

    tool = GetProposalDetailsTool()
    proposal_id = workflow_state.get("collected_entities", {}).get("proposal_id")

    if not proposal_id:
        return {**workflow_state, "error": "proposal_id is required"}

    result = tool._run(proposal_identifier=str(proposal_id), include_versions=True)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "current_proposal": result,
        },
    }


def check_readiness(workflow_state: dict) -> dict:
    """
    Run the proposal readiness check.
    No LLM — direct tool call.
    """
    from ai_agents.tools.proposal_tools import CheckProposalReadinessTool

    tool = CheckProposalReadinessTool()
    proposal_id = workflow_state.get("collected_entities", {}).get("proposal_id")

    if not proposal_id:
        return {**workflow_state, "error": "proposal_id is required for readiness check"}

    result = tool._run(proposal_id=int(proposal_id))

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "readiness_result": result,
        },
    }


def build_version_preview(workflow_state: dict) -> dict:
    """
    Format a preview card for the new proposal version.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "proposal_id": entities.get("proposal_id"),
        "change_summary": entities.get("change_summary", ""),
        "change_reason": entities.get("change_reason", ""),
        "est_price": entities.get("est_price"),
        "est_delivery_date": entities.get("est_delivery_date"),
        "scope_notes": entities.get("scope_notes", ""),
        "line_items": entities.get("line_items", []),
        "proposal_title": entities.get("proposal_title"),
        "intro_letter": entities.get("intro_letter"),
        "opportunity_summary": entities.get("opportunity_summary"),
        "approach": entities.get("approach"),
        "objectives": entities.get("objectives"),
        "phases": entities.get("phases"),
        "timeline_summary": entities.get("timeline_summary"),
        "timeline_weeks": entities.get("timeline_weeks"),
        "revision_rounds": entities.get("revision_rounds"),
        "fee_schedule": entities.get("fee_schedule"),
        "terms": entities.get("terms"),
        "hourly_rate": entities.get("hourly_rate"),
    }

    # Remove None fields for clean preview
    preview = {k: v for k, v in preview.items() if v is not None}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "version_preview": preview,
        },
    }


def execute_create_version(workflow_state: dict) -> dict:
    """
    Create the new proposal version using the existing tool.
    No LLM — direct DB operation.
    """
    from ai_agents.tools.proposal_tools import CreateProposalVersionTool

    tool = CreateProposalVersionTool()
    payload = workflow_state.get("draft_payload", {}).get("version_preview", {})

    if not payload.get("proposal_id"):
        return {**workflow_state, "error": "proposal_id is required"}
    if not payload.get("change_summary"):
        return {**workflow_state, "error": "change_summary is required for a new version"}

    result = tool._run(**payload)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }


# ---------------------------------------------------------------------------
# create_quote_proposal workflow handlers
# ---------------------------------------------------------------------------


def resolve_quote_for_proposal(workflow_state: dict) -> dict:
    """Load quote, verify no existing proposal, extract context into draft_payload."""
    from quoting.models import Quote

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("quote_id")
    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}

    try:
        quote = (
            Quote.objects
            .select_related("client", "prepared_by")
            .prefetch_related(
                "line_items__product", "line_items__vendor",
                "line_items__pricing_rule", "service_lines",
            )
            .get(id=quote_id)
        )
    except Quote.DoesNotExist:
        return {**workflow_state, "error": f"Quote {quote_id} not found"}

    if hasattr(quote, "proposal") and quote.proposal is not None:
        p = quote.proposal
        return {
            **workflow_state,
            "error": (
                f"A proposal already exists for {quote.code} "
                f"(id={p.id}, status={p.status}). "
                "Use the existing proposal or delete it first."
            ),
            "draft_payload": {
                **draft_payload,
                "already_exists": True,
                "existing_proposal_id": p.id,
                "existing_status": p.status,
            },
        }

    client = quote.client
    client_name = client.name if client else "Unknown"
    client_email = (
        entities.get("client_email")
        or (client.email if client else None)
        or ""
    )

    from quoting.services.proposal_builder import determine_investment_section_type
    investment_type = determine_investment_section_type(quote)

    from ai_agents.tools.proposal_creation_tools import _fmt
    quote_summary = {
        "quote_id": quote.id,
        "quote_code": quote.code,
        "title": quote.title or "",
        "client_name": client_name,
        "client_email": client_email,
        "subtotal": _fmt(quote.subtotal),
        "tax": _fmt(getattr(quote, "tax_amount", None)),
        "total": _fmt(quote.total),
        "line_items_count": quote.line_items.count(),
        "service_lines_count": quote.service_lines.count(),
        "investment_type": investment_type,
    }

    return {
        **workflow_state,
        "collected_entities": {
            **entities,
            "resolved_quote_id": quote.id,
            "client_email": client_email,
        },
        "draft_payload": {
            **draft_payload,
            "quote_summary": quote_summary,
            "quote_resolved": True,
        },
    }


def generate_proposal_sections(workflow_state: dict) -> dict:
    """Call the section generator and cache results in Redis."""
    from ai_agents.tools.proposal_creation_tools import GenerateProposalSectionsTool

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("resolved_quote_id") or entities.get("quote_id")
    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}

    tool = GenerateProposalSectionsTool()
    result = tool._run(
        quote_id=quote_id,
        client_name=entities.get("client_name"),
        client_contact_name=entities.get("client_contact_name"),
        project_type=entities.get("project_type", "other"),
        project_description=entities.get("project_description"),
        why_now=entities.get("why_now"),
        client_industry=entities.get("client_industry"),
        tone=entities.get("tone"),
    )

    if result.get("error"):
        return {**workflow_state, "error": result["error"]}

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "generation_result": result,
            "sections_generated": True,
        },
    }


def preview_quote_proposal(workflow_state: dict) -> dict:
    """Build a preview card with section summaries and quote metadata."""
    draft_payload = workflow_state.get("draft_payload", {})
    quote_summary = draft_payload.get("quote_summary", {})
    gen_result = draft_payload.get("generation_result", {})

    from quoting.services.proposal_builder import pick_template_for_quote
    from quoting.models import Quote

    quote_id = quote_summary.get("quote_id")
    template_name = "Unknown"
    if quote_id:
        try:
            quote = Quote.objects.prefetch_related(
                "line_items", "service_lines"
            ).get(id=quote_id)
            tmpl = pick_template_for_quote(quote)
            if tmpl:
                template_name = tmpl.name
        except Quote.DoesNotExist:
            pass

    preview = {
        "quote_code": quote_summary.get("quote_code", ""),
        "client_name": quote_summary.get("client_name", ""),
        "client_email": quote_summary.get("client_email", ""),
        "total": quote_summary.get("total", ""),
        "investment_type": quote_summary.get("investment_type", ""),
        "template": template_name,
        "sections_generated": gen_result.get("sections_generated", []),
        "section_previews": gen_result.get("section_previews", {}),
        "total_chars": gen_result.get("total_chars", 0),
    }

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "proposal_preview": preview,
        },
    }


def execute_create_quote_proposal(workflow_state: dict) -> dict:
    """Create the quoting.Proposal using cached sections."""
    from ai_agents.tools.proposal_creation_tools import CreateProposalFromQuoteTool

    entities = workflow_state.get("collected_entities", {})
    draft_payload = workflow_state.get("draft_payload", {})

    quote_id = entities.get("resolved_quote_id") or entities.get("quote_id")
    client_email = entities.get("client_email", "")
    template_id = entities.get("template_id")
    valid_days = entities.get("valid_days", 30)

    if not quote_id:
        return {**workflow_state, "error": "quote_id is required"}
    if not client_email:
        return {**workflow_state, "error": "client_email is required"}

    tool = CreateProposalFromQuoteTool()
    result = tool._run(
        quote_id=quote_id,
        client_email=client_email,
        template_id=template_id,
        valid_days=valid_days,
    )

    return {
        **workflow_state,
        "draft_payload": {
            **draft_payload,
            "result": result,
        },
    }
