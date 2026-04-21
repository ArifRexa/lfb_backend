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


def _coerce_to_text(content) -> str:
    """Normalize LLM content to a plain string.

    Anthropic returns multi-part content as a list of blocks like
    ``[{"type": "text", "text": "..."}, {"type": "tool_use", ...}]`` while
    OpenAI usually returns a plain string. Callers that want to regex the
    body need a single string regardless of provider.

    Returns the concatenated text of all text blocks, or "" if nothing
    textual is present. Never raises.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                # Anthropic: {"type": "text", "text": "..."}
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            else:
                # Unknown block type (tool_use, image, etc.) — skip
                continue
        return "".join(parts)
    # Fallback: stringify so the regex below has SOMETHING to work with
    try:
        return str(content)
    except Exception:
        return ""


def parse_delegation(content) -> tuple[str | None, str | None, str]:
    """
    Parse delegation markers from agent response content.

    Accepts either a plain string (OpenAI-style) or a list of content
    blocks (Anthropic-style multi-part messages). Callers do not need to
    normalize first.

    Returns:
        (delegate_to, context, cleaned_content)
        - delegate_to: agent name to delegate to, or None
        - context: the message/context to pass, or None
        - cleaned_content: content with delegation marker removed (always
          a string)
    """
    text = _coerce_to_text(content)
    match = DELEGATION_PATTERN.search(text)
    if not match:
        return None, None, text

    agent_name = match.group(1).strip()
    context = match.group(2).strip() or None

    # Remove the delegation marker from content
    cleaned = text[:match.start()].strip()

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
