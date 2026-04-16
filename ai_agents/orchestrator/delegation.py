"""
Delegation Protocol — allows agents to delegate sub-tasks to other agents
with automatic return-to-parent support via a delegation stack.

Design:
- An agent signals delegation by returning done=True with done_reason="delegate"
  and done_data={"delegate_to": "agent_name", "context": "what to do"}
- The orchestrator pushes the current agent onto the delegation stack
- The delegated agent handles the request with the provided context
- After completion, the orchestrator pops the stack and resumes the parent agent
- Focus context (client_id, project_id, etc.) flows from child back to parent

Stack-based delegation supports nesting (A -> B -> C -> B -> A) up to MAX_DEPTH.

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

# Maximum delegation nesting depth to prevent infinite loops
MAX_DELEGATION_DEPTH = 4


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


# ---------------------------------------------------------------------------
# Delegation Stack Management
# ---------------------------------------------------------------------------


def push_delegation(
    agent_context: dict,
    parent_agent: str,
    original_user_message: str,
    task_description: str = "",
) -> dict:
    """
    Push the current (parent) agent onto the delegation stack before routing
    to a child agent. Returns the updated agent_context.

    Args:
        agent_context: Current session agent_context dict
        parent_agent: Name of the agent being interrupted (the parent)
        original_user_message: The user message that triggered the parent agent
        task_description: Brief description of what the parent was doing
    """
    stack = agent_context.get("delegation_stack", [])

    if len(stack) >= MAX_DELEGATION_DEPTH:
        logger.warning(
            "Delegation stack depth limit reached (%d). Not pushing '%s'.",
            MAX_DELEGATION_DEPTH,
            parent_agent,
        )
        return agent_context

    frame = {
        "agent_name": parent_agent,
        "original_user_message": original_user_message,
        "task_description": task_description,
    }
    stack.append(frame)
    agent_context["delegation_stack"] = stack

    logger.info(
        "Pushed '%s' onto delegation stack (depth=%d): %s",
        parent_agent,
        len(stack),
        task_description[:80] if task_description else "(no description)",
    )
    return agent_context


def pop_delegation(agent_context: dict) -> tuple[dict | None, dict]:
    """
    Pop the top frame from the delegation stack (the parent agent to resume).

    Returns:
        (frame_or_none, updated_agent_context)
        - frame: {"agent_name": str, "original_user_message": str, "task_description": str}
          or None if stack is empty
    """
    stack = agent_context.get("delegation_stack", [])

    if not stack:
        return None, agent_context

    frame = stack.pop()
    agent_context["delegation_stack"] = stack

    logger.info(
        "Popped '%s' from delegation stack (depth now=%d)",
        frame.get("agent_name", "?"),
        len(stack),
    )
    return frame, agent_context


def peek_delegation(agent_context: dict) -> dict | None:
    """
    Peek at the top of the delegation stack without popping.

    Returns:
        The top frame dict, or None if stack is empty.
    """
    stack = agent_context.get("delegation_stack", [])
    return stack[-1] if stack else None


def has_parent(agent_context: dict) -> bool:
    """Check if there is a parent agent waiting on the delegation stack."""
    stack = agent_context.get("delegation_stack", [])
    return len(stack) > 0


def clear_delegation_stack(agent_context: dict) -> dict:
    """Clear the entire delegation stack (e.g., on cancel)."""
    agent_context["delegation_stack"] = []
    return agent_context


def delegation_depth(agent_context: dict) -> int:
    """Return the current delegation stack depth."""
    return len(agent_context.get("delegation_stack", []))
