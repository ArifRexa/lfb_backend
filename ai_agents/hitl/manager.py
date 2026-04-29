"""
HITL Manager

DB-backed manager for pending approvals.
Uses BusinessOperation model for persistence so approvals survive
server restarts and reconnections.
"""

from typing import Any

from .config import requires_approval, TOOL_FIELD_SCHEMAS


class HITLManager:
    """
    Manages Human-in-the-Loop approval workflow using the database.

    All pending approvals are stored as BusinessOperation records with
    approval_status=PENDING. No in-memory state is kept.

    Usage:
        manager = HITLManager()

        # Check if tool needs approval
        if manager.needs_approval(tool_name):
            editable, read_only = manager.generate_editable_fields(tool_name, tool_args)
            operation = manager.create_pending_db(session, tool_name, tool_args, tool_call_id, user)
            # Send approval form to frontend
            return

        # When user responds -> handled by session manager's resolve_approval()
    """

    def needs_approval(self, tool_name: str, tool_args: dict = None) -> bool:
        """Check if tool requires approval."""
        return requires_approval(tool_name, tool_args)

    def _resolve_form_values(self, tool_name: str, tool_args: dict) -> dict:
        """Pre-fill the approval form from server-side state for tools that
        can't trust the LLM's args.

        This is the fix for the task_planner loop bug: the LLM was re-using
        the first task's name/description on every commit_next_draft_task
        call, so the user always saw "Discovery & Requirements" even when
        the server was about to commit task 3 ("Design & Build"). Pulling
        directly from the WorkflowDraft makes the form match reality.
        """
        if tool_name == "commit_next_draft_task":
            from ai_agents.services.task_planner import get_draft_task_form_args
            draft_id = tool_args.get("draft_id")
            if draft_id is not None:
                resolved = get_draft_task_form_args(
                    draft_id=int(draft_id),
                    draft_task_id=tool_args.get("draft_task_id"),
                )
                if resolved:
                    # Server values WIN over LLM-provided values, but keep
                    # any extra args the LLM passed (e.g. unknown keys we'd
                    # otherwise drop) so the schema layer still sees them.
                    return {**tool_args, **resolved}
        elif tool_name == "skip_draft_task":
            from ai_agents.services.task_planner import get_skip_form_preview
            draft_id = tool_args.get("draft_id")
            if draft_id is not None:
                preview = get_skip_form_preview(
                    draft_id=int(draft_id),
                    draft_task_id=tool_args.get("draft_task_id"),
                )
                if preview:
                    return {**tool_args, **preview}
        return tool_args

    def generate_editable_fields(
        self, tool_name: str, tool_args: dict
    ) -> tuple[dict, dict]:
        """
        Combine TOOL_FIELD_SCHEMAS with actual args to produce form fields.

        Returns:
            (editable_fields, read_only_fields)

            editable_fields: {
                "name": {"value": "Design Logo", "type": "text", "required": True, "label": "Task Name"},
                ...
            }
            read_only_fields: {"project_id": 42, ...}
        """
        # Some tools need server-resolved values for the form rather than
        # whatever the LLM happened to pass. Apply those overrides BEFORE
        # the schema/args merge below, so the user sees the truth.
        tool_args = self._resolve_form_values(tool_name, dict(tool_args))

        schema = TOOL_FIELD_SCHEMAS.get(tool_name, {})
        editable_schema = schema.get("editable", {})
        read_only_keys = schema.get("read_only", [])

        # Build editable fields with current values
        editable_fields = {}
        for field_name, field_def in editable_schema.items():
            if field_name in tool_args:
                editable_fields[field_name] = {
                    "value": tool_args[field_name],
                    **field_def,
                }
            elif field_def.get("required"):
                # Required field not in args - include with empty value
                editable_fields[field_name] = {
                    "value": None,
                    **field_def,
                }

        # If no schema defined, make all non-ID args editable as text fields
        if not editable_schema:
            for key, value in tool_args.items():
                if key not in read_only_keys and not key.endswith("_id"):
                    editable_fields[key] = {
                        "value": value,
                        "type": "text",
                        "required": False,
                        "label": key.replace("_", " ").title(),
                    }

        # Build read-only fields
        read_only_fields = {}
        for key in read_only_keys:
            if key in tool_args:
                read_only_fields[key] = tool_args[key]

        # Also include ID-like fields not covered by schema
        if not read_only_keys:
            for key, value in tool_args.items():
                if key.endswith("_id") and key not in editable_fields:
                    read_only_fields[key] = value

        return editable_fields, read_only_fields

    def create_pending_db(
        self,
        session,
        tool_name: str,
        tool_args: dict,
        tool_call_id: str,
        user=None,
        agent_name: str = "supervisor",
    ):
        """
        Create a BusinessOperation record with PENDING approval status.

        Stores the tool_call_id in tool_input so we can reconstruct
        ToolMessage objects when the approval is resolved.

        Args:
            session: BusinessSession instance
            tool_name: Name of the tool
            tool_args: Arguments for the tool
            tool_call_id: LLM's tool_call_id for ToolMessage reconstruction
            user: User who will approve (optional, set on approval)
            agent_name: Name of the agent that initiated this tool call

        Returns:
            BusinessOperation instance
        """
        from ai_agents.models import BusinessOperation

        # Apply server-side resolution so the tool actually executes against
        # the right entity, not whatever the LLM passed. Identical override
        # rules as generate_editable_fields — the persisted tool_input must
        # match what the user saw in the form, otherwise approving "commit
        # task 3" would silently run "commit task 1".
        tool_args = self._resolve_form_values(tool_name, dict(tool_args))

        return BusinessOperation.objects.create(
            session=session,
            operation_type=BusinessOperation.OperationType.APPROVAL_REQUEST,
            agent_name=agent_name,
            tool_name=tool_name,
            tool_input={
                **tool_args,
                "_tool_call_id": tool_call_id,
            },
            approval_status=BusinessOperation.ApprovalStatus.PENDING,
        )

    def generate_summary(self, tool_name: str, tool_args: dict) -> str:
        """Generate a human-readable summary of the operation."""
        name = tool_name.replace("_", " ").title()

        # Extract key info for a meaningful summary
        title = tool_args.get("name") or tool_args.get("title") or ""
        if title:
            return f"{name}: {title}"

        entity_id = (
            tool_args.get("task_id")
            or tool_args.get("order_id")
            or tool_args.get("client_id")
            or tool_args.get("project_id")
        )
        new_status = tool_args.get("new_status")

        # Status change on a known entity — include both for clarity
        if entity_id and new_status:
            return f"{name} #{entity_id} -> {new_status}"
        if entity_id:
            return f"{name} #{entity_id}"
        if new_status:
            return f"{name} -> {new_status}"

        return name
