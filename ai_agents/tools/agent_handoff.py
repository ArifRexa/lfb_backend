"""
Agent Handoff Tools — structured tool-based agent-to-agent delegation.

Instead of relying on the LLM to write [DELEGATE:agent_name] as text
(unreliable ~70-80%), agents call handoff tools like any other tool.
Tool calls are structured and ~95% reliable.

Pattern (same as LangGraph's langgraph-swarm create_handoff_tool):
  1. Agent's LLM decides it needs another domain
  2. LLM calls handoff_to_<agent_name>(reason="...", context="...")
  3. Tool returns {"_handoff": True, "target_agent": "...", ...}
  4. Orchestrator detects _handoff sentinel in tool results
  5. Pushes current agent onto delegation stack
  6. Routes to target agent
  7. Target completes -> pops stack -> resumes parent

Three safety layers:
  Layer 1 (primary):   Handoff tools (this file) — ~95% reliable
  Layer 2 (fallback):  [DELEGATE:] text markers — ~70-80% reliable
  Layer 3 (safety net): Programmatic guards in delegation_mixin.py — ~85% reliable
"""

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Handoff Tool Schema
# ---------------------------------------------------------------------------


class HandoffInput(BaseModel):
    """Input schema for handoff tools."""

    reason: str = Field(
        description="Why this handoff is needed — what the user wants done"
    )
    context: str = Field(
        default="",
        description="Key context to pass: entity IDs, names, relevant details from conversation",
    )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_handoff_tool(target_agent: str, description: str) -> BaseTool:
    """
    Create a handoff tool that routes to target_agent.

    The tool's _run() returns a dict with _handoff=True sentinel.
    The orchestrator's _tool_loop() detects this and triggers delegation.
    """
    tool_name = f"handoff_to_{target_agent}"
    tool_desc = (
        f"Transfer to the {target_agent.replace('_', ' ')} specialist. "
        f"{description} "
        f"Call this tool INSTEAD of trying to handle requests outside your domain."
    )

    class _HandoffTool(BaseTool):
        name: str = tool_name
        description: str = tool_desc
        args_schema: type[BaseModel] = HandoffInput

        def _run(self, reason: str, context: str = "") -> dict:
            logger.info(
                "Handoff tool called: -> %s (reason: %s)",
                target_agent,
                reason[:80],
            )
            return {
                "_handoff": True,
                "target_agent": target_agent,
                "reason": reason,
                "context": context,
            }

    return _HandoffTool()


# ---------------------------------------------------------------------------
# Agent -> Handoff Target Mapping
# ---------------------------------------------------------------------------

# Each agent maps to (target_agent, description) tuples.
# Only domains the agent commonly encounters are listed.

HANDOFF_MAPPING: dict[str, list[tuple[str, str]]] = {
    "order_management": [
        ("client_management", "Use when client not found, or user asks to create/update a client."),
        ("task_management", "Use when user asks to create, update, or view tasks."),
        ("project_creation", "Use when user asks to create a new project."),
        ("billing_management", "Use when user asks about invoices, billing, or payments."),
        ("purchase_order_management", "Use when user asks about purchase orders or vendors."),
    ],
    "client_management": [
        ("task_management", "Use when user asks to create, update, or view tasks."),
        ("order_management", "Use when user asks to create or view orders."),
        ("project_creation", "Use when user asks to create a new project."),
        ("billing_management", "Use when user asks about invoices or billing."),
        ("project_management", "Use when user asks about project details or status."),
        ("purchase_order_management", "Use when user asks about purchase orders."),
    ],
    "task_management": [
        ("order_management", "Use when user asks about orders."),
        ("client_management", "Use when user asks about client info or creation."),
        ("project_creation", "Use when user asks to create a new project."),
        ("billing_management", "Use when user asks about invoices or billing."),
        ("purchase_order_management", "Use when user asks about purchase orders."),
    ],
    "project_management": [
        ("task_management", "Use when user asks to create, update, or view tasks."),
        ("order_management", "Use when user asks about orders."),
        ("client_management", "Use when user asks about client info."),
        ("project_creation", "Use when user asks to create a NEW project request."),
        ("billing_management", "Use when user asks about invoices or billing."),
    ],
    "billing_management": [
        ("task_management", "Use when user asks about tasks."),
        ("order_management", "Use when user asks about orders."),
        ("client_management", "Use when user asks about client info."),
        ("purchase_order_management", "Use when user asks about purchase orders."),
        ("project_management", "Use when user asks about project details."),
    ],
    "purchase_order_management": [
        ("client_management", "Use when user asks about client info."),
        ("project_management", "Use when user asks about project details."),
        ("task_management", "Use when user asks about tasks."),
        ("billing_management", "Use when user asks about invoices or billing."),
        ("shipment_management", "Use when user asks about shipment tracking."),
    ],
    "email_management": [
        ("email_action", "Use when user wants to create tasks/projects from emails or draft replies."),
        ("client_management", "Use when user asks about client info."),
        ("project_management", "Use when user asks about project details."),
        ("email_analysis", "Use when user wants email intent analysis or action items extracted."),
    ],
    "email_action": [
        ("email_management", "Use when user wants to search or view emails."),
        ("client_management", "Use when user asks about client info."),
        ("project_management", "Use when user asks about project details."),
        ("email_analysis", "Use when user wants email analysis."),
    ],
    "email_analysis": [
        ("email_action", "Use when user wants to create tasks/projects from emails."),
        ("email_management", "Use when user wants to search emails."),
    ],
    "proposal_management": [
        ("client_management", "Use when user asks about client info."),
        ("opportunity_management", "Use when user asks about opportunities."),
        ("project_management", "Use when user asks about project details."),
        ("task_management", "Use when user asks about tasks."),
    ],
    "opportunity_management": [
        ("client_management", "Use when user asks about client info."),
        ("proposal_management", "Use when user asks about proposals."),
        ("project_management", "Use when user asks about project details."),
        ("task_management", "Use when user asks about tasks."),
    ],
    "inventory_management": [
        ("order_management", "Use when user asks about orders."),
        ("client_management", "Use when user asks about client info."),
        ("purchase_order_management", "Use when user asks about purchase orders."),
        ("project_management", "Use when user asks about project details."),
    ],
    "shipment_management": [
        ("order_management", "Use when user asks about orders."),
        ("client_management", "Use when user asks about client info."),
        ("purchase_order_management", "Use when user asks about purchase orders."),
        ("billing_management", "Use when user asks about invoices or billing."),
    ],
    "handoff_management": [
        ("project_management", "Use when user asks about project details."),
        ("order_management", "Use when user asks about orders."),
        ("billing_management", "Use when user asks about billing."),
    ],
    "dashboard": [
        ("task_management", "Use when user asks about specific tasks."),
        ("project_management", "Use when user asks about specific projects."),
        ("order_management", "Use when user asks about specific orders."),
    ],
    "data_hygiene": [
        ("client_management", "Use when user asks about client operations."),
        ("project_management", "Use when user asks about project operations."),
    ],
    "slack_management": [
        ("project_management", "Use when user asks about project details."),
        ("task_management", "Use when user asks about tasks."),
    ],
    "fireflies_management": [
        ("project_management", "Use when user asks about project details."),
        ("task_management", "Use when user asks about tasks."),
        ("client_management", "Use when user asks about client info."),
    ],
}


# ---------------------------------------------------------------------------
# Public Helpers
# ---------------------------------------------------------------------------


def get_handoff_tools_for_agent(agent_name: str) -> list[BaseTool]:
    """
    Return the handoff tools an agent should have.

    As of v2 (unified routing), every agent gets the SAME single tool:
    `route_to_agent`, whose `target` parameter is an enum of all routable
    agents. The per-agent `handoff_to_<target>` factory is kept as a
    fallback but is no longer used for active routing.
    """
    from ai_agents.tools.route_to_agent import get_route_tool

    # Unknown agents get no routing tool (they can't hand off anywhere)
    if agent_name not in HANDOFF_MAPPING and agent_name not in {
        "task_generator",
        "project_creation",
    }:
        return []
    return [get_route_tool()]


def is_handoff_tool(tool_name: str) -> bool:
    """Check if a tool name is a handoff/routing tool."""
    return tool_name == "route_to_agent" or tool_name.startswith("handoff_to_")


def detect_handoff_in_results(tool_results: list[Any]) -> dict | None:
    """
    Scan tool results for a handoff signal.

    Returns the handoff data dict if found, or None.
    """
    for result in tool_results:
        try:
            content = getattr(result, "content", None)
            if content is None:
                continue
            if isinstance(content, str):
                data = json.loads(content)
            elif isinstance(content, dict):
                data = content
            else:
                continue
            if isinstance(data, dict) and data.get("_handoff"):
                return data
        except (json.JSONDecodeError, AttributeError):
            continue
    return None
