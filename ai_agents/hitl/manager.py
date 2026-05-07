"""
HITL Manager

DB-backed manager for pending approvals.
Uses BusinessOperation model for persistence so approvals survive
server restarts and reconnections.
"""

import json
import logging
from typing import Any, Optional

from .config import requires_approval, TOOL_FIELD_SCHEMAS

logger = logging.getLogger(__name__)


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

    def _resolve_form_values(
        self,
        tool_name: str,
        tool_args: dict,
        session=None,
        focus: Optional[dict] = None,
    ) -> dict:
        """Pre-fill the approval form from server-side state for tools that
        can't trust the LLM's args.

        Two LLM failure modes this guards against:

        1. LLM re-uses the FIRST task's name/description on every commit
           (the original loop bug) — fixed by always pulling the current
           pending task's values from the WorkflowDraft.

        2. LLM passes a STALE draft_id from a previous conversation (e.g.
           uses draft 1 from yesterday's Flavius session while planning a
           new Blue Cove project today). Caused the "form keeps showing the
           same wrong task" report. Fixed by validating the draft against
           the current session and overriding to whatever draft is actually
           active for this session+focused project.
        """
        if tool_name == "commit_next_draft_task":
            from ai_agents.services.task_planner import (
                get_draft_task_form_args,
                get_session_active_draft,
            )
            draft_id = self._resolve_planner_draft_id(
                tool_args, session=session, focus=focus,
                lookup=get_session_active_draft,
            )
            if draft_id is not None:
                tool_args["draft_id"] = draft_id
                resolved = get_draft_task_form_args(
                    draft_id=int(draft_id),
                    draft_task_id=tool_args.get("draft_task_id"),
                )
                if resolved:
                    return {**tool_args, **resolved}
                logger.warning(
                    "[hitl] commit_next_draft_task: no pending task on draft %s",
                    draft_id,
                )
        elif tool_name == "skip_draft_task":
            from ai_agents.services.task_planner import (
                get_skip_form_preview,
                get_session_active_draft,
            )
            draft_id = self._resolve_planner_draft_id(
                tool_args, session=session, focus=focus,
                lookup=get_session_active_draft,
            )
            if draft_id is not None:
                tool_args["draft_id"] = draft_id
                preview = get_skip_form_preview(
                    draft_id=int(draft_id),
                    draft_task_id=tool_args.get("draft_task_id"),
                )
                if preview:
                    return {**tool_args, **preview}
        elif tool_name == "create_shipment":
            self._validate_and_fix_shipment_args(tool_args)
        return tool_args

    def _validate_and_fix_shipment_args(self, tool_args: dict) -> None:
        """
        DB-first authoritative resolution for create_shipment.

        The LLM frequently hallucinates IDs after long delegation chains.
        Strategy: trust only order_id (the user's starting point), then
        fetch client_id, items, and addresses directly from the DB.

        Fields always overridden from DB:
          - client_id          → from order.client_id
          - items              → all OrderItems for the order (LLM selection ignored)
          - ship_to_address_id → client's most-recently-created shipping address
          - ship_from_address_id / return_to_address_id → first LFB (user=null) address,
            but only when the LLM-provided ID doesn't exist
        """
        try:
            from client.models import Order, OrderItem
            from user.models import Address

            order_id = tool_args.get("order_id")
            if not order_id:
                return

            # ── 1. Resolve order + authoritative client_id ──────────────────
            order = Order.objects.select_related("client").filter(id=order_id).first()
            if not order:
                return

            actual_client_id = order.client_id
            if actual_client_id and actual_client_id != tool_args.get("client_id"):
                logger.warning(
                    "[hitl] create_shipment: LLM client_id=%s differs from order.client_id=%s "
                    "— correcting",
                    tool_args.get("client_id"), actual_client_id,
                )
            if actual_client_id:
                tool_args["client_id"] = actual_client_id

            # ── 2. Always replace items with real DB rows ────────────────────
            db_items = list(
                OrderItem.objects.filter(order_id=order_id).select_related("product")
            )
            if db_items:
                tool_args["items"] = [
                    {
                        "order_item_id": oi.id,
                        "product_id": oi.product_id,
                        "quantity": oi.quantity,
                        "color": oi.color,
                    }
                    for oi in db_items
                ]
                logger.info(
                    "[hitl] create_shipment: set %d items from DB for order %s",
                    len(db_items), order_id,
                )

            # ── 3. Resolve ship-to address ────────────────────────────────────
            ship_to_id = tool_args.get("ship_to_address_id")
            client_id = tool_args.get("client_id") or actual_client_id
            if client_id:
                if not ship_to_id or not Address.objects.filter(
                    id=ship_to_id, user_id=client_id
                ).exists():
                    correct = (
                        Address.objects.filter(
                            user_id=client_id, is_shipping_address=True
                        )
                        .order_by("-is_default_shipping_address", "-created_at")
                        .first()
                    )
                    if correct and correct.id != ship_to_id:
                        logger.warning(
                            "[hitl] create_shipment: correcting ship_to_address %s → %s "
                            "(client=%s)",
                            ship_to_id, correct.id, client_id,
                        )
                        tool_args["ship_to_address_id"] = correct.id

            # ── 4. Validate LFB addresses exist; fallback to first LFB addr ──
            for field in ("ship_from_address_id", "return_to_address_id"):
                addr_id = tool_args.get(field)
                if addr_id and Address.objects.filter(id=addr_id).exists():
                    continue
                lfb = Address.objects.filter(user__isnull=True).order_by("id").first()
                if lfb:
                    if addr_id != lfb.id:
                        logger.warning(
                            "[hitl] create_shipment: %s=%s invalid — correcting to LFB addr %s",
                            field, addr_id, lfb.id,
                        )
                    tool_args[field] = lfb.id

        except Exception:
            logger.exception("[hitl] create_shipment: error in _validate_and_fix_shipment_args")

    @staticmethod
    def _resolve_planner_draft_id(
        tool_args: dict,
        *,
        session,
        focus: Optional[dict],
        lookup,
    ) -> Optional[int]:
        """Pick the right WorkflowDraft id for a planner tool call.

        Priority:
        1. Use the LLM's draft_id IF it belongs to this session — the LLM is
           usually right; no override needed.
        2. Otherwise, use the session's most recently updated active draft
           for the focused project. Covers stale-draft hallucinations across
           sessions.
        3. Fall back to whatever the LLM passed when no session context is
           available (tests / CLI).

        Logs a WARNING on every override so we can see hallucinated
        draft_ids in production.
        """
        from ai_agents.models import WorkflowDraft

        llm_draft_id = tool_args.get("draft_id")
        try:
            llm_draft_id = int(llm_draft_id) if llm_draft_id is not None else None
        except (TypeError, ValueError):
            llm_draft_id = None

        if session is None:
            return llm_draft_id

        focused_project_id = None
        if focus:
            project = focus.get("project") or {}
            focused_project_id = project.get("id")

        active = lookup(session, project_id=focused_project_id)
        if active is None and focused_project_id is not None:
            # Fall back to ANY active draft in this session — focus may not
            # be set yet (e.g. the user hasn't named a project explicitly).
            active = lookup(session, project_id=None)

        if active is None:
            logger.warning(
                "[hitl] no active task-planning draft for session %s — "
                "using LLM draft_id=%s as-is",
                getattr(session, "session_id", "?"), llm_draft_id,
            )
            return llm_draft_id

        if llm_draft_id is None:
            logger.info(
                "[hitl] LLM omitted draft_id — using session's active draft %s",
                active.id,
            )
            return active.id

        if llm_draft_id == active.id:
            return active.id

        # The LLM might be referencing a sibling draft on purpose; only
        # override if its draft is NOT in this session.
        belongs_to_session = WorkflowDraft.objects.filter(
            id=llm_draft_id,
            session=session,
            workflow_type="task_planning",
            status=WorkflowDraft.Status.IN_PROGRESS,
        ).exists()
        if belongs_to_session:
            return llm_draft_id

        logger.warning(
            "[hitl] LLM passed stale draft_id=%s (not in session %s) — "
            "overriding to active draft %s for project=%s",
            llm_draft_id,
            getattr(session, "session_id", "?"),
            active.id,
            focused_project_id,
        )
        return active.id

    def generate_editable_fields(
        self,
        tool_name: str,
        tool_args: dict,
        session=None,
        focus: Optional[dict] = None,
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
        tool_args = self._resolve_form_values(
            tool_name, dict(tool_args), session=session, focus=focus,
        )

        schema = TOOL_FIELD_SCHEMAS.get(tool_name, {})
        editable_schema = schema.get("editable", {})
        read_only_keys = schema.get("read_only", [])

        # Build editable fields with current values
        editable_fields = {}
        for field_name, field_def in editable_schema.items():
            raw_val = tool_args.get(field_name)
            if raw_val is None and not field_def.get("required"):
                continue
            # For json-type fields, serialize list/dict to a JSON string so the
            # frontend always receives a plain string (not [object Object]).
            if field_def.get("type") == "json" and isinstance(raw_val, (list, dict)):
                raw_val = json.dumps(raw_val, default=str)
            editable_fields[field_name] = {
                "value": raw_val,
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
        # Complex values (list/dict) are serialised to JSON strings so the
        # frontend can render them as readable text instead of [object Object].
        read_only_fields = {}
        for key in read_only_keys:
            if key in tool_args:
                val = tool_args[key]
                if isinstance(val, (list, dict)):
                    val = json.dumps(val, default=str)
                read_only_fields[key] = val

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
        focus: Optional[dict] = None,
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
        tool_args = self._resolve_form_values(
            tool_name, dict(tool_args), session=session, focus=focus,
        )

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
