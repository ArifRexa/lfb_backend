"""
WorkflowEngine — executes predefined step-based workflows.

The workflow engine enhances the tool loop, not replaces it.
If no workflow matches, the normal LLM-driven tool loop runs as before.

Step types:
- deterministic: plain Python function, no LLM (saves cost)
- llm: requires LLM call (collect info, disambiguate)
- hitl: requires human confirmation
- conditional: branching based on workflow state
"""

import importlib
import logging
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from ai_agents.models import BravoAuditEvent, BusinessSession, WorkflowDraft
from ai_agents.workflows.locks import acquire_workflow_lock, release_workflow_lock
from ai_agents.workflows.cost import check_cost_limits

logger = logging.getLogger(__name__)


class WorkflowEngine:
    """
    Executes guided workflows defined in the workflow registry.

    Manages workflow lifecycle:
    1. Start workflow -> create WorkflowDraft
    2. Execute steps by type (deterministic/llm/hitl/conditional)
    3. Collect pending writes
    4. Execute writes atomically on confirmation
    5. Log audit events
    """

    def __init__(self, session: BusinessSession, user: Any):
        self.session = session
        self.user = user

    def start_workflow(self, config: dict) -> WorkflowDraft:
        """
        Initialize a new workflow from config.

        Creates a WorkflowDraft and acquires any necessary locks.
        Returns the draft for the orchestrator to manage.
        """
        workflow_type = config["id"]

        # Role check (Task 1.13)
        allowed_roles = config.get("allowed_roles", [])
        if allowed_roles and hasattr(self.user, "role"):
            if self.user.role not in allowed_roles:
                raise PermissionError(
                    f"You don't have permission to run the '{config['name']}' workflow. "
                    f"Required role: {', '.join(str(r) for r in allowed_roles)}"
                )

        # Cost check before starting
        check_cost_limits(self.session.id, self.user.id)

        first_step = config["steps"][0]["name"] if config["steps"] else ""

        draft = WorkflowDraft.objects.create(
            session=self.session,
            workflow_type=workflow_type,
            current_step=first_step,
            completed_steps=[],
            collected_entities={},
            unresolved_ambiguities=[],
            draft_payload={},
            pending_writes=[],
            expires_at=timezone.now() + timedelta(days=7),
            created_by=self.user if hasattr(self.user, "pk") else None,
        )

        # Log audit event
        BravoAuditEvent.objects.create(
            session=self.session,
            event_type="workflow_started",
            workflow_type=workflow_type,
            input_request="",
            created_by=self.user if hasattr(self.user, "pk") else None,
        )

        logger.info(
            "Workflow started: %s (draft_id=%d, session=%s)",
            workflow_type,
            draft.id,
            self.session.session_id[:8],
        )

        return draft

    def execute_step(self, draft: WorkflowDraft, step_config: dict) -> dict:
        """
        Execute a single workflow step based on its type.

        Returns a result dict with:
        - status: "completed", "needs_llm", "needs_confirmation", "needs_input"
        - data: step output data
        - next_step: name of the next step (or None if done)
        """
        step_type = step_config["type"]
        step_name = step_config["name"]

        logger.debug(
            "Executing step '%s' (type=%s) for workflow '%s'",
            step_name,
            step_type,
            draft.workflow_type,
        )

        if step_type == "deterministic":
            return self._execute_deterministic(draft, step_config)
        elif step_type == "llm":
            return {
                "status": "needs_llm",
                "step_name": step_name,
                "description": step_config.get("description", ""),
                "data": {},
            }
        elif step_type == "hitl":
            return {
                "status": "needs_confirmation",
                "step_name": step_name,
                "description": step_config.get("description", ""),
                "data": draft.draft_payload,
            }
        elif step_type == "conditional":
            return {
                "status": "needs_input",
                "step_name": step_name,
                "description": step_config.get("description", ""),
                "data": {},
            }
        else:
            logger.warning("Unknown step type: %s", step_type)
            return {"status": "error", "data": {"error": f"Unknown step type: {step_type}"}}

    def _execute_deterministic(self, draft: WorkflowDraft, step_config: dict) -> dict:
        """Execute a deterministic handler (plain Python, no LLM)."""
        handler_path = step_config.get("handler", "")
        if not handler_path:
            return {"status": "error", "data": {"error": "No handler specified"}}

        try:
            module_path, func_name = handler_path.rsplit(".", 1)
            module = importlib.import_module(module_path)
            handler = getattr(module, func_name)

            # Handler receives workflow_state dict, returns updated dict
            workflow_state = {
                "collected_entities": dict(draft.collected_entities),
                "draft_payload": dict(draft.draft_payload),
                "pending_writes": list(draft.pending_writes),
                "user_id": self.user.id if self.user else None,
                "session_id": self.session.id,
            }

            result = handler(workflow_state)

            # Update draft with handler results
            if isinstance(result, dict):
                if "collected_entities" in result:
                    draft.collected_entities = result["collected_entities"]
                if "draft_payload" in result:
                    draft.draft_payload = result["draft_payload"]
                if "pending_writes" in result:
                    draft.pending_writes = result["pending_writes"]

            draft.completed_steps = list(draft.completed_steps) + [step_config["name"]]
            draft.save()

            return {
                "status": "completed",
                "step_name": step_config["name"],
                "data": result if isinstance(result, dict) else {},
            }

        except Exception as e:
            logger.error("Deterministic handler failed: %s", e, exc_info=True)
            return {
                "status": "error",
                "data": {"error": str(e)},
            }

    def advance_step(self, draft: WorkflowDraft, config: dict) -> dict | None:
        """Move to the next step in the workflow. Returns the next step config or None."""
        steps = config["steps"]
        current_idx = None
        for i, step in enumerate(steps):
            if step["name"] == draft.current_step:
                current_idx = i
                break

        if current_idx is None or current_idx + 1 >= len(steps):
            return None

        next_step = steps[current_idx + 1]
        draft.current_step = next_step["name"]
        draft.save()
        return next_step

    def complete_workflow(self, draft: WorkflowDraft):
        """Mark workflow as completed, release locks, log audit event."""
        draft.status = WorkflowDraft.Status.COMPLETED
        draft.save()

        # Release any workflow locks
        if draft.locked_entity_type and draft.locked_entity_id:
            release_workflow_lock(draft.workflow_type, draft.locked_entity_id)

        BravoAuditEvent.objects.create(
            session=self.session,
            event_type="workflow_completed",
            workflow_type=draft.workflow_type,
            created_by=self.user if hasattr(self.user, "pk") else None,
        )

        logger.info("Workflow completed: %s (draft_id=%d)", draft.workflow_type, draft.id)

    def execute_workflow_writes(self, draft: WorkflowDraft) -> dict:
        """
        Execute all pending writes atomically (Task 1.11).

        All writes are wrapped in transaction.atomic(). On failure,
        the entire transaction is rolled back.

        Returns:
            {"success": True, "results": [...]} or {"success": False, "error": "..."}
        """
        pending_writes = draft.pending_writes
        if not pending_writes:
            return {"success": True, "results": []}

        results = []
        try:
            with transaction.atomic():
                for i, write_op in enumerate(pending_writes):
                    handler_path = write_op.get("handler", "")
                    write_args = write_op.get("args", {})

                    if not handler_path:
                        raise ValueError(f"Write operation {i} has no handler")

                    module_path, func_name = handler_path.rsplit(".", 1)
                    module = importlib.import_module(module_path)
                    handler = getattr(module, func_name)

                    result = handler(write_args)
                    results.append(result)

            # All writes succeeded
            draft.pending_writes = []
            draft.save()

            BravoAuditEvent.objects.create(
                session=self.session,
                event_type="action_executed",
                workflow_type=draft.workflow_type,
                action_executed={"writes_count": len(results), "results": results},
                created_by=self.user if hasattr(self.user, "pk") else None,
            )

            return {"success": True, "results": results}

        except Exception as e:
            error_msg = (
                f"Workflow failed at write operation. "
                f"All changes rolled back. Error: {str(e)}"
            )
            logger.error("Atomic write batch failed: %s", e, exc_info=True)

            BravoAuditEvent.objects.create(
                session=self.session,
                event_type="error",
                workflow_type=draft.workflow_type,
                error_message=error_msg,
                created_by=self.user if hasattr(self.user, "pk") else None,
            )

            return {"success": False, "error": error_msg}

    def abandon_workflow(self, draft: WorkflowDraft, reason: str = "user_cancelled"):
        """Mark workflow as abandoned, release locks."""
        draft.status = WorkflowDraft.Status.ABANDONED
        draft.abandoned_reason = reason
        draft.save()

        if draft.locked_entity_type and draft.locked_entity_id:
            release_workflow_lock(draft.workflow_type, draft.locked_entity_id)

        BravoAuditEvent.objects.create(
            session=self.session,
            event_type="workflow_abandoned",
            workflow_type=draft.workflow_type,
            error_message=reason,
            created_by=self.user if hasattr(self.user, "pk") else None,
        )

        logger.info(
            "Workflow abandoned: %s (reason=%s, draft_id=%d)",
            draft.workflow_type,
            reason,
            draft.id,
        )
