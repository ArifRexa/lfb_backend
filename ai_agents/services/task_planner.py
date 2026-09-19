"""
Task Planner Service
====================

Pure-Python helpers for the conversational task-planning agent (`task_planner`).

Responsibilities:
- Build a draft "task plan" for a given project, persisted as a `WorkflowDraft`
  with `workflow_type="task_planning"`. The draft is the source of truth as the
  agent walks the user through approve / edit / skip per task.
- Detect missing critical inputs (timeline, scope) so the agent can ask one
  clarifying question at a time before drafting.
- Pull project-type-specific guidance from the LFB knowledge vault so the LLM
  has real PM context (decoration methods, vendor lead times, SOPs) and not
  just a static template.
- Commit one draft task to the real `Task` table at a time, resolving
  `parent_draft_id` / `depends_on_draft_id` to real DB IDs from prior commits.

The companion tools in `ai_agents/tools/task_planner_tools.py` wrap these
helpers as LangChain tools the planner agent can call.

Design choice — why a WorkflowDraft, not in-memory state:
The chat is multi-turn and may span days; the orchestrator persists session
state but not arbitrary agent payloads. WorkflowDraft already has session FK,
JSON payload, expiry, and audit fields — perfect fit and consistent with
other Bravo workflows.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import logging
from datetime import date, datetime, timedelta
from typing import Any, Optional

from django.db import transaction
from django.utils import timezone

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.task_templates import (
    fill_template_with_project_data,
    get_template_for_project,
)
from ai_agents.tools.project_tools import GetProjectDetailsTool
from ai_agents.vault.tools import VaultSearchTool
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task

logger = logging.getLogger(__name__)


WORKFLOW_TYPE = "task_planning"
DRAFT_TTL_DAYS = 7

# Steps the draft moves through. The agent reads `current_step` to decide
# whether to ask for clarification, present the plan, or keep committing.
STEP_NEEDS_CONTEXT = "needs_context"   # project_id missing entirely
STEP_NEEDS_CLARIFY = "needs_clarify"   # project loaded but missing critical fields
STEP_DRAFTED = "drafted"               # tasks list ready, awaiting first commit
STEP_COMMITTING = "committing"         # at least one task committed
STEP_COMPLETED = "completed"           # all tasks resolved


# ---------------------------------------------------------------------------
# Draft lookup / lifecycle
# ---------------------------------------------------------------------------


def get_session_active_draft(
    session: BusinessSession,
    project_id: Optional[int] = None,
) -> Optional[WorkflowDraft]:
    """Return the most recent IN_PROGRESS task-planning draft for this session.

    Used to recover when the LLM passes a stale draft_id from a previous
    conversation: the server can fall back to whatever draft is actually
    active for THIS session, optionally filtered by project_id (if the chat
    has a focused project).
    """
    qs = WorkflowDraft.objects.filter(
        session=session,
        workflow_type=WORKFLOW_TYPE,
        status__in=[
            WorkflowDraft.Status.IN_PROGRESS,
            WorkflowDraft.Status.PM_APPROVED,
        ],
    )
    if project_id is not None:
        qs = qs.filter(collected_entities__project_id=project_id)
    return qs.order_by("-updated_at").first()


def get_active_draft(session: BusinessSession, project_id: int) -> Optional[WorkflowDraft]:
    """Return the in-progress task-planning draft for this session+project, if any.

    Drafts are session-scoped on purpose: a different chat session for the same
    project starts a fresh plan. This avoids one user committing tasks another
    user drafted.

    Includes PM_APPROVED so soft thumbs-up drafts stay recoverable until owner commit.
    """
    return (
        WorkflowDraft.objects.filter(
            session=session,
            workflow_type=WORKFLOW_TYPE,
            status__in=[
                WorkflowDraft.Status.IN_PROGRESS,
                WorkflowDraft.Status.PM_APPROVED,
            ],
            collected_entities__project_id=project_id,
        )
        .order_by("-updated_at")
        .first()
    )


def _missing_critical_fields(project_details: dict) -> list[str]:
    """Return human-readable names of critical fields still missing.

    "Critical" = the planner cannot produce a useful, dated breakdown without
    them. Description / brief is required because every PM frame leans on it
    for scope; a deadline is required for due-date math (we fall back to a
    complexity-based default but warn). Work type is required for template
    selection.
    """
    missing: list[str] = []
    if not project_details.get("work_type") and not project_details.get("work_type_category"):
        missing.append("work type")
    has_brief = bool((project_details.get("brief") or "").strip())
    has_description = bool((project_details.get("description") or "").strip())
    if not has_brief and not has_description:
        missing.append("project brief or description")
    return missing


def _gather_vault_context(project_details: dict, max_hits: int = 4) -> list[dict]:
    """Pull a small set of vault notes relevant to this project's type.

    The hits are NOT injected into the LLM prompt blindly — they're stored on
    the draft so the agent can decide which ones are worth reading in full
    via `vault_read_note` (saves tokens vs dumping everything up front).
    """
    work_type = (project_details.get("work_type") or "").strip()
    category = (project_details.get("work_type_category") or "").strip()
    queries: list[str] = []

    if category:
        queries.append(f"{category} project task breakdown")
    if work_type and work_type != category:
        queries.append(f"{work_type} project workflow")
    queries.append("task planning sop")

    seen_paths: set[str] = set()
    hits: list[dict] = []
    tool = VaultSearchTool()
    for q in queries:
        try:
            result = tool._run(query=q, limit=max_hits)
        except Exception as exc:  # vault may be unconfigured in tests
            logger.warning("[task_planner] vault_search '%s' failed: %s", q, exc)
            continue
        for hit in result.get("hits", []):
            path = hit.get("path")
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            hits.append(
                {
                    "query": q,
                    "path": path,
                    "title": hit.get("title", path),
                    "snippet": (hit.get("snippet") or "")[:280],
                }
            )
            if len(hits) >= max_hits:
                return hits
    return hits


def initialize_draft(
    *,
    session: BusinessSession,
    project_id: int,
) -> dict[str, Any]:
    """Bootstrap a task-planning draft.

    Returns a dict the agent can format into its next LLM turn:
      - `draft_id`       : the WorkflowDraft.id (passed to commit tool later)
      - `current_step`   : STEP_NEEDS_CLARIFY | STEP_DRAFTED-not-yet | etc.
      - `project`        : compact project context (name, type, deadline, ...)
      - `template_ref`   : filled template main_tasks (LLM uses as inspiration)
      - `vault_context`  : list of vault hits to optionally read
      - `missing`        : human-readable list of missing critical fields
      - `today`          : ISO date string (for due-date math)

    Never raises Project.DoesNotExist — returns `{"error": ...}` so the agent
    can ask the user to re-identify the project.
    """
    try:
        project = Project.objects.get(id=project_id)
    except Project.DoesNotExist:
        return {"error": f"Project with ID {project_id} not found"}

    project_tool = GetProjectDetailsTool()
    project_details = project_tool._run(project_id)
    if "error" in project_details:
        return {"error": project_details["error"]}

    template = get_template_for_project(project_details)
    filled_template = fill_template_with_project_data(template, project_details)
    vault_hits = _gather_vault_context(project_details)
    missing = _missing_critical_fields(project_details)

    today = date.today()
    deadline_raw = project_details.get("desired_due_date") or project_details.get("est_end_date")
    deadline_iso = None
    available_days: Optional[int] = None
    if deadline_raw:
        try:
            deadline_date = (
                deadline_raw if isinstance(deadline_raw, date)
                else datetime.strptime(str(deadline_raw), "%Y-%m-%d").date()
            )
            deadline_iso = deadline_date.isoformat()
            available_days = (deadline_date - today).days
        except (ValueError, TypeError):
            deadline_iso = str(deadline_raw)

    project_summary = {
        "id": project.id,
        "name": project.name,
        "code": project.code,
        "work_type": project_details.get("work_type"),
        "work_type_category": project_details.get("work_type_category"),
        "complexity": project_details.get("complexity"),
        "priority": project_details.get("priority", 3),
        "client_name": (project_details.get("client") or {}).get("name"),
        "description": (project_details.get("description") or "").strip(),
        "brief": (project_details.get("brief") or "").strip(),
        "deadline": deadline_iso,
        "available_days": available_days,
    }

    template_ref = {
        "name": filled_template.get("work_type", template.get("work_type", "")),
        "main_tasks": [
            {
                "name": t.get("name"),
                "subtask_names": [s.get("name") for s in (t.get("subtasks") or [])],
                "depends_on_order": t.get("depends_on_order"),
            }
            for t in filled_template.get("main_tasks", [])
        ],
    }

    current_step = STEP_NEEDS_CLARIFY if missing else STEP_DRAFTED

    with transaction.atomic():
        draft = WorkflowDraft.objects.create(
            session=session,
            workflow_type=WORKFLOW_TYPE,
            current_step=current_step,
            collected_entities={
                "project_id": project.id,
                "project_code": project.code,
            },
            unresolved_ambiguities=missing,
            draft_payload={
                "project": project_summary,
                "template_ref": template_ref,
                "vault_context": vault_hits,
                "tasks": [],
                "current_index": 0,
                "draft_to_real_id": {},
            },
            expires_at=timezone.now() + timedelta(days=DRAFT_TTL_DAYS),
            locked_entity_type="project",
            locked_entity_id=project.id,
        )

    logger.info(
        "[task_planner] initialized draft %s for project %s (step=%s, missing=%s)",
        draft.id, project.id, current_step, missing,
    )

    return {
        "draft_id": draft.id,
        "current_step": current_step,
        "project": project_summary,
        "template_ref": template_ref,
        "vault_context": vault_hits,
        "missing": missing,
        "today": today.isoformat(),
    }


# ---------------------------------------------------------------------------
# Draft mutation (the agent's LLM produces a list of tasks; we persist it)
# ---------------------------------------------------------------------------

# Whitelist of fields we'll keep on each draft task. Anything else the LLM
# emits gets dropped — no point persisting hallucinated keys.
_TASK_KEYS = {
    "draft_id",
    "name",
    "description",
    "priority",
    "due_at",
    "role",
    "assignee_id",
    "parent_draft_id",
    "depends_on_draft_id",
    "dependent_status",
    "section",
    "production_stage",
    "estimated_hours",
    "task_type",
    "complexity",
}


def _normalize_draft_estimation_fields(
    item: dict,
    *,
    project: Project | None = None,
    assignee=None,
) -> str | None:
    """Validate/coerce estimation fields on a draft task. Returns error message or None."""
    tt = item.get("task_type")
    if tt is not None and tt != "":
        tt = str(tt).strip().lower()
        if tt not in TaskTypeChoices.values:
            return f"Invalid task_type {tt!r} on draft task {item.get('draft_id')!r}"
        item["task_type"] = tt
    else:
        item.pop("task_type", None)

    cx = item.get("complexity")
    if cx is not None and cx != "":
        cx = str(cx).strip().lower()
        if cx not in TaskComplexityChoices.values:
            return f"Invalid complexity {cx!r} on draft task {item.get('draft_id')!r}"
        item["complexity"] = cx
    else:
        item.pop("complexity", None)

    eh = item.get("estimated_hours")
    if eh is not None and eh != "":
        try:
            value = Decimal(str(eh))
            if value < 0:
                return f"estimated_hours must be non-negative on {item.get('draft_id')!r}"
            item["estimated_hours"] = float(value.quantize(Decimal("0.01")))
        except (InvalidOperation, ValueError):
            return f"Invalid estimated_hours {eh!r} on draft task {item.get('draft_id')!r}"
    else:
        item.pop("estimated_hours", None)

    if item.get("estimated_hours") is None and item.get("task_type") and item.get("complexity"):
        from ai_agents.services.estimation import estimate_task_hours

        client = getattr(project, "client", None) if project else None
        hours = estimate_task_hours(
            item["task_type"],
            item["complexity"],
            item.get("name") or "",
            item.get("description") or "",
            assignee=assignee,
            client=client,
        )
        item["estimated_hours"] = float(hours)

    return None


def populate_draft_tasks(draft_id: int, tasks: list[dict]) -> dict[str, Any]:
    """Replace the task list on the draft with the LLM-generated plan.

    `tasks` may include `parent_draft_id` / `depends_on_draft_id` referencing
    other entries by their `draft_id`. Validation:
      - Every parent / depends_on must point at a draft_id that ALSO exists
        in this list. If not, the reference is dropped (with a log line) so
        we don't try to commit an unresolvable subtask later.
      - Tasks are ordered: parents before children. We do a stable
        topological sort so `current_index=0` is always safe to commit first.
    """
    try:
        draft = WorkflowDraft.objects.get(id=draft_id, workflow_type=WORKFLOW_TYPE)
    except WorkflowDraft.DoesNotExist:
        return {"error": f"Task-planning draft {draft_id} not found"}

    if draft.status != WorkflowDraft.Status.IN_PROGRESS:
        return {"error": f"Draft {draft_id} is {draft.status}, cannot modify"}

    project_id = (draft.draft_payload or {}).get("project", {}).get("id")
    project = Project.objects.filter(id=project_id).select_related("client").first() if project_id else None

    cleaned: list[dict] = []
    seen_ids: set[str] = set()
    for raw in tasks:
        item = {k: v for k, v in raw.items() if k in _TASK_KEYS}
        if not item.get("name"):
            continue
        # Auto-assign a draft_id if LLM didn't provide one (zero-padded for sort).
        if not item.get("draft_id"):
            item["draft_id"] = f"t{len(cleaned) + 1:03d}"
        if item["draft_id"] in seen_ids:
            # Duplicate IDs would break parent resolution; suffix to disambiguate.
            item["draft_id"] = f"{item['draft_id']}_{len(cleaned) + 1:03d}"
        seen_ids.add(item["draft_id"])
        # Defaults
        item.setdefault("priority", 3)
        item.setdefault("description", "")
        item.setdefault("dependent_status", "completed")
        item["status"] = "pending"
        item["real_task_id"] = None
        err = _normalize_draft_estimation_fields(item, project=project)
        if err:
            return {"error": err}
        cleaned.append(item)

    valid_ids = {t["draft_id"] for t in cleaned}
    for item in cleaned:
        for ref_field in ("parent_draft_id", "depends_on_draft_id"):
            ref = item.get(ref_field)
            if ref and ref not in valid_ids:
                logger.warning(
                    "[task_planner] draft %s task %s references missing %s=%s — dropping",
                    draft_id, item["draft_id"], ref_field, ref,
                )
                item[ref_field] = None

    cleaned = _topological_sort(cleaned)

    with transaction.atomic():
        payload = dict(draft.draft_payload or {})
        payload["tasks"] = cleaned
        payload["current_index"] = 0
        payload["draft_to_real_id"] = {}
        draft.draft_payload = payload
        draft.current_step = STEP_DRAFTED if cleaned else STEP_NEEDS_CLARIFY
        draft.save(update_fields=["draft_payload", "current_step", "updated_at"])

    return {
        "draft_id": draft.id,
        "task_count": len(cleaned),
        "preview": [{"draft_id": t["draft_id"], "name": t["name"]} for t in cleaned],
    }


def _topological_sort(tasks: list[dict]) -> list[dict]:
    """Order tasks so every parent / dependency precedes its children.

    Cycles or unresolvable refs fall back to insertion order — we already
    nulled out unknown refs in `populate_draft_tasks`, so the only way to hit
    this is a true cycle, which we log but tolerate.
    """
    by_id = {t["draft_id"]: t for t in tasks}
    visited: set[str] = set()
    temp: set[str] = set()
    ordered: list[dict] = []

    def visit(tid: str) -> None:
        if tid in visited or tid not in by_id:
            return
        if tid in temp:
            logger.warning("[task_planner] cycle detected at draft_id=%s — keeping insertion order", tid)
            return
        temp.add(tid)
        for ref_field in ("parent_draft_id", "depends_on_draft_id"):
            ref = by_id[tid].get(ref_field)
            if ref:
                visit(ref)
        temp.discard(tid)
        visited.add(tid)
        ordered.append(by_id[tid])

    for t in tasks:
        visit(t["draft_id"])

    # Anything not visited (shouldn't happen) goes at the end.
    for t in tasks:
        if t["draft_id"] not in visited:
            ordered.append(t)

    return ordered


# ---------------------------------------------------------------------------
# Per-task commit
# ---------------------------------------------------------------------------


def get_next_pending_task(draft: WorkflowDraft) -> Optional[dict]:
    """Return the next draft task with status=pending, or None if all resolved."""
    for task in (draft.draft_payload or {}).get("tasks", []):
        if task.get("status") == "pending":
            return task
    return None


def get_draft_task_form_args(
    draft_id: int,
    draft_task_id: Optional[str] = None,
) -> Optional[dict]:
    """Return the form values for the HITL approval card.

    The HITL form must show what the SERVER will commit, not what the LLM
    happens to have in its args. The LLM was observed re-using the first
    task's args on every turn, which caused the form to show "Discovery &
    Requirements" six times in a row even though the service correctly
    advanced through t1, t2, t3 internally.

    Returns the next pending task's name/description/priority/due_at/role
    plus the resolved draft_task_id, or None if no pending task.
    """
    try:
        draft = WorkflowDraft.objects.get(id=draft_id, workflow_type=WORKFLOW_TYPE)
    except WorkflowDraft.DoesNotExist:
        return None

    tasks = (draft.draft_payload or {}).get("tasks", [])
    target: Optional[dict] = None
    if draft_task_id:
        target = next((t for t in tasks if t["draft_id"] == draft_task_id), None)
        # If the LLM is asking to re-commit something already done, fall
        # forward to the next pending instead of dead-ending the form.
        if target and target.get("status") != "pending":
            target = next((t for t in tasks if t["status"] == "pending"), None)
    else:
        target = next((t for t in tasks if t["status"] == "pending"), None)

    if target is None:
        return None

    return {
        "draft_task_id": target["draft_id"],
        "name": target.get("name") or "",
        "description": target.get("description") or "",
        "priority": target.get("priority", 3),
        "due_at": target.get("due_at"),
        "role": target.get("role") or "",
        "estimated_hours": target.get("estimated_hours"),
        "task_type": target.get("task_type") or "",
        "complexity": target.get("complexity") or "",
    }


def get_skip_form_preview(
    draft_id: int,
    draft_task_id: Optional[str] = None,
) -> Optional[dict]:
    """Show the user what would be skipped (cascade preview) before they approve."""
    try:
        draft = WorkflowDraft.objects.get(id=draft_id, workflow_type=WORKFLOW_TYPE)
    except WorkflowDraft.DoesNotExist:
        return None

    tasks = (draft.draft_payload or {}).get("tasks", [])
    target: Optional[dict] = None
    if draft_task_id:
        target = next((t for t in tasks if t["draft_id"] == draft_task_id), None)
        if target and target.get("status") != "pending":
            target = next((t for t in tasks if t["status"] == "pending"), None)
    else:
        target = next((t for t in tasks if t["status"] == "pending"), None)

    if target is None:
        return None

    # Compute would-be cascade so the user sees what else gets dropped.
    skip_set = {target["draft_id"]}
    changed = True
    while changed:
        changed = False
        for t in tasks:
            if t.get("status") != "pending" or t["draft_id"] in skip_set:
                continue
            if t.get("parent_draft_id") in skip_set or t.get("depends_on_draft_id") in skip_set:
                skip_set.add(t["draft_id"])
                changed = True

    return {
        "draft_task_id": target["draft_id"],
        "task_name": target.get("name") or "",
        "would_skip": sorted(skip_set),
        "cascade_count": len(skip_set),
    }


def _parse_due_at(due_at_raw: Any, draft_task_id: str) -> Optional[datetime]:
    if not due_at_raw:
        return None
    try:
        if isinstance(due_at_raw, datetime):
            return due_at_raw
        return datetime.fromisoformat(str(due_at_raw).replace("Z", "+00:00"))
    except ValueError:
        logger.warning(
            "[task_planner] invalid due_at %r on draft %s — committing without",
            due_at_raw,
            draft_task_id,
        )
        return None


def _resolve_assignee(merged: dict) -> Any:
    """Prefer explicit assignee_id, then role mapping, then type inference."""
    from ai_agents.tools.task_tools import map_role_to_user
    from project.services.task_routing import infer_task_type, route_task
    from user.models import User

    assignee_id = merged.get("assignee_id")
    if assignee_id is not None and assignee_id != "":
        try:
            return User.objects.filter(id=int(assignee_id), is_active=True).first()
        except (TypeError, ValueError):
            return None

    role_val = merged.get("role")
    if role_val:
        return map_role_to_user(role_val)

    inferred_type = infer_task_type(merged["name"], merged.get("description") or "")
    if inferred_type:
        logger.debug(
            "[task_planner] inferred task_type=%s from name=%r",
            inferred_type,
            merged["name"],
        )
        return route_task(inferred_type)
    return None


def _materialize_draft_task(
    merged: dict,
    *,
    project_id: int,
    project: Optional[Project],
    due_at_parsed: Optional[datetime],
    parent_task: Optional[Task],
    depends_on_task: Optional[Task],
) -> dict[str, Any]:
    """Create one Task from a merged draft entry. Returns task/assignee or error."""
    assignee = _resolve_assignee(merged)
    est_err = _normalize_draft_estimation_fields(merged, project=project, assignee=assignee)
    if est_err:
        return {"error": est_err}

    task_kwargs: dict[str, Any] = {
        "project_id": project_id,
        "name": merged["name"],
        "description": merged.get("description") or "",
        "priority": merged.get("priority", 3),
        "due_at": due_at_parsed,
        "status": TaskStatusChoices.AWAITING_APPROVAL,
        "parent": parent_task,
        "depends_on": depends_on_task,
        "dependent_status": merged.get("dependent_status") or "completed",
        "assignee": assignee,
        "is_ai_generated": True,
    }
    if merged.get("task_type"):
        task_kwargs["task_type"] = merged["task_type"]
    if merged.get("complexity"):
        task_kwargs["complexity"] = merged["complexity"]
    if merged.get("estimated_hours") is not None:
        task_kwargs["estimated_hours"] = Decimal(str(merged["estimated_hours"])).quantize(
            Decimal("0.01")
        )

    try:
        task = Task.objects.create(**task_kwargs)
    except Exception as exc:
        logger.error(
            "[task_planner] failed to create Task for draft %s: %s",
            merged["draft_id"],
            exc,
        )
        return {"error": f"Failed to create task: {exc}"}

    return {"task": task, "assignee": assignee}


def _order_pending_for_commit(tasks: list[dict]) -> tuple[list[dict], Optional[str]]:
    """Topologically order pending tasks so parents/deps are created first."""
    by_id = {t["draft_id"]: t for t in tasks}
    pending = [t for t in tasks if t.get("status") == "pending"]
    ordered: list[dict] = []
    remaining = list(pending)
    resolved = {
        t["draft_id"]
        for t in tasks
        if t.get("status") == "committed" or t.get("real_task_id")
    }

    def _deps_ready(entry: dict) -> bool:
        for key in ("parent_draft_id", "depends_on_draft_id"):
            ref = entry.get(key)
            if not ref:
                continue
            if ref in resolved or ref in {o["draft_id"] for o in ordered}:
                continue
            other = by_id.get(ref)
            if other is None:
                return False
            if other.get("status") == "skipped":
                return False
            if other.get("status") == "pending":
                return False
        return True

    while remaining:
        ready = [t for t in remaining if _deps_ready(t)]
        if not ready:
            stuck = ", ".join(t["draft_id"] for t in remaining)
            return [], (
                f"Cannot order pending tasks — unresolved parent/depends_on for: {stuck}"
            )
        for t in ready:
            ordered.append(t)
            remaining.remove(t)

    return ordered, None


def approve_draft_plan(draft_id: int, *, user) -> dict[str, Any]:
    """Soft thumbs-up: mark a task-planning draft as PM_APPROVED (no Tasks yet)."""
    with transaction.atomic():
        try:
            draft = WorkflowDraft.objects.select_for_update().get(
                id=draft_id,
                workflow_type=WORKFLOW_TYPE,
            )
        except WorkflowDraft.DoesNotExist:
            return {"error": f"Task-planning draft {draft_id} not found"}

        if draft.status == WorkflowDraft.Status.PM_APPROVED:
            return {
                "success": True,
                "draft_id": draft.id,
                "status": draft.status,
                "pm_approved_by": {
                    "id": draft.pm_approved_by_id,
                    "name": getattr(draft.pm_approved_by, "name", None),
                }
                if draft.pm_approved_by_id
                else None,
                "pm_approved_at": draft.pm_approved_at.isoformat()
                if draft.pm_approved_at
                else None,
                "already_approved": True,
            }

        if draft.status != WorkflowDraft.Status.IN_PROGRESS:
            return {
                "error": (
                    f"Draft {draft_id} cannot be approved from status "
                    f"'{draft.status}' (expected in_progress)"
                )
            }

        tasks = (draft.draft_payload or {}).get("tasks") or []
        if not tasks:
            return {"error": "Draft has no tasks to approve"}

        now = timezone.now()
        draft.status = WorkflowDraft.Status.PM_APPROVED
        draft.pm_approved_by = user
        draft.pm_approved_at = now
        draft.save(
            update_fields=[
                "status",
                "pm_approved_by",
                "pm_approved_at",
                "updated_at",
            ]
        )

    return {
        "success": True,
        "draft_id": draft.id,
        "status": draft.status,
        "pm_approved_by": {"id": user.id, "name": getattr(user, "name", None)},
        "pm_approved_at": now.isoformat(),
        "already_approved": False,
    }


def commit_draft_plan(
    draft_id: int,
    *,
    user,
    edited_tasks: Optional[list[dict]] = None,
) -> dict[str, Any]:
    """B18 bulk commit: create all pending Tasks and set OWNER_COMMITTED.

    Accepts drafts in ``in_progress`` or ``pm_approved``. Optional
    ``edited_tasks`` is a list of ``{draft_id, ...field overrides}``.
    """
    edits_by_id: dict[str, dict] = {}
    for item in edited_tasks or []:
        did = item.get("draft_id")
        if did:
            edits_by_id[str(did)] = {
                k: v for k, v in item.items() if k in _TASK_KEYS and k != "draft_id"
            }

    with transaction.atomic():
        try:
            draft = WorkflowDraft.objects.select_for_update().get(
                id=draft_id,
                workflow_type=WORKFLOW_TYPE,
            )
        except WorkflowDraft.DoesNotExist:
            return {"error": f"Task-planning draft {draft_id} not found"}

        if draft.status == WorkflowDraft.Status.OWNER_COMMITTED:
            return {
                "error": f"Draft {draft_id} is already owner_committed",
                "draft_id": draft.id,
                "status": draft.status,
            }

        if draft.status not in (
            WorkflowDraft.Status.IN_PROGRESS,
            WorkflowDraft.Status.PM_APPROVED,
        ):
            return {
                "error": (
                    f"Draft {draft_id} cannot be committed from status "
                    f"'{draft.status}'"
                )
            }

        payload = dict(draft.draft_payload or {})
        tasks: list[dict] = list(payload.get("tasks") or [])
        if not tasks:
            return {"error": "Draft has no tasks to commit"}

        project_id = (payload.get("project") or {}).get("id")
        if not project_id:
            return {"error": "Draft has no project_id — cannot commit"}

        project = Project.objects.filter(id=project_id).select_related("client").first()
        draft_to_real: dict[str, int] = dict(payload.get("draft_to_real_id") or {})

        ordered, order_err = _order_pending_for_commit(tasks)
        if order_err:
            return {"error": order_err}
        if not ordered:
            return {"error": "No pending tasks left to commit"}

        created_tasks: list[dict[str, Any]] = []
        for target in ordered:
            merged = dict(target)
            merged.update(edits_by_id.get(str(target["draft_id"]), {}))

            parent_task = None
            parent_ref = merged.get("parent_draft_id")
            if parent_ref:
                real_parent_id = draft_to_real.get(parent_ref)
                if real_parent_id:
                    parent_task = Task.objects.filter(id=real_parent_id).first()
                if not parent_task:
                    return {
                        "error": (
                            f"Cannot commit subtask {merged['draft_id']}: parent "
                            f"{parent_ref} hasn't been committed yet."
                        )
                    }

            depends_on_task = None
            depends_ref = merged.get("depends_on_draft_id")
            if depends_ref:
                real_dep_id = draft_to_real.get(depends_ref)
                if real_dep_id:
                    depends_on_task = Task.objects.filter(id=real_dep_id).first()
                if not depends_on_task:
                    return {
                        "error": (
                            f"Cannot commit task {merged['draft_id']}: depends_on "
                            f"{depends_ref} hasn't been committed yet."
                        )
                    }

            due_at_parsed = _parse_due_at(merged.get("due_at"), merged["draft_id"])
            created = _materialize_draft_task(
                merged,
                project_id=project_id,
                project=project,
                due_at_parsed=due_at_parsed,
                parent_task=parent_task,
                depends_on_task=depends_on_task,
            )
            if created.get("error"):
                return created

            task = created["task"]
            for t in tasks:
                if t["draft_id"] == merged["draft_id"]:
                    t["status"] = "committed"
                    t["real_task_id"] = task.id
                    for k, v in edits_by_id.get(str(merged["draft_id"]), {}).items():
                        t[k] = v
                    break
            draft_to_real[merged["draft_id"]] = task.id
            created_tasks.append(
                {
                    "draft_id": merged["draft_id"],
                    "task_id": task.id,
                    "name": task.name,
                }
            )

        now = timezone.now()
        payload["tasks"] = tasks
        payload["draft_to_real_id"] = draft_to_real
        payload["current_index"] = len(tasks)
        draft.draft_payload = payload
        draft.status = WorkflowDraft.Status.OWNER_COMMITTED
        draft.current_step = STEP_COMPLETED
        draft.owner_committed_by = user
        draft.owner_committed_at = now
        draft.save(
            update_fields=[
                "draft_payload",
                "current_step",
                "status",
                "owner_committed_by",
                "owner_committed_at",
                "updated_at",
            ]
        )

    return {
        "success": True,
        "draft_id": draft.id,
        "status": draft.status,
        "owner_committed_by": {
            "id": user.id,
            "name": getattr(user, "name", None),
        },
        "owner_committed_at": now.isoformat(),
        "created_tasks": created_tasks,
        "created_count": len(created_tasks),
    }


def commit_draft_task(
    draft_id: int,
    *,
    edited_fields: Optional[dict] = None,
    draft_task_id: Optional[str] = None,
) -> dict[str, Any]:
    """Commit a single draft task to the `Task` table.

    `edited_fields` overrides any field on the draft entry (name, description,
    priority, due_at, role, etc.) — this is how user edits from the HITL
    approval form get applied.

    `draft_task_id` lets the caller pin which task to commit (defaults to the
    first pending one). Useful when the user explicitly skips ahead.

    Returns:
        {
          "success": True,
          "task_id": int,
          "draft_id": "t1",
          "name": "...",
          "remaining": int,            # how many still pending after this
          "next_draft_id": "t2"|None,  # so the agent can call this again
          "all_done": bool,
        }
    """
    edited = edited_fields or {}
    with transaction.atomic():
        # select_for_update() MUST be inside an atomic block — calling it
        # outside raises TransactionManagementError at runtime (tests don't
        # catch this because TestCase auto-wraps each test in a transaction).
        # The earlier outer-block existence check tripped exactly that
        # error, made every commit_next_draft_task tool call fail silently,
        # and the user saw the same task asked for approval on a loop.
        try:
            draft = WorkflowDraft.objects.select_for_update().get(
                id=draft_id, workflow_type=WORKFLOW_TYPE,
            )
        except WorkflowDraft.DoesNotExist:
            return {"error": f"Task-planning draft {draft_id} not found"}
        payload = dict(draft.draft_payload or {})
        tasks: list[dict] = payload.get("tasks", [])
        if not tasks:
            return {"error": "Draft has no tasks to commit"}

        target: Optional[dict] = None
        if draft_task_id:
            target = next((t for t in tasks if t["draft_id"] == draft_task_id), None)
            if target is None:
                return {"error": f"Draft task {draft_task_id} not found in draft {draft_id}"}
            if target["status"] != "pending":
                return {"error": f"Draft task {draft_task_id} is already {target['status']}"}
        else:
            target = next((t for t in tasks if t["status"] == "pending"), None)
            if target is None:
                return {"error": "No pending tasks left to commit"}

        # Apply edits
        merged = dict(target)
        merged.update({k: v for k, v in edited.items() if k in _TASK_KEYS})

        project_id = (payload.get("project") or {}).get("id")
        if not project_id:
            return {"error": "Draft has no project_id — cannot commit"}

        project = Project.objects.filter(id=project_id).select_related("client").first()

        # Resolve parent / depends_on draft ids to real DB ids using prior commits
        draft_to_real: dict[str, int] = payload.get("draft_to_real_id", {})

        parent_task = None
        parent_ref = merged.get("parent_draft_id")
        if parent_ref:
            real_parent_id = draft_to_real.get(parent_ref)
            if real_parent_id:
                parent_task = Task.objects.filter(id=real_parent_id).first()
            if not parent_task:
                return {
                    "error": (
                        f"Cannot commit subtask {merged['draft_id']}: parent "
                        f"{parent_ref} hasn't been committed yet."
                    )
                }

        depends_on_task = None
        depends_ref = merged.get("depends_on_draft_id")
        if depends_ref:
            real_dep_id = draft_to_real.get(depends_ref)
            if real_dep_id:
                depends_on_task = Task.objects.filter(id=real_dep_id).first()
            if not depends_on_task:
                return {
                    "error": (
                        f"Cannot commit task {merged['draft_id']}: depends_on "
                        f"{depends_ref} hasn't been committed yet."
                    )
                }

        due_at_parsed = _parse_due_at(merged.get("due_at"), merged["draft_id"])
        created = _materialize_draft_task(
            merged,
            project_id=project_id,
            project=project,
            due_at_parsed=due_at_parsed,
            parent_task=parent_task,
            depends_on_task=depends_on_task,
        )
        if created.get("error"):
            return created
        task = created["task"]
        assignee = created.get("assignee")

        # Update payload
        for t in tasks:
            if t["draft_id"] == merged["draft_id"]:
                t["status"] = "committed"
                t["real_task_id"] = task.id
                # Persist any edited fields back so the draft reflects truth
                for k, v in edited.items():
                    if k in _TASK_KEYS:
                        t[k] = v
                break
        draft_to_real[merged["draft_id"]] = task.id
        payload["draft_to_real_id"] = draft_to_real
        payload["current_index"] = next(
            (i for i, t in enumerate(tasks) if t["status"] == "pending"),
            len(tasks),
        )
        payload["tasks"] = tasks
        draft.draft_payload = payload

        next_task = next((t for t in tasks if t["status"] == "pending"), None)
        all_done = next_task is None
        if all_done:
            draft.status = WorkflowDraft.Status.COMPLETED
            draft.current_step = STEP_COMPLETED
        else:
            draft.current_step = STEP_COMMITTING

        draft.save(update_fields=["draft_payload", "current_step", "status", "updated_at"])

        remaining = sum(1 for t in tasks if t["status"] == "pending")

    return {
        "success": True,
        "task_id": task.id,
        "draft_task_id": merged["draft_id"],
        "name": task.name,
        "assigned_to": getattr(assignee, "name", None) if assignee else None,
        "remaining": remaining,
        "next_draft_id": next_task["draft_id"] if next_task else None,
        "next_name": next_task["name"] if next_task else None,
        "all_done": all_done,
    }


def skip_draft_task(
    draft_id: int,
    *,
    draft_task_id: Optional[str] = None,
    reason: str = "",
) -> dict[str, Any]:
    """Mark a draft task as skipped (user rejected it) and advance the cursor.

    Skipped tasks block any of their children from being committed — those
    are skipped too, so we don't end up with orphan subtasks pointing at a
    parent that was never created.
    """
    try:
        draft = WorkflowDraft.objects.get(id=draft_id, workflow_type=WORKFLOW_TYPE)
    except WorkflowDraft.DoesNotExist:
        return {"error": f"Task-planning draft {draft_id} not found"}

    with transaction.atomic():
        draft = WorkflowDraft.objects.select_for_update().get(id=draft_id)
        payload = dict(draft.draft_payload or {})
        tasks: list[dict] = payload.get("tasks", [])
        if not tasks:
            return {"error": "Draft has no tasks"}

        target = None
        if draft_task_id:
            target = next((t for t in tasks if t["draft_id"] == draft_task_id), None)
        else:
            target = next((t for t in tasks if t["status"] == "pending"), None)
        if target is None:
            return {"error": "No pending task to skip"}

        target["status"] = "skipped"
        target["skip_reason"] = reason or ""

        # Cascade: any descendant whose ancestor was skipped is also skipped.
        skipped_ids = {target["draft_id"]}
        changed = True
        while changed:
            changed = False
            for t in tasks:
                if t["status"] != "pending":
                    continue
                if t.get("parent_draft_id") in skipped_ids or t.get("depends_on_draft_id") in skipped_ids:
                    t["status"] = "skipped"
                    t["skip_reason"] = f"parent or dependency {target['draft_id']} skipped"
                    skipped_ids.add(t["draft_id"])
                    changed = True

        next_task = next((t for t in tasks if t["status"] == "pending"), None)
        all_done = next_task is None
        payload["tasks"] = tasks
        payload["current_index"] = next(
            (i for i, t in enumerate(tasks) if t["status"] == "pending"),
            len(tasks),
        )
        draft.draft_payload = payload
        if all_done:
            draft.status = WorkflowDraft.Status.COMPLETED
            draft.current_step = STEP_COMPLETED
        else:
            draft.current_step = STEP_COMMITTING
        draft.save(update_fields=["draft_payload", "current_step", "status", "updated_at"])

        skipped_count = len(skipped_ids)
        remaining = sum(1 for t in tasks if t["status"] == "pending")

    return {
        "success": True,
        "skipped": list(skipped_ids),
        "skipped_count": skipped_count,
        "remaining": remaining,
        "next_draft_id": next_task["draft_id"] if next_task else None,
        "next_name": next_task["name"] if next_task else None,
        "all_done": all_done,
    }


def summarize_draft(draft: WorkflowDraft) -> dict[str, Any]:
    """Compact, LLM-friendly summary of the draft's current state."""
    payload = draft.draft_payload or {}
    tasks = payload.get("tasks", [])
    return {
        "draft_id": draft.id,
        "current_step": draft.current_step,
        "status": draft.status,
        "project": payload.get("project", {}),
        "totals": {
            "total": len(tasks),
            "pending": sum(1 for t in tasks if t["status"] == "pending"),
            "committed": sum(1 for t in tasks if t["status"] == "committed"),
            "skipped": sum(1 for t in tasks if t["status"] == "skipped"),
        },
        "next_pending": next(
            (
                {
                    "draft_id": t["draft_id"],
                    "name": t["name"],
                    "priority": t.get("priority"),
                    "due_at": t.get("due_at"),
                    "role": t.get("role"),
                    "parent_draft_id": t.get("parent_draft_id"),
                    "depends_on_draft_id": t.get("depends_on_draft_id"),
                }
                for t in tasks
                if t["status"] == "pending"
            ),
            None,
        ),
    }
