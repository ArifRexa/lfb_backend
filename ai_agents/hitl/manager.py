"""
HITL Manager

Manages pending approvals for tool operations.
Stores pending operations and handles approve/reject flow.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import requires_approval


@dataclass
class PendingApproval:
    """Represents a pending operation awaiting user approval."""

    id: str
    tool_name: str
    tool_args: dict
    description: str
    created_at: datetime = field(default_factory=datetime.now)

    # For display to user
    summary: str = ""
    details: dict = field(default_factory=dict)

    # Status
    status: str = "pending"  # pending, approved, rejected, expired

    def to_dict(self) -> dict:
        """Convert to dict for JSON serialization."""
        return {
            "id": self.id,
            "tool_name": self.tool_name,
            "tool_args": self.tool_args,
            "description": self.description,
            "summary": self.summary,
            "details": self.details,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
        }


class HITLManager:
    """
    Manages Human-in-the-Loop approval workflow.

    Usage:
        manager = HITLManager()

        # Before executing a tool
        if manager.needs_approval(tool_name):
            pending = manager.create_pending(tool_name, tool_args, description)
            # Send pending.to_dict() to user for approval
            return

        # When user responds
        if user_approved:
            pending = manager.approve(pending_id)
            # Now execute the tool
        else:
            manager.reject(pending_id, reason)
    """

    def __init__(self):
        self._pending: dict[str, PendingApproval] = {}

    def needs_approval(self, tool_name: str) -> bool:
        """Check if tool requires approval."""
        return requires_approval(tool_name)

    def create_pending(
        self,
        tool_name: str,
        tool_args: dict,
        description: str = "",
        summary: str = "",
        details: dict = None,
    ) -> PendingApproval:
        """
        Create a pending approval request.

        Args:
            tool_name: Name of the tool to execute
            tool_args: Arguments for the tool
            description: Human-readable description of what will happen
            summary: Short summary for display
            details: Detailed breakdown for user review

        Returns:
            PendingApproval object
        """
        pending_id = str(uuid.uuid4())[:8]

        # Auto-generate description if not provided
        if not description:
            description = self._generate_description(tool_name, tool_args)

        if not summary:
            summary = self._generate_summary(tool_name, tool_args)

        pending = PendingApproval(
            id=pending_id,
            tool_name=tool_name,
            tool_args=tool_args,
            description=description,
            summary=summary,
            details=details or tool_args,
        )

        self._pending[pending_id] = pending
        return pending

    def get_pending(self, pending_id: str) -> PendingApproval | None:
        """Get a pending approval by ID."""
        return self._pending.get(pending_id)

    def approve(self, pending_id: str) -> PendingApproval | None:
        """
        Approve a pending operation.

        Returns the PendingApproval with updated status, or None if not found.
        """
        pending = self._pending.get(pending_id)
        if pending:
            pending.status = "approved"
        return pending

    def reject(self, pending_id: str, reason: str = "") -> PendingApproval | None:
        """
        Reject a pending operation.

        Returns the PendingApproval with updated status, or None if not found.
        """
        pending = self._pending.get(pending_id)
        if pending:
            pending.status = "rejected"
            pending.details["rejection_reason"] = reason
        return pending

    def clear_pending(self, pending_id: str) -> None:
        """Remove a pending approval (after execution or rejection)."""
        self._pending.pop(pending_id, None)

    def get_all_pending(self) -> list[PendingApproval]:
        """Get all pending approvals."""
        return [p for p in self._pending.values() if p.status == "pending"]

    # -------------------------------------------------------------------------
    # Auto-generation helpers
    # -------------------------------------------------------------------------

    def _generate_description(self, tool_name: str, tool_args: dict) -> str:
        """Generate human-readable description of the operation."""
        # Normalize tool name
        name = tool_name.lower().replace("_", " ").replace("tool", "").strip()

        # Build description based on common patterns
        if "create" in name:
            entity = name.replace("create", "").strip()
            return f"Create a new {entity}"

        elif "update" in name:
            entity = name.replace("update", "").strip()
            entity_id = tool_args.get("id") or tool_args.get(f"{entity}_id", "")
            return f"Update {entity} {entity_id}"

        elif "delete" in name or "cancel" in name:
            entity = name.replace("delete", "").replace("cancel", "").strip()
            entity_id = tool_args.get("id") or tool_args.get(f"{entity}_id", "")
            return f"Delete/Cancel {entity} {entity_id}"

        elif "assign" in name:
            return f"Assign {tool_args.get('assignee', 'someone')}"

        elif "send" in name:
            return f"Send {name.replace('send', '').strip()}"

        return f"Execute {name}"

    def _generate_summary(self, tool_name: str, tool_args: dict) -> str:
        """Generate short summary for display."""
        name = tool_name.lower().replace("_", " ").replace("tool", "").strip()

        # Extract key info
        title = tool_args.get("title") or tool_args.get("name") or ""
        entity_id = tool_args.get("id") or tool_args.get("project_id") or ""

        if title:
            return f"{name.title()}: {title}"
        elif entity_id:
            return f"{name.title()} #{entity_id}"

        return name.title()


# Convenience function for quick checks
def check_approval_needed(tool_name: str, tool_args: dict) -> dict | None:
    """
    Quick check if approval is needed and return approval request if so.

    Returns:
        dict with approval request data if needed, None otherwise
    """
    if not requires_approval(tool_name):
        return None

    manager = HITLManager()
    pending = manager.create_pending(tool_name, tool_args)
    return pending.to_dict()
