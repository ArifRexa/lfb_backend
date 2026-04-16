"""
Deterministic handlers for proposal workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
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
