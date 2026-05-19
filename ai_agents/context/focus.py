"""
Focus Context management for shared agent state.

Provides utilities for building, merging, and rendering the shared
focus context that tracks active client/project/order/task across agents.

The focus context lives at state["agent_context"]["focus"] and is
automatically updated when tools return _context_update.

Cross-session continuity: on new session start, focus is seeded from
UserContext.last_active (entries marked seeded=True). Once a tool
confirms the entity, _context_update overwrites the seeded entry with
a confirmed one.
"""

from datetime import datetime, timezone


# Valid focus entity types
FOCUS_ENTITY_TYPES = {"client", "project", "order", "task"}

# Required fields per entity type
FOCUS_REQUIRED_FIELDS = {
    "client": ["id", "name"],
    "project": ["id", "name", "code"],
    "order": ["id"],
    "task": ["id", "name"],
}

# Optional fields per entity type
FOCUS_OPTIONAL_FIELDS = {
    "client": ["code", "email"],
    "project": ["status", "client_id", "client_name"],
    "order": ["code", "status", "client_id", "project_id"],
    "task": ["status", "project_id", "project_code", "assignee_id"],
}


def seed_focus_from_last_active(focus: dict, last_active: dict) -> dict:
    """
    Fill empty focus slots with last-session data from UserContext.last_active.

    Only fills slots that are not yet confirmed in the current session.
    Seeded entries are marked with seeded=True so prompts can distinguish
    "confirmed this session" from "carried from last session".

    Args:
        focus: Current session focus (may be empty for new sessions).
        last_active: Dict from UserContextService.get_last_active().

    Returns:
        Merged focus with gaps filled from last_active.
    """
    if not last_active:
        return focus

    merged = dict(focus)
    for entity_type, entity_data in last_active.items():
        if entity_type not in FOCUS_ENTITY_TYPES:
            continue
        if not isinstance(entity_data, dict):
            continue
        # Only seed if not already confirmed in this session
        if entity_type not in merged:
            entry = dict(entity_data)
            entry["seeded"] = True  # flag: from last session, not confirmed this session
            merged[entity_type] = entry

    return merged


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

        # Build the focus entry with only allowed fields (never include seeded flag)
        allowed = required + FOCUS_OPTIONAL_FIELDS.get(entity_type, [])
        entry = {k: v for k, v in entity_data.items() if k in allowed and v is not None}
        entry["updated_at"] = now
        entry["updated_by"] = updated_by
        # Confirmed by a tool — no seeded flag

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


def _render_entity(entity_type: str, data: dict) -> str:
    """Render a single focus entity as a compact string."""
    if entity_type == "client":
        parts = []
        if data.get("id"):
            parts.append(f"ID: {data['id']}")
        if data.get("name"):
            parts.append(f"Name: {data['name']}")
        if data.get("code"):
            parts.append(f"Code: {data['code']}")
        return f"  Client: {', '.join(parts)}" if parts else ""
    elif entity_type == "project":
        parts = []
        if data.get("id"):
            parts.append(f"ID: {data['id']}")
        if data.get("name"):
            parts.append(f"Name: {data['name']}")
        elif data.get("code"):
            pass  # code added below
        if data.get("code"):
            parts.append(f"Code: {data['code']}")
        if data.get("status"):
            parts.append(f"Status: {data['status']}")
        if data.get("client_name"):
            parts.append(f"Client: {data['client_name']}")
        return f"  Project: {', '.join(parts)}" if parts else ""
    elif entity_type == "order":
        parts = []
        if data.get("id"):
            parts.append(f"ID: {data['id']}")
        if data.get("code"):
            parts.append(f"Code: {data['code']}")
        if data.get("status"):
            parts.append(f"Status: {data['status']}")
        return f"  Order: {', '.join(parts)}" if parts else ""
    elif entity_type == "task":
        parts = []
        if data.get("id"):
            parts.append(f"ID: {data['id']}")
        if data.get("name"):
            parts.append(f"Name: {data['name']}")
        if data.get("status"):
            parts.append(f"Status: {data['status']}")
        if data.get("project_code"):
            parts.append(f"Project: {data['project_code']}")
        return f"  Task: {', '.join(parts)}" if parts else ""
    return ""


def fetch_focus_badges(focus: dict) -> list[dict]:
    """
    Query open (unresolved) badges for entities currently in focus.

    Returns a list of lightweight dicts safe for prompt rendering.
    Returns empty list if no focused entities or on any DB error.
    """
    from django.contrib.contenttypes.models import ContentType  # noqa

    results: list[dict] = []

    _MODEL_MAP = {
        "project": ("project", "project"),
        "order": ("project", "clientorder"),
        "task": ("project", "task"),
        "client": ("client", "client"),
    }

    try:
        from ai_agents.models import Badge  # noqa

        for entity_type, (app_label, model_name) in _MODEL_MAP.items():
            entity = focus.get(entity_type)
            if not entity or not entity.get("id"):
                continue
            try:
                ct = ContentType.objects.get(app_label=app_label, model=model_name)
                badges = Badge.objects.filter(
                    content_type=ct,
                    object_id=entity["id"],
                    resolved_at__isnull=True,
                ).values("id", "badge_type", "description", "rule_key")[:10]
                for b in badges:
                    results.append(
                        {
                            "entity_type": entity_type,
                            "entity_id": entity["id"],
                            **b,
                        }
                    )
            except Exception:
                continue
    except Exception:
        pass

    return results


def format_badges_for_prompt(badges: list[dict]) -> str:
    """Render active badges as a compact prompt section."""
    if not badges:
        return ""
    lines = []
    for b in badges:
        label = f"[{b.get('badge_type', '?').upper()}]"
        entity = f"{b.get('entity_type', '')}:{b.get('entity_id', '')}"
        desc = b.get("description", b.get("rule_key", ""))
        lines.append(f"  {label} {entity} — {desc}")
    return "**Active Badges (open issues):**\n" + "\n".join(lines)


def format_focus_for_prompt(
    focus: dict,
    user_context: list | None = None,
    badges: list | None = None,
) -> str:
    """
    Render focus context as a readable string for agent system prompts.

    Entries confirmed in this session appear under "Current Focus".
    Entries seeded from a previous session appear under "Last session context"
    — the AI can reference these as hints without assuming they're still active.

    Optionally include user_context (persisted user preferences, etc.).
    Optionally include badges (open badge alerts on focused entities).

    Returns empty string if no focus and no user_context is set.
    """
    confirmed_lines = []
    seeded_lines = []

    for entity_type in ("client", "project", "order", "task"):
        if entity_type not in focus:
            continue
        data = focus[entity_type]
        line = _render_entity(entity_type, data)
        if not line:
            continue
        if data.get("seeded"):
            seeded_lines.append(line)
        else:
            confirmed_lines.append(line)

    uc_section = format_user_context_for_prompt(user_context or [])
    badge_section = format_badges_for_prompt(badges or [])

    parts = []

    # Handoff context — show first so agent reads it before deciding on tools
    handoff_summary = focus.get("_handoff_summary")
    handoff_from = focus.get("_handoff_from")
    if handoff_summary:
        header = f"**Handoff from {handoff_from}:**" if handoff_from else "**Handoff context:**"
        parts.append(
            f"{header}\n{handoff_summary}\n"
            "Use the entities above and this summary — do NOT re-fetch data you already have."
        )

    if confirmed_lines:
        parts.append("**Current Focus (this session):**\n" + "\n".join(confirmed_lines))
    if seeded_lines:
        parts.append(
            "**Last session context (auto-loaded — confirm before acting):**\n"
            + "\n".join(seeded_lines)
        )
    if badge_section:
        parts.append(badge_section)
    if uc_section:
        parts.append(uc_section)
    return "\n\n".join(parts) if parts else ""
