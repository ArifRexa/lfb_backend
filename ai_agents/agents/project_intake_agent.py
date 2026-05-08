"""
Project Intake Agent — CLIENT-facing new-project conversation.

Mirrors `ProjectCreationAgent` (staff-facing) but:

- Advertises `agent_name="project_intake"` so the router / delegation stack
  can distinguish it from the internal `project_creation` agent.
- On project creation, forces `client_id = acting user's id`. A CLIENT can
  only create projects for themselves — nothing the LLM or the inner
  extraction schema says can override that.
- Is allow-listed for CLIENT users in `AGENT_REGISTRY`.

The inner conversation logic is reused verbatim from the professional
project-manager graph — no need to duplicate ~1000 lines of prompts /
schemas / catalog tools.
"""

from __future__ import annotations

import logging

from ai_agents.agents.project_creation_agent import ProjectCreationAgent
from ai_agents.tools._scope import get_acting_user, is_client

logger = logging.getLogger(__name__)


class ProjectIntakeAgent(ProjectCreationAgent):
    """CLIENT-facing project intake. Keeps the intake flow, locks client_id."""

    agent_name = "project_intake"

    def get_llm_decision(self, user_message: str, state: dict) -> dict:
        # Force client context to the acting user for CLIENT sessions. The
        # inner professional-manager agent uses `user_id` from state as the
        # created-project's owner, so this is the single checkpoint that
        # makes the identity tamper-proof for CLIENTs.
        acting = get_acting_user()
        if is_client(acting):
            state = dict(state)
            state["user_id"] = acting.id
            # Name is only used for friendly greeting/display; safe to push
            state["user_name"] = getattr(acting, "name", "") or acting.email
            # Drop any LLM-planted client_id in agent_context — the project
            # service reads user_id, but be defensive against future code
            # paths that might read agent_context.
            ctx = dict(state.get("agent_context") or {})
            ctx["client_id"] = acting.id
            ctx["client_name"] = state["user_name"]
            state["agent_context"] = ctx

        return super().get_llm_decision(user_message, state)
