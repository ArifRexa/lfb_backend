"""
Focus Context management for shared agent state.

Provides utilities for building, merging, and rendering the shared
focus context that tracks active client/project/order across agents.

The focus context lives at state["agent_context"]["focus"] and is
automatically updated by the consumer when tools return _context_update.
"""

from datetime import datetime, timezone


# Valid focus entity types
FOCUS_ENTITY_TYPES = {"client", "project", "order"}

# Required fields per entity type
FOCUS_REQUIRED_FIELDS = {
    "client": ["id", "name"],
    "project": ["id", "name", "code"],
    "order": ["id"],
}

# Optional fields per entity type
FOCUS_OPTIONAL_FIELDS = {
    "client": ["code", "email"],
    "project": ["status", "client_id"],
    "order": ["code", "status", "client_id", "project_id"],
}


def merge_context_update(
    existing_focus: dict,
    update: dict,
    updated_by: str = "unknown",
) -> dict:
    """
    Merge a _context_update dict into existing focus context.

    Args:
        existing_focus: Current focus dict (may be empty).
        update: The _context_update dict from a tool result.
        updated_by: Name of the agent that triggered this update.

    Returns:
        New focus dict with updates merged in.
    """
    focus = dict(existing_focus)
    now = datetime.now(timezone.utc).isoformat()

    for entity_type, entity_data in update.items():
        if entity_type not in FOCUS_ENTITY_TYPES:
            continue
        if not isinstance(entity_data, dict):
            continue

        # Validate required fields
        required = FOCUS_REQUIRED_FIELDS.get(entity_type, [])
        if not all(entity_data.get(f) for f in required):
            continue

        # Build the focus entry with only allowed fields
        allowed = required + FOCUS_OPTIONAL_FIELDS.get(entity_type, [])
        entry = {
            k: v for k, v in entity_data.items()
            if k in allowed and v is not None
        }
        entry["updated_at"] = now
        entry["updated_by"] = updated_by

        focus[entity_type] = entry

    return focus


def _humanize_key(key: str) -> str:
    """Convert key to human-readable label (e.g. project_codes -> Project codes)."""
    return key.replace("_", " ").title()


def format_user_context_for_prompt(user_context: list) -> str:
    """
    Render user context for agent system prompts. Generic for all context keys.
    Minimal, token-efficient format.
    """
    if not user_context:
        return ""
    lines = []
    for item in user_context:
        if not isinstance(item, dict):
            continue
        t = item.get("type")
        data = item.get("data")
        if not t:
            continue
        label = _humanize_key(t)
        if isinstance(data, dict) and data:
            pairs = [f"{k}→{v}" for k, v in list(data.items())[:10]]
            lines.append(f"  {label}: {', '.join(pairs)}")
        elif data is not None and data != "":
            lines.append(f"  {label}: {data}")
    if not lines:
        return ""
    return "**User Context (persisted):**\n" + "\n".join(lines)


def format_focus_for_prompt(focus: dict, user_context: list | None = None) -> str:
    """
    Render focus context as a readable string for agent system prompts.
    Optionally include user_context (persisted user preferences, etc.).

    Returns empty string if no focus and no user_context is set.
    """
    focus_lines = []
    if focus:
        if "client" in focus:
            c = focus["client"]
            parts = [f"ID: {c['id']}", f"Name: {c['name']}"]
            if c.get("code"):
                parts.append(f"Code: {c['code']}")
            focus_lines.append(f"  Client: {', '.join(parts)}")

        if "project" in focus:
            p = focus["project"]
            parts = [f"ID: {p['id']}", f"Name: {p['name']}"]
            if p.get("code"):
                parts.append(f"Code: {p['code']}")
            if p.get("status"):
                parts.append(f"Status: {p['status']}")
            focus_lines.append(f"  Project: {', '.join(parts)}")

        if "order" in focus:
            o = focus["order"]
            parts = [f"ID: {o['id']}"]
            if o.get("code"):
                parts.append(f"Code: {o['code']}")
            if o.get("status"):
                parts.append(f"Status: {o['status']}")
            focus_lines.append(f"  Order: {', '.join(parts)}")

    uc_section = format_user_context_for_prompt(user_context or [])

    parts = []
    if focus_lines:
        parts.append("**Current Focus (shared context):**\n" + "\n".join(focus_lines))
    if uc_section:
        parts.append(uc_section)
    return "\n\n".join(parts) if parts else ""
