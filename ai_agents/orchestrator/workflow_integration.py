"""
Workflow engine integration for the orchestrator.

Bridges WorkflowEngine (step-based workflows) with AgentOrchestrator
(LLM tool loop). When a shortcut match returns a workflow_id, this
module starts the workflow, auto-runs deterministic steps, and hands
off to the agent for LLM steps. On tool interception during an active
workflow, remaining deterministic steps are run and HITL is presented.
"""

import json
import logging
from typing import Any, Optional

from asgiref.sync import sync_to_async

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.workflows.engine import WorkflowEngine
from ai_agents.workflows.registry import WORKFLOW_REGISTRY

logger = logging.getLogger(__name__)


def get_workflow_config(workflow_id: str) -> dict | None:
    return WORKFLOW_REGISTRY.get(workflow_id)


def get_active_workflow_draft(session: BusinessSession) -> WorkflowDraft | None:
    return (
        WorkflowDraft.objects.filter(
            session=session,
            status=WorkflowDraft.Status.IN_PROGRESS,
        )
        .order_by("-updated_at")
        .first()
    )


def _get_step_config(config: dict, step_name: str) -> dict | None:
    for step in config["steps"]:
        if step["name"] == step_name:
            return step
    return None


def _get_step_index(config: dict, step_name: str) -> int:
    for i, step in enumerate(config["steps"]):
        if step["name"] == step_name:
            return i
    return -1


def run_deterministic_steps(
    engine: WorkflowEngine,
    draft: WorkflowDraft,
    config: dict,
) -> dict:
    """
    Execute deterministic steps starting from draft.current_step
    until a non-deterministic step or the end is reached.

    Returns:
        {
            "status": "completed" | "needs_llm" | "needs_confirmation" | "error",
            "step_name": str,
            "description": str,
            "data": dict,
            "draft": WorkflowDraft,
        }
    """
    steps = config["steps"]

    while True:
        step_config = _get_step_config(config, draft.current_step)
        if not step_config:
            return {
                "status": "completed",
                "step_name": "",
                "description": "All steps completed",
                "data": draft.draft_payload,
                "draft": draft,
            }

        if step_config["type"] != "deterministic":
            return {
                "status": engine.execute_step(draft, step_config)["status"],
                "step_name": step_config["name"],
                "description": step_config.get("description", ""),
                "data": draft.draft_payload,
                "draft": draft,
            }

        result = engine.execute_step(draft, step_config)

        if result["status"] == "error":
            return {
                "status": "error",
                "step_name": step_config["name"],
                "description": "",
                "data": result.get("data", {}),
                "draft": draft,
            }

        if "error" in result.get("data", {}):
            error_msg = result["data"]["error"]
            return {
                "status": "error",
                "step_name": step_config["name"],
                "description": error_msg,
                "data": result["data"],
                "draft": draft,
            }

        next_step = engine.advance_step(draft, config)
        if next_step is None:
            engine.complete_workflow(draft)
            return {
                "status": "completed",
                "step_name": step_config["name"],
                "description": "Workflow completed",
                "data": draft.draft_payload,
                "draft": draft,
            }


def populate_entities_from_tool_args(
    draft: WorkflowDraft,
    tool_args: dict,
) -> None:
    """
    Merge tool call arguments into the draft's collected_entities.
    Called when the agent's LLM step "finishes" by calling the
    target tool — we intercept and harvest the args.
    """
    entities = dict(draft.collected_entities)
    entities.update(tool_args)
    draft.collected_entities = entities
    draft.save(update_fields=["collected_entities", "updated_at"])


def advance_past_llm_step(
    engine: WorkflowEngine,
    draft: WorkflowDraft,
    config: dict,
) -> dict:
    """
    Mark the current LLM step as completed and advance,
    then run any remaining deterministic steps.
    """
    current_step = _get_step_config(config, draft.current_step)
    if current_step:
        draft.completed_steps = list(draft.completed_steps) + [current_step["name"]]
        draft.save(update_fields=["completed_steps", "updated_at"])

    next_step = engine.advance_step(draft, config)
    if next_step is None:
        engine.complete_workflow(draft)
        return {
            "status": "completed",
            "step_name": current_step["name"] if current_step else "",
            "description": "Workflow completed",
            "data": draft.draft_payload,
            "draft": draft,
        }

    return run_deterministic_steps(engine, draft, config)


def build_workflow_hitl_preview(draft: WorkflowDraft) -> dict:
    """Build a preview payload for workflow HITL confirmation."""
    preview = draft.draft_payload.get("proposal_preview", {})
    result = draft.draft_payload.get("result", {})

    return {
        "workflow_type": draft.workflow_type,
        "draft_id": draft.id,
        "preview": preview,
        "result": result,
        "collected_entities": draft.collected_entities,
    }


def get_workflow_target_tool(config: dict) -> str | None:
    """
    Infer which tool the agent would call for this workflow.
    Convention: workflow id matches the tool name, or the last
    deterministic step's handler base name maps to the tool.
    """
    workflow_id = config["id"]
    tool_map = {
        "create_standalone_proposal": "create_standalone_proposal",
        "create_quote_proposal": "create_proposal_from_quote",
        "create_quote": "create_quote",
        "create_client": "create_client",
        "create_task": "create_task",
        "create_opportunity": "create_opportunity",
        "create_purchase_order": "create_purchase_order",
    }
    return tool_map.get(workflow_id)


def build_llm_step_context(draft: WorkflowDraft, step_config: dict) -> str:
    """
    Build context text to inject into the agent's state so
    the LLM knows it's in a guided workflow and what to collect.
    """
    entities = draft.collected_entities
    parts = [
        f"\n\n**ACTIVE WORKFLOW: {draft.workflow_type}**",
        f"Current step: {step_config['name']}",
        f"Instructions: {step_config.get('description', '')}",
    ]

    if entities:
        resolved = []
        for k, v in entities.items():
            if v and not k.startswith("_"):
                resolved.append(f"  - {k}: {v}")
        if resolved:
            parts.append("Already resolved:\n" + "\n".join(resolved))

    parts.append(
        "When you have collected all required information, call the appropriate "
        "tool to proceed. Do NOT skip the guided workflow steps."
    )
    return "\n".join(parts)
