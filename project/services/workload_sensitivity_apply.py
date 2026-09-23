"""Throttle A14 — apply a single sensitivity recommendation."""

from __future__ import annotations

from typing import Any

from project.services.workload_reassign import apply_workload_reassignments
from project.services.workload_reschedule import apply_task_reschedule
from project.services.workload_split import apply_task_split


def apply_sensitivity_recommendation(
    recommendation: dict[str, Any],
    *,
    period_start,
    period_end,
    acting_user,
) -> dict[str, Any]:
    move_type = recommendation.get("move_type")
    if move_type == "reassign":
        item = {
            "task_id": recommendation["task_id"],
            "new_assignee_id": recommendation["to_user_id"],
        }
        return apply_workload_reassignments(
            [item],
            period_start=period_start,
            period_end=period_end,
            acting_user=acting_user,
        )
    if move_type == "reschedule":
        return apply_task_reschedule(
            int(recommendation["task_id"]),
            shift_days=int(recommendation.get("shift_days") or 7),
        )
    if move_type == "split":
        return apply_task_split(
            int(recommendation["task_id"]),
            phase1_hours=recommendation.get("phase1_hours"),
            phase2_hours=recommendation.get("phase2_hours"),
        )
    return {"success": False, "error": f"Unknown move_type {move_type!r}"}
