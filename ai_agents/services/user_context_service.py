"""
User Context Service

Manages per-user context store for AI agents. One row per user; minimal JSON storage.
Generic key-value store for any user-related context usable across sessions.
"""

from typing import Any

from ai_agents.models import UserContext


class UserContextService:
    """
    Service class for managing user context operations.
    Encapsulates all user context CRUD operations in a single, testable interface.
    """

    # Project code preference methods
    PROJECT_CODES_KEY = "project_codes"

    # Cross-session last-active entities (client, project, order, task)
    LAST_ACTIVE_KEY = "last_active"

    def __init__(self, user_id: int):
        """
        Initialize service for a specific user.

        Args:
            user_id: The user ID to manage context for
        """
        self.user_id = user_id

    def get_context(self) -> dict[str, Any]:
        """Fetch user context or return empty dict."""
        try:
            ctx = UserContext.objects.get(user_id=self.user_id)
            return ctx.context_data or {}
        except UserContext.DoesNotExist:
            return {}

    def get_value(self, key: str, default: Any = None) -> Any:
        """Get value for key from user context."""
        data = self.get_context()
        return data.get(key, default)

    def set_value(self, key: str, value: Any) -> None:
        """Set value for key in user context."""
        obj, _ = UserContext.objects.get_or_create(
            user_id=self.user_id,
            defaults={"context_data": {}},
        )
        data = dict(obj.context_data or {})
        data[key] = value
        obj.context_data = data
        obj.save(update_fields=["context_data", "updated_at"])

    def get_subvalue(self, key: str, subkey: str, default: Any = None) -> Any:
        """Get subvalue from nested dict at context_data[key][subkey]."""
        parent = self.get_value(key)
        if not isinstance(parent, dict):
            return default
        return parent.get(subkey, default)

    def set_subvalue(self, key: str, subkey: str, value: Any) -> None:
        """Set subvalue in nested dict at context_data[key][subkey]."""
        obj, _ = UserContext.objects.get_or_create(
            user_id=self.user_id,
            defaults={"context_data": {}},
        )
        data = dict(obj.context_data or {})
        parent = data.get(key, {})
        if not isinstance(parent, dict):
            parent = {}
        parent = dict(parent)
        parent[subkey] = value
        data[key] = parent
        obj.context_data = data
        obj.save(update_fields=["context_data", "updated_at"])

    def rename_subkey(
        self, key: str, old_subkey: str, new_subkey: str
    ) -> dict[str, Any]:
        """
        Rename subkey in nested dict. Returns result dict with updated/error info.
        """
        obj = UserContext.objects.filter(user_id=self.user_id).first()
        if not obj:
            return {"error": "No user context found", "updated": False}

        data = dict(obj.context_data or {})
        parent = dict(data.get(key) or {})

        if old_subkey not in parent:
            return {"error": f"Subkey '{old_subkey}' not found", "updated": False}

        value = parent.pop(old_subkey)
        parent[new_subkey] = value
        data[key] = parent
        obj.context_data = data
        obj.save(update_fields=["context_data", "updated_at"])
        return {"updated": True, "old_subkey": old_subkey, "new_subkey": new_subkey}

    def update_last_active(self, entity_type: str, data: dict) -> None:
        """
        Persist last-active entity for cross-session continuity.

        Called automatically when focus changes (no HITL needed).
        Stored at context_data["last_active"][entity_type].

        Args:
            entity_type: One of "client", "project", "order", "task"
            data: Entity fields to store (id, name, code, status, etc.)
        """
        from datetime import datetime, timezone

        entry = {k: v for k, v in data.items() if k not in ("seeded", "updated_by")}
        entry["saved_at"] = datetime.now(timezone.utc).isoformat()
        self.set_subvalue(self.LAST_ACTIVE_KEY, entity_type, entry)

    def get_last_active(self) -> dict[str, Any]:
        """
        Return the last-active entities dict for seeding a new session's focus.

        Returns dict like: {"client": {...}, "project": {...}, ...}
        """
        result = self.get_value(self.LAST_ACTIVE_KEY, {})
        return result if isinstance(result, dict) else {}

    # Key for recent session summaries (cross-session memory)
    SESSION_SUMMARIES_KEY = "session_summaries"
    MAX_SESSION_SUMMARIES = 5

    def save_session_summary(self, summary: str, topics: list[str]) -> None:
        """
        Persist a brief summary of what was discussed in a session.
        Keeps the last MAX_SESSION_SUMMARIES entries, oldest dropped first.
        """
        from datetime import datetime, timezone

        obj, _ = UserContext.objects.get_or_create(
            user_id=self.user_id,
            defaults={"context_data": {}},
        )
        data = dict(obj.context_data or {})
        summaries = list(data.get(self.SESSION_SUMMARIES_KEY) or [])
        summaries.append({
            "summary": summary[:500],
            "topics": topics[:10],
            "saved_at": datetime.now(timezone.utc).isoformat(),
        })
        # Keep only the most recent N
        data[self.SESSION_SUMMARIES_KEY] = summaries[-self.MAX_SESSION_SUMMARIES:]
        obj.context_data = data
        obj.save(update_fields=["context_data", "updated_at"])

    def get_recent_session_summaries(self) -> list[dict[str, Any]]:
        """Return recent session summaries for AI context injection."""
        summaries = self.get_value(self.SESSION_SUMMARIES_KEY, [])
        return summaries if isinstance(summaries, list) else []

    def get_context_for_ai(self) -> list[dict[str, Any]]:
        """Format user context for AI prompt injection. Returns list of {type, data}.
        Excludes last_active (handled separately via seed_focus_from_last_active)."""
        data = self.get_context()
        return [
            {"type": k, "data": v}
            for k, v in data.items()
            if v is not None and v != {} and k != self.LAST_ACTIVE_KEY
        ]
