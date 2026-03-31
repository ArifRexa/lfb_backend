"""
Delegation Protocol — allows agents to delegate sub-tasks to other agents.

Design:
- An agent signals delegation by returning done=True with done_reason="delegate"
  and done_data={"delegate_to": "agent_name", "context": "what to do"}
- The orchestrator catches this in _handle_agent_done and re-routes
- The delegated agent handles the request with the provided context
- After completion, control does NOT return to the original agent (flat delegation)

This is intentionally simple. We don't need a stack-based delegation system.
The existing wrong_domain pattern already handles most re-routing. This adds
explicit "I know who should handle this" delegation.

Usage in agent _classify_response:
    if "[DELEGATE:" in content:
        # Parse: [DELEGATE:task_management] Create a task for...
        return {
            "response_type": "done",
            "done": True,
            "done_reason": "delegate",
            "done_data": {"delegate_to": agent_name, "context": context_message},
            ...
        }
"""

import logging
import re

logger = logging.getLogger(__name__)

# Pattern: [DELEGATE:agent_name] optional context message
DELEGATION_PATTERN = re.compile(r"\[DELEGATE:(\w+)\]\s*(.*)", re.DOTALL)


def parse_delegation(content: str) -> tuple[str | None, str | None, str]:
    """
    Parse delegation markers from agent response content.

    Returns:
        (delegate_to, context, cleaned_content)
        - delegate_to: agent name to delegate to, or None
        - context: the message/context to pass, or None
        - cleaned_content: content with delegation marker removed
    """
    match = DELEGATION_PATTERN.search(content)
    if not match:
        return None, None, content

    agent_name = match.group(1).strip()
    context = match.group(2).strip() or None

    # Remove the delegation marker from content
    cleaned = content[:match.start()].strip()

    return agent_name, context, cleaned


def is_delegation(decision: dict) -> bool:
    """Check if a decision contains a delegation signal."""
    return (
        decision.get("done") is True
        and decision.get("done_reason") == "delegate"
        and decision.get("done_data", {}).get("delegate_to")
    )


def get_delegation_target(decision: dict) -> tuple[str, str]:
    """
    Extract delegation target and context from a decision.

    Returns:
        (agent_name, context_message)
    """
    data = decision.get("done_data", {})
    return data.get("delegate_to", ""), data.get("context", "")
