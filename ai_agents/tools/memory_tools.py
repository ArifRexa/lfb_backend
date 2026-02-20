"""
Memory tools for AI agents.

Provides tools for persisting user preferences and context
across sessions via UserContext.
"""

from typing import Any, Dict, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool


class RememberPreferenceInput(BaseModel):
    key: str = Field(description="Short label for the preference (e.g. 'default_priority', 'preferred_format')")
    value: str = Field(description="The value to remember")
    user_id: Optional[int] = Field(default=None, description="Auto-injected by consumer")


class RememberPreferenceTool(BaseTool):
    """Save a user preference for future conversations."""

    name: str = "remember_preference"
    description: str = (
        "Save a user preference or important detail for future sessions. "
        "Use when user says 'always...', 'I prefer...', 'remember that...', "
        "or when you learn something important about their workflow. "
        "Examples: preferred formats, default values, naming conventions."
    )
    args_schema: Type[BaseModel] = RememberPreferenceInput

    def _run(self, key: str, value: str, user_id: int = None) -> Dict[str, Any]:
        if not user_id:
            return {"error": "User context not available"}

        from ai_agents.services.user_context_service import UserContextService
        service = UserContextService(user_id)
        service.set_subvalue("preferences", key, value)
        return {
            "saved": True,
            "key": key,
            "value": value,
            "message": f"Preference '{key}' saved for future sessions.",
        }


class GetRecentEmailsInput(BaseModel):
    limit: int = Field(default=10, description="Maximum emails to return (default 10)")


class GetRecentEmailsTool(BaseTool):
    """Get recent emails across all projects."""

    name: str = "get_recent_emails"
    description: str = (
        "Get the most recent emails across all projects. "
        "Shows newest emails first with subject, sender, and project link. "
        "Use when user asks 'any new emails?', 'recent emails', 'what came in?'."
    )
    args_schema: Type[BaseModel] = GetRecentEmailsInput

    def _run(self, limit: int = 10) -> Dict[str, Any]:
        from integration.models import GmailEmail

        emails = (
            GmailEmail.objects.filter(is_active=True)
            .select_related("client", "project")
            .order_by("-received_at")[:min(limit, 20)]
        )

        emails_list = list(emails)
        return {
            "total": len(emails_list),
            "emails": [
                {
                    "email_id": e.id,   # DB primary key — use this for get_email_detail
                    "subject": e.subject,
                    "sender_email": e.sender_email,
                    "sender_name": e.sender_name,
                    "received_at": e.received_at.isoformat() if e.received_at else None,
                    "has_attachments": e.attachments_count > 0,
                    "project": {"id": e.project.id, "name": e.project.name} if e.project else None,
                    "client": {"id": e.client.id, "name": e.client.name} if e.client else None,
                    "is_processed": e.is_processed_by_ai,
                    "snippet": (e.body_text or "")[:150],
                }
                for e in emails_list
            ],
        }
