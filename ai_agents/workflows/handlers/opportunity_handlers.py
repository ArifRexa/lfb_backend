"""
Deterministic handlers for opportunity workflows.

Plain Python functions — no LLM calls, no async.
Each receives workflow_state dict and returns updated workflow_state dict.
"""

import logging

logger = logging.getLogger(__name__)


def build_opportunity_preview(workflow_state: dict) -> dict:
    """
    Format a preview card from collected entities.
    No LLM — pure data formatting.
    """
    entities = workflow_state.get("collected_entities", {})

    preview = {
        "client_id": entities.get("client_id"),
        "title": entities.get("title", ""),
        "opportunity_type": entities.get("opportunity_type", "other"),
        "scope_summary": entities.get("scope_summary", ""),
        "estimated_budget": entities.get("estimated_budget"),
        "target_date": entities.get("target_date"),
        "urgency": entities.get("urgency", "normal"),
        "source": entities.get("source", ""),
        "is_net_new": entities.get("is_net_new", True),
        "needs_proposal": entities.get("needs_proposal", True),
        "notes": entities.get("notes", ""),
    }

    # Remove None/empty string fields for clean preview
    preview = {k: v for k, v in preview.items() if v is not None and v != ""}

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "preview": preview,
        },
    }


def execute_create_opportunity(workflow_state: dict) -> dict:
    """
    Create the opportunity record using the existing tool.
    No LLM — direct DB operation.
    """
    from ai_agents.tools.opportunity_tools import CreateOpportunityTool

    tool = CreateOpportunityTool()
    payload = workflow_state.get("draft_payload", {}).get("preview", {})

    if not payload.get("client_id"):
        return {**workflow_state, "error": "client_id is required to create an opportunity"}
    if not payload.get("title"):
        return {**workflow_state, "error": "title is required to create an opportunity"}

    result = tool._run(**payload)

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "result": result,
        },
    }


def run_qualification_check(workflow_state: dict) -> dict:
    """
    Run the qualification check for an opportunity.
    No LLM — direct tool call.
    """
    from ai_agents.tools.opportunity_tools import QualifyOpportunityTool

    tool = QualifyOpportunityTool()
    opportunity_id = workflow_state.get("collected_entities", {}).get("opportunity_id")

    if not opportunity_id:
        return {**workflow_state, "error": "opportunity_id is required for qualification check"}

    result = tool._run(opportunity_id=int(opportunity_id))

    return {
        **workflow_state,
        "draft_payload": {
            **workflow_state.get("draft_payload", {}),
            "qualification_result": result,
        },
    }
