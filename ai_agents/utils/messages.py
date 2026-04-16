"""
Shared message utilities for AI agents.

Provides message sanitization to ensure valid OpenAI message format
across all agents that interact with the LLM.
"""

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)


def sanitize_messages(messages: list) -> list:
    """
    Sanitize message history to ensure valid OpenAI format.

    OpenAI requires that every ToolMessage must immediately follow an AIMessage
    with tool_calls. This function removes orphaned tool messages and ensures
    proper message ordering.

    Strategy:
    1. First pass: identify valid tool_call_id to AIMessage mapping
    2. Second pass: keep only valid messages (non-orphaned tool messages)

    Args:
        messages: List of LangChain message objects

    Returns:
        Sanitized list of messages with orphaned ToolMessages removed
    """
    if not messages:
        return []

    # First pass: build map of tool_call_id -> AIMessage index
    valid_tool_call_ids = {}
    for i, msg in enumerate(messages):
        if isinstance(msg, AIMessage) and hasattr(msg, "tool_calls") and msg.tool_calls:
            for tc in msg.tool_calls:
                tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                if tc_id:
                    valid_tool_call_ids[tc_id] = i

    # Second pass: filter messages, keeping valid ones in order
    sanitized = []

    for i, msg in enumerate(messages):
        if isinstance(msg, SystemMessage):
            sanitized.append(msg)
        elif isinstance(msg, HumanMessage):
            sanitized.append(msg)
        elif isinstance(msg, AIMessage):
            sanitized.append(msg)
        elif isinstance(msg, ToolMessage):
            # Only include if:
            # 1. It has a tool_call_id
            # 2. That ID is in our valid_tool_call_ids map
            # 3. The corresponding AIMessage is already in sanitized
            tool_call_id = getattr(msg, "tool_call_id", None)
            if tool_call_id and tool_call_id in valid_tool_call_ids:
                # Check if the corresponding AI message is in sanitized
                ai_msg_in_sanitized = False
                for s_msg in sanitized:
                    if isinstance(s_msg, AIMessage) and hasattr(s_msg, "tool_calls"):
                        for tc in (s_msg.tool_calls or []):
                            tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                            if tc_id == tool_call_id:
                                ai_msg_in_sanitized = True
                                break
                    if ai_msg_in_sanitized:
                        break

                if ai_msg_in_sanitized:
                    sanitized.append(msg)
            # Skip orphaned tool messages
        else:
            # Keep other message types
            sanitized.append(msg)

    return sanitized


# Centralized history-window limits.
# Tuned for claude-opus-4-6 (1M context). Raise/lower here to affect all agents.
# - MAX_HISTORY_DEFAULT:    initial LLM call (routing / first decision)
# - MAX_HISTORY_WITH_TOOLS: follow-up LLM call after tool execution
#   (needs more room because tool results add messages)
MAX_HISTORY_DEFAULT = 100
MAX_HISTORY_WITH_TOOLS = 150


def limit_message_history(messages: list, max_messages: int = MAX_HISTORY_DEFAULT) -> list:
    """
    Limit message history to prevent token overflow.

    Keeps the system prompt (if present) plus the last N messages.

    Args:
        messages: List of LangChain message objects
        max_messages: Maximum number of non-system messages to keep

    Returns:
        Trimmed list of messages
    """
    if len(messages) <= max_messages + 1:
        return messages

    system_msg = messages[0] if messages and isinstance(messages[0], SystemMessage) else None
    recent_messages = messages[-max_messages:]

    if system_msg:
        return [system_msg] + recent_messages
    return recent_messages
