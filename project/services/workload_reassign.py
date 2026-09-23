"""B19 — workload drag-to-reassign (active tasks + tentative draft tasks)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction

from ai_agents.services import task_planner as planner_service
from project.models import Task
from project.services.workload import (
    PCT_OVERLOADED,
    fetch_pm_approved_planning_drafts,
    _attach_tentative_to_members,
    _member_dict,
    _working_days,
    fetch_tasks_for_users,
)
from user.models import User


def _period_hours_for_user(user: User, period_start: date, period_end: date) -> Decimal:
    weekly = Decimal(str(user.weekly_capacity_hours or 32))
    non_scout = Decimal(str(user.non_scout_weekly_hours or 0))
    effective = max(weekly - non_scout, Decimal("0"))
    working_days = _working_days(period_start, period_end)
    return (effective * Decimal(str(working_days)) / Decimal("5")).quantize(Decimal("0.1"))


def _utilization_pct_for_user(
    user: User,
    period_start: date,
    period_end: date,
    *,
    include_tentative: bool = True,
) -> float:
    """Member utilization including optional tentative draft hours."""
    tasks = fetch_tasks_for_users({user.pk}, period_start, period_end).get(user.pk, [])
    member = _member_dict(user, tasks, period_start, period_end)
    if include_tentative:
        drafts = fetch_pm_approved_planning_drafts()
        _attach_tentative_to_members(
            [member],
            {user.pk},
            period_start,
            period_end,
            drafts,
            merge_utilization=True,
        )
    return float(member["capacity"]["utilization_pct"])


def _soft_block_warnings(
    user_ids: set[int],
    period_start: date,
    period_end: date,
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    for uid in user_ids:
        user = User.objects.filter(pk=uid).first()
        if not user:
            continue
        pct = _utilization_pct_for_user(
            user, period_start, period_end, include_tentative=True
        )
        if pct > float(PCT_OVERLOADED):
            warnings.append(
                {
                    "user_id": uid,
                    "user_name": user.name,
                    "utilization_pct": round(pct, 1),
                    "message": (
                        f"{user.name} would be at {round(pct, 1)}% — are you sure?"
                    ),
                }
            )
    return warnings


def apply_workload_reassignments(
    reassignments: list[dict],
    *,
    period_start: date,
    period_end: date,
    acting_user: User,
) -> dict[str, Any]:
    """
    Apply active Task reassignments and/or tentative draft_payload updates.

    Each item must be either:
      {task_id, new_assignee_id}
      {draft_id, draft_task_id, new_assignee_id}
    """
    if not reassignments:
        return {"error": "No reassignments provided"}

    applied: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    affected_user_ids: set[int] = set()

    with transaction.atomic():
        for idx, item in enumerate(reassignments):
            has_task = "task_id" in item and item.get("task_id") is not None
            has_draft = "draft_id" in item and item.get("draft_id") is not None

            if has_task and has_draft:
                errors.append({"index": idx, "error": "Provide task_id or draft_id, not both"})
                continue
            if not has_task and not has_draft:
                errors.append({"index": idx, "error": "Missing task_id or draft_id"})
                continue

            new_assignee_id = item.get("new_assignee_id")
            if new_assignee_id is None:
                errors.append({"index": idx, "error": "new_assignee_id is required"})
                continue

            if has_task:
                task_id = item["task_id"]
                try:
                    task = Task.objects.select_for_update().get(pk=task_id)
                except Task.DoesNotExist:
                    errors.append({"index": idx, "error": f"Task {task_id} not found"})
                    continue
                if task.assignee_id:
                    affected_user_ids.add(task.assignee_id)
                affected_user_ids.add(int(new_assignee_id))
                old_id = task.assignee_id
                task.assignee_id = int(new_assignee_id)
                task.save(update_fields=["assignee_id", "updated_at"])
                applied.append(
                    {
                        "mode": "active",
                        "task_id": task.pk,
                        "old_assignee_id": old_id,
                        "new_assignee_id": int(new_assignee_id),
                    }
                )
            else:
                draft_id = int(item["draft_id"])
                draft_task_id = str(item["draft_task_id"])
                result = planner_service.update_draft_task_assignee(
                    draft_id,
                    draft_task_id,
                    int(new_assignee_id),
                )
                if result.get("error"):
                    errors.append({"index": idx, "error": result["error"]})
                    continue
                affected_user_ids.add(int(new_assignee_id))
                applied.append(
                    {
                        "mode": "tentative",
                        "draft_id": draft_id,
                        "draft_task_id": draft_task_id,
                        "new_assignee_id": int(new_assignee_id),
                    }
                )

    warnings = _soft_block_warnings(affected_user_ids, period_start, period_end)

    out: dict[str, Any] = {
        "success": len(errors) == 0,
        "applied": applied,
        "warnings": warnings,
    }
    if errors:
        out["errors"] = errors
    return out
