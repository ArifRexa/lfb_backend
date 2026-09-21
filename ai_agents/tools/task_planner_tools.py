"""
Task Planner Tools
==================

LangChain tools that wrap `ai_agents.services.task_planner` for the
conversational `task_planner` agent.

Tool flow:
  1. `prepare_task_plan(project_id)`            — auto-approved, called once at
     entry. Loads project + vault context, persists a WorkflowDraft, returns
     the draft_id and what (if anything) is missing.

  2. `set_task_plan_tasks(draft_id, tasks=[...])` — auto-approved, called once
     after the LLM has produced the structured task list. Persists the list
     onto the draft so per-task commits don't need to round-trip the whole
     plan through the prompt.

  3. `commit_next_draft_task(draft_id, ...)`    — HITL-gated. Creates one
     `Task` row in the DB. The user sees an approval card per task and can
     edit name / description / priority / due_at / role inline. After it
     resolves, the tool returns the `next_draft_id` so the agent can call
     this tool again for the next task — the orchestrator's existing tool
     loop drives the cycle.

  4. `skip_draft_task(draft_id, ...)`           — HITL-gated. Records that the
     user rejected this draft task; cascades to descendants so we don't
     create orphan subtasks.

`get_task_plan_status` is a read tool the agent can use to re-orient itself
mid-conversation if the user goes silent and comes back.

All commit / skip writes use a row-level lock on the WorkflowDraft inside
the service to keep concurrent turns safe.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Type

from asgiref.sync import sync_to_async
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.services import task_planner as planner_service

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. prepare_task_plan
# ---------------------------------------------------------------------------


class PrepareTaskPlanInput(BaseModel):
    project_id: int = Field(description="ID of the project to plan tasks for")
    session_id: str = Field(
        description=(
            "BusinessSession.session_id — comes from the chat session. "
            "The planner agent injects this from state; the LLM should pass "
            "it back verbatim."
        )
    )


class PrepareTaskPlanTool(BaseTool):
    """Initialize a task-planning draft for a project.

    Loads project details, queries the vault for type-specific guidance,
    selects a template, and returns a compact context bundle the LLM uses
    to produce the structured task plan in its next turn.
    """

    name: str = "prepare_task_plan"
    description: str = (
        "Bootstrap a task-planning workflow for a project. Loads project "
        "details, pulls relevant vault notes (decoration methods, vendor SOPs, "
        "task patterns for this project type), picks a domain template, and "
        "returns: draft_id, project summary, template reference, vault hits, "
        "and any missing critical info that needs to be clarified BEFORE "
        "drafting tasks. Call this exactly once at the start of a planning "
        "conversation."
    )
    args_schema: Type[BaseModel] = PrepareTaskPlanInput

    def _run(self, project_id: int, session_id: str) -> dict[str, Any]:
        return self._sync(project_id, session_id)

    async def _arun(self, project_id: int, session_id: str) -> dict[str, Any]:
        return await sync_to_async(self._sync)(project_id, session_id)

    def _sync(self, project_id: int, session_id: str) -> dict[str, Any]:
        try:
            session = BusinessSession.objects.get(session_id=session_id)
        except BusinessSession.DoesNotExist:
            return {"error": f"BusinessSession {session_id} not found"}

        existing = planner_service.get_active_draft(session, project_id)
        if existing:
            # Don't overwrite — the agent may have called this twice on resume.
            return {
                "reused_existing_draft": True,
                **planner_service.summarize_draft(existing),
            }

        return planner_service.initialize_draft(session=session, project_id=project_id)


# ---------------------------------------------------------------------------
# 2. set_task_plan_tasks
# ---------------------------------------------------------------------------


class DraftTaskInput(BaseModel):
    draft_id: str = Field(
        description="Stable identifier within this draft, e.g. 't1', 't2'. "
                    "Used to wire parent_draft_id / depends_on_draft_id."
    )
    name: str = Field(description="Task name shown in the UI")
    description: str = Field(default="", description="HTML description (use <p>, <strong>)")
    priority: int = Field(default=3, description="1=highest, 5=lowest")
    due_at: Optional[str] = Field(
        default=None,
        description="ISO date or datetime, e.g. '2026-05-15' or '2026-05-15 17:00:00'",
    )
    role: Optional[str] = Field(
        default=None,
        description="Friendly role for auto-assignment: Designer, Project Manager, "
                    "Production Lead, Junior Designer, Photographer, etc.",
    )
    estimated_hours: Optional[float] = Field(
        default=None,
        description="Estimated hours for this task (from planner / estimate_task_hours reasoning)",
    )
    task_type: Optional[str] = Field(
        default=None,
        description="Task type: production, design, photography, video_edit, warehouse, social_post, system",
    )
    complexity: Optional[str] = Field(
        default=None,
        description="Complexity: simple, medium, or complex",
    )
    parent_draft_id: Optional[str] = Field(
        default=None,
        description="draft_id of the parent task (makes this a subtask)",
    )
    depends_on_draft_id: Optional[str] = Field(
        default=None,
        description="draft_id of a task that must reach dependent_status first",
    )
    dependent_status: Optional[str] = Field(
        default="completed",
        description="Status the depended-on task must reach (default: completed)",
    )


class SetTaskPlanTasksInput(BaseModel):
    draft_id: int = Field(description="ID returned by prepare_task_plan")
    tasks: list[DraftTaskInput] = Field(
        description=(
            "Ordered list of tasks for this project. Use parent_draft_id for "
            "subtasks and depends_on_draft_id for hard blockers only. The "
            "service auto-sorts so parents are committed before children."
        )
    )


class SetTaskPlanTasksTool(BaseTool):
    """Persist the LLM-generated task list onto the draft.

    Call this exactly once, AFTER prepare_task_plan and any clarification
    questions are resolved.
    """

    name: str = "set_task_plan_tasks"
    description: str = (
        "Save the structured task plan onto the draft so it can be committed "
        "one task at a time. Pass an ordered list of tasks; reference other "
        "tasks via parent_draft_id / depends_on_draft_id (not real DB IDs — "
        "those don't exist yet). After this returns, start calling "
        "commit_next_draft_task to walk the user through HITL approval per task."
    )
    args_schema: Type[BaseModel] = SetTaskPlanTasksInput

    def _run(self, draft_id: int, tasks: list[dict]) -> dict[str, Any]:
        return self._sync(draft_id, tasks)

    async def _arun(self, draft_id: int, tasks: list[dict]) -> dict[str, Any]:
        return await sync_to_async(self._sync)(draft_id, tasks)

    def _sync(self, draft_id: int, tasks: list[Any]) -> dict[str, Any]:
        # Pydantic may pass model instances; normalize to plain dicts.
        normalized: list[dict] = []
        for t in tasks or []:
            if hasattr(t, "model_dump"):
                normalized.append(t.model_dump())
            elif isinstance(t, dict):
                normalized.append(t)
            else:
                logger.warning("[set_task_plan_tasks] dropping non-dict task: %r", t)
        return planner_service.populate_draft_tasks(draft_id, normalized)


# ---------------------------------------------------------------------------
# 3. commit_next_draft_task  (HITL-gated)
# ---------------------------------------------------------------------------


class CommitNextDraftTaskInput(BaseModel):
    draft_id: int = Field(description="ID returned by prepare_task_plan")
    draft_task_id: Optional[str] = Field(
        default=None,
        description=(
            "Optional — specific draft_id to commit (e.g. 't2'). Defaults to "
            "the next pending task on the draft. The HITL form will display "
            "the resolved task with its real name/description/priority/etc. "
            "from the saved plan — you do NOT need to (and should not) repeat "
            "those args here."
        ),
    )
    # The fields below are EDITABLE in the HITL approval form. The LLM
    # should pass them empty/None — the form is server-pre-filled from the
    # draft. They appear here so the user's edits flow back through the
    # tool when they approve.
    name: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    description: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    priority: Optional[int] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    due_at: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    role: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    estimated_hours: Optional[float] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    task_type: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )
    complexity: Optional[str] = Field(
        default=None,
        description="Leave empty — the form is pre-filled from the draft.",
    )


class CommitNextDraftTaskTool(BaseTool):
    """Create the next pending draft task in the DB.

    HITL-gated. The approval form is populated SERVER-SIDE from the draft (not
    from the LLM's args), so the user always sees the actual task being
    committed — even if the LLM is confused and passes stale or empty args.

    On approval, the task is created in the `Task` table with
    status=awaiting_approval, parent / depends_on resolved from prior commits,
    and role auto-assigned.
    """

    name: str = "commit_next_draft_task"
    description: str = (
        "Commit ONE drafted task to the database. Pass only `draft_id` — the "
        "approval form is automatically filled from the saved plan, so you do "
        "NOT need to repeat name/description/etc. After the user approves, the "
        "tool result returns `next_draft_id` and `all_done`. If `all_done=False`, "
        "call this tool again with the same draft_id (you can also pass the "
        "specific `draft_task_id`, but defaulting to next-pending is fine). "
        "When `all_done=True`, stop and summarize what was created."
    )
    args_schema: Type[BaseModel] = CommitNextDraftTaskInput

    def _run(
        self,
        draft_id: int,
        draft_task_id: Optional[str] = None,
        name: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[int] = None,
        due_at: Optional[str] = None,
        role: Optional[str] = None,
        estimated_hours: Optional[float] = None,
        task_type: Optional[str] = None,
        complexity: Optional[str] = None,
    ) -> dict[str, Any]:
        return self._sync(
            draft_id, draft_task_id, name, description, priority, due_at, role,
            estimated_hours, task_type, complexity,
        )

    async def _arun(
        self,
        draft_id: int,
        draft_task_id: Optional[str] = None,
        name: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[int] = None,
        due_at: Optional[str] = None,
        role: Optional[str] = None,
        estimated_hours: Optional[float] = None,
        task_type: Optional[str] = None,
        complexity: Optional[str] = None,
    ) -> dict[str, Any]:
        return await sync_to_async(self._sync)(
            draft_id, draft_task_id, name, description, priority, due_at, role,
            estimated_hours, task_type, complexity,
        )

    def _sync(
        self,
        draft_id: int,
        draft_task_id: Optional[str],
        name: Optional[str],
        description: Optional[str],
        priority: Optional[int],
        due_at: Optional[str],
        role: Optional[str],
        estimated_hours: Optional[float] = None,
        task_type: Optional[str] = None,
        complexity: Optional[str] = None,
    ) -> dict[str, Any]:
        # The approval form was server-pre-filled from the draft, so the
        # values arriving here are either (a) the draft's real values
        # untouched, or (b) the user's intentional edits. Both are valid
        # overrides on top of the draft. Drop None / empty so we don't
        # accidentally clobber a real draft value with a missing arg.
        edited = {
            "name": name,
            "description": description,
            "priority": priority,
            "due_at": due_at,
            "role": role,
            "estimated_hours": estimated_hours,
            "task_type": task_type,
            "complexity": complexity,
        }
        edited = {k: v for k, v in edited.items() if v is not None and v != ""}
        return planner_service.commit_draft_task(
            draft_id, edited_fields=edited, draft_task_id=draft_task_id,
        )


# ---------------------------------------------------------------------------
# 4. skip_draft_task  (HITL-gated)
# ---------------------------------------------------------------------------


class SkipDraftTaskInput(BaseModel):
    draft_id: int = Field(description="ID returned by prepare_task_plan")
    draft_task_id: Optional[str] = Field(
        default=None,
        description="Specific draft_id to skip. Defaults to next pending.",
    )
    reason: str = Field(
        default="",
        description="Optional note explaining why the user rejected this task",
    )


class SkipDraftTaskTool(BaseTool):
    """Mark a draft task as skipped and advance.

    HITL-gated because skipping cascades to children — a user might not
    realize that skipping 'Design Mockups' also drops 'Client Design Review'.
    The approval card shows the cascade so they can confirm.
    """

    name: str = "skip_draft_task"
    description: str = (
        "Skip a drafted task without creating it. Use when the user rejects "
        "one outright (vs editing). Skipping a parent automatically skips its "
        "children (otherwise we'd have orphan subtasks pointing at a missing "
        "parent)."
    )
    args_schema: Type[BaseModel] = SkipDraftTaskInput

    def _run(
        self,
        draft_id: int,
        draft_task_id: Optional[str] = None,
        reason: str = "",
    ) -> dict[str, Any]:
        return planner_service.skip_draft_task(
            draft_id, draft_task_id=draft_task_id, reason=reason,
        )

    async def _arun(
        self,
        draft_id: int,
        draft_task_id: Optional[str] = None,
        reason: str = "",
    ) -> dict[str, Any]:
        return await sync_to_async(planner_service.skip_draft_task)(
            draft_id, draft_task_id=draft_task_id, reason=reason,
        )


# ---------------------------------------------------------------------------
# 5. get_task_plan_status  (read-only)
# ---------------------------------------------------------------------------


class GetTaskPlanStatusInput(BaseModel):
    draft_id: int = Field(description="ID returned by prepare_task_plan")


class GetTaskPlanStatusTool(BaseTool):
    """Re-orient: how far along is this draft and what's next?"""

    name: str = "get_task_plan_status"
    description: str = (
        "Get the current state of a task-planning draft: totals (pending / "
        "committed / skipped) and the next pending task. Use to recover after "
        "the user took a long pause and you need to remind them where you were."
    )
    args_schema: Type[BaseModel] = GetTaskPlanStatusInput

    def _run(self, draft_id: int) -> dict[str, Any]:
        try:
            draft = WorkflowDraft.objects.get(id=draft_id)
        except WorkflowDraft.DoesNotExist:
            return {"error": f"Task-planning draft {draft_id} not found"}
        return planner_service.summarize_draft(draft)

    async def _arun(self, draft_id: int) -> dict[str, Any]:
        return await sync_to_async(self._run)(draft_id)
