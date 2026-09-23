"""Throttle A14 — apply split recommendations (two-phase hours on parent + child)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.db import transaction

from project.constants import TaskStatusChoices
from project.models import Task


def apply_task_split(
    task_id: int,
    *,
    phase1_hours: float | None = None,
    phase2_hours: float | None = None,
) -> dict[str, Any]:
    """
    Split a large task into parent (phase 1) + child subtask (phase 2).

    Default: equal halves of current estimated_hours.
    """
    with transaction.atomic():
        try:
            parent = Task.objects.select_for_update().get(pk=task_id, parent__isnull=True)
        except Task.DoesNotExist:
            return {"success": False, "error": f"Task {task_id} not found or is a subtask"}

        total = parent.estimated_hours
        if not total or total <= 0:
            return {"success": False, "error": "Task has no estimated_hours to split"}

        total_f = float(total)
        if phase1_hours is None and phase2_hours is None:
            phase1_hours = round(total_f / 2, 2)
            phase2_hours = round(total_f - phase1_hours, 2)
        elif phase1_hours is None or phase2_hours is None:
            return {"success": False, "error": "Provide both phase1_hours and phase2_hours"}
        if phase1_hours <= 0 or phase2_hours <= 0:
            return {"success": False, "error": "Phase hours must be positive"}

        parent.estimated_hours = Decimal(str(phase1_hours)).quantize(Decimal("0.01"))
        parent.save(update_fields=["estimated_hours", "updated_at"])

        child = Task.objects.create(
            project=parent.project,
            section=parent.section,
            name=f"{parent.name} (phase 2)",
            description=parent.description,
            assignee=parent.assignee,
            assigned_by=parent.assigned_by,
            parent=parent,
            status=TaskStatusChoices.PENDING,
            estimated_hours=Decimal(str(phase2_hours)).quantize(Decimal("0.01")),
            task_type=parent.task_type,
            complexity=parent.complexity,
            due_at=parent.due_at,
        )

    return {
        "success": True,
        "parent_task_id": parent.pk,
        "child_task_id": child.pk,
        "phase1_hours": float(parent.estimated_hours),
        "phase2_hours": float(child.estimated_hours),
    }
