"""
Shortcut Routing — bypass the supervisor LLM call for common intents.

Pattern-matches user messages to (agent_name, workflow_id) tuples.
Falls back to supervisor if no pattern matches.
"""

import re
from typing import Optional

# Each entry: (compiled_regex, agent_name, workflow_id_or_None)
_SHORTCUT_PATTERNS: list[tuple[re.Pattern, str, str | None]] = [
    # Task creation / management
    (
        re.compile(r"\b(create|add|new)\b.+\btask\b", re.I),
        "task_management",
        "create_task",
    ),
    (re.compile(r"\btask\b.+\b(for|in|on)\b", re.I), "task_management", None),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\btasks?\b", re.I),
        "task_management",
        None,
    ),
    (re.compile(r"\b(pending|overdue|my)\b\s+tasks?\b", re.I), "task_management", None),
    (
        re.compile(r"\btask\s+(stats|statistics|analytics|workload)\b", re.I),
        "task_management",
        None,
    ),
    (
        re.compile(r"\b(assign|update|change)\b.+\btask\b", re.I),
        "task_management",
        None,
    ),
    # Client management
    (
        re.compile(r"\b(create|add|new)\b.+\bclient\b", re.I),
        "client_management",
        "create_client",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bclients?\b", re.I),
        "client_management",
        None,
    ),
    (
        re.compile(r"\b(update|change|edit)\b.+\bclient\b", re.I),
        "client_management",
        None,
    ),
    (
        re.compile(r"\bclient\s+(stats|statistics|details|info)\b", re.I),
        "client_management",
        None,
    ),
    # Project management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bprojects?\b", re.I),
        "project_management",
        None,
    ),
    (
        re.compile(r"\bproject\s+(stats|statistics|details|status)\b", re.I),
        "project_management",
        None,
    ),
    (
        re.compile(r"\b(update|change)\b.+\bproject\s+status\b", re.I),
        "project_management",
        None,
    ),
    # Order management
    (re.compile(r"\b(create|add|new)\b.+\border\b", re.I), "order_management", None),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\borders?\b", re.I),
        "order_management",
        None,
    ),
    (
        re.compile(r"\border\s+(stats|statistics|details|status)\b", re.I),
        "order_management",
        None,
    ),
    # Email management
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bemails?\b", re.I),
        "email_management",
        None,
    ),
    (
        re.compile(r"\bemail\s+(thread|threads|from|about)\b", re.I),
        "email_management",
        None,
    ),
    (re.compile(r"\b(recent|latest)\s+emails?\b", re.I), "email_management", None),
    (re.compile(r"\battachments?\s+(from|for|in)\b", re.I), "email_management", None),
    # Task generation
    (
        re.compile(r"\b(generate|break\s*down|bulk)\b.+\btasks?\b", re.I),
        "task_generator",
        None,
    ),
    # Opportunity management
    (
        re.compile(r"\b(create|add|log|new)\b.+\bopportunity\b", re.I),
        "opportunity_management",
        "create_opportunity",
    ),
    (
        re.compile(r"\b(search|find|show|list|get)\b.+\bopportunit", re.I),
        "opportunity_management",
        None,
    ),
    (
        re.compile(r"\bqualify\b.+\bopportunity\b", re.I),
        "opportunity_management",
        "qualify_opportunity",
    ),
    (
        re.compile(r"\bOPP-\d+\b", re.I),
        "opportunity_management",
        None,
    ),
    (
        re.compile(r"\bconvert\b.+\bopportunity\b", re.I),
        "opportunity_management",
        None,
    ),
    # Proposal management
    (
        re.compile(r"\b(show|get|view)\b.+\bproposal\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\b(revise|revision|update|new\s+version)\b.+\bproposal\b", re.I),
        "proposal_management",
        "prepare_proposal",
    ),
    (
        re.compile(r"\b(approve|reject)\b.+\bproposal\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bproposal\s+(ready|readiness|checklist|versions?)\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bcompare\b.+\bproposal\b", re.I),
        "proposal_management",
        None,
    ),
    (
        re.compile(r"\bpricing\s+reference\b", re.I),
        "proposal_management",
        None,
    ),
]


def match_shortcut(user_message: str) -> Optional[tuple[str, str | None]]:
    """
    Try to match a user message to a shortcut route.

    Returns:
        (agent_name, workflow_id) if matched, None otherwise.
    """
    message = user_message.strip()
    if not message:
        return None

    for pattern, agent_name, workflow_id in _SHORTCUT_PATTERNS:
        if pattern.search(message):
            return (agent_name, workflow_id)

    return None
