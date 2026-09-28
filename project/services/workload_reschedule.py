"""Throttle A14 — apply reschedule recommendations (shift task dates)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from project.models import Task


def apply_task_reschedule(
    task_id: int,
    *,
    shift_days: int = 7,
) -> dict[str, Any]:
    """Push start_at and due_at forward by shift_days (default 1 week)."""
    if shift_days < 1:
        return {"success": False, "error": "shift_days must be at least 1"}

    with transaction.atomic():
        try:
            task = Task.objects.select_for_update().get(pk=task_id)
        except Task.DoesNotExist:
            return {"success": False, "error": f"Task {task_id} not found"}

        updates: list[str] = []
        if task.due_at:
            task.due_at = task.due_at + timedelta(days=shift_days)
            updates.append("due_at")
        if task.start_at:
            task.start_at = task.start_at + timedelta(days=shift_days)
            updates.append("start_at")
        elif task.due_at and "start_at" not in updates:
            task.start_at = task.due_at - timedelta(days=1)
            updates.append("start_at")

        if not updates:
            return {"success": False, "error": "Task has no dates to reschedule"}

        updates.append("updated_at")
        task.save(update_fields=updates)

    return {
        "success": True,
        "task_id": task.pk,
        "shift_days": shift_days,
        "start_at": task.start_at.isoformat() if task.start_at else None,
        "due_at": task.due_at.isoformat() if task.due_at else None,
    }
