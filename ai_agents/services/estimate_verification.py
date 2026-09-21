"""Throttle B22 / A13 — estimate verification badge helpers."""

from __future__ import annotations

from decimal import Decimal

from django.db.models import Count, Q, Sum

from project.constants import TaskStatusChoices
from project.models import Task

TERMINAL_STATUSES = {
    TaskStatusChoices.COMPLETED,
    TaskStatusChoices.CANCELLED,
    TaskStatusChoices.ARCHIVED,
}

LOW_PROGRESS_SUBTASK_RATIO = Decimal("0.5")
TIME_TRIGGER_RATIO = Decimal("0.5")


def logged_hours_for_task(task: Task) -> Decimal:
    """
    Sum assignee TimeTracker hours; fallback to timer_elapsed when no tracker rows
    and the assignee timer is running.
    """
    if not task.assignee_id:
        return Decimal("0")

    total = task.user_time_trackers.filter(user_id=task.assignee_id).aggregate(
        s=Sum("total_duration")
    )["s"]
    if total and total.total_seconds() > 0:
        return Decimal(str(total.total_seconds() / 3600.0)).quantize(Decimal("0.01"))

    if task.is_timer_running and task.timer_elapsed:
        seconds = task.timer_elapsed.total_seconds()
        if seconds > 0:
            return Decimal(str(seconds / 3600.0)).quantize(Decimal("0.01"))
    return Decimal("0")


def subtask_progress_counts(task: Task) -> tuple[int, int]:
    """Match TaskViewSet annotation semantics (non-archived subtasks)."""
    agg = task.subtasks.exclude(status=TaskStatusChoices.ARCHIVED).aggregate(
        total=Count("id"),
        completed=Count("id", filter=Q(status=TaskStatusChoices.COMPLETED)),
    )
    return int(agg["total"] or 0), int(agg["completed"] or 0)


def has_low_progress(task: Task) -> bool:
    """
    Parent: completed/total subtasks < 0.5.
    Leaf (no subtasks): satisfied when time trigger applies — implementation
    assumption documented in plan (spec lacks leaf progress metric).
    """
    total, completed = subtask_progress_counts(task)
    if total == 0:
        return True
    ratio = Decimal(str(completed)) / Decimal(str(total))
    return ratio < LOW_PROGRESS_SUBTASK_RATIO


def should_fire_estimate_verification(task: Task) -> bool:
    if task.status in TERMINAL_STATUSES:
        return False
    if task.status != TaskStatusChoices.IN_PROGRESS:
        return False
    if not task.estimated_hours or task.estimated_hours <= 0:
        return False
    logged = logged_hours_for_task(task)
    ratio = logged / Decimal(str(task.estimated_hours))
    if ratio <= TIME_TRIGGER_RATIO:
        return False
    return has_low_progress(task)


def check_task_estimate_verification(task: Task) -> bool:
    """Badge rule check — True when badge should be open."""
    return should_fire_estimate_verification(task)
