"""
Throttle A12 — aggregate TaskPlanFeedback for task planner prompt context.

Source of truth for feedback rows: POST /projects/{id}/plan-feedback/ (B21).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from django.conf import settings

from project.constants import TaskPlanFeedbackActionChoices
from project.models import TaskPlanFeedback

# Implementation decision (not spec-defined): align with A4 EstimationBaseline upsert gate.
def _min_feedback_rows() -> int:
    return int(getattr(settings, "TASK_PLAN_LEARNING_MIN_ROWS", 3))


MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE: int = _min_feedback_rows()


def _normalize_project_type(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return value or "other"


def aggregate_feedback_by_project_type() -> dict[str, dict[str, Any]]:
    """
    Summarize plan feedback grouped by project_type.

    Returns {project_type: {count, actions: Counter-like dict, sample_reasons: [str]}}.
    """
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "actions": Counter(), "sample_reasons": []}
    )
    qs = TaskPlanFeedback.objects.order_by("-created_at").iterator(chunk_size=200)
    for row in qs:
        ptype = _normalize_project_type(row.project_type)
        bucket = buckets[ptype]
        bucket["count"] += 1
        bucket["actions"][row.action_taken] += 1
        reason = (row.reason or "").strip()
        if reason and len(bucket["sample_reasons"]) < 5:
            bucket["sample_reasons"].append(reason[:240])
    return dict(buckets)


def build_planner_learning_context(project_type: str | None) -> str:
    """
    Text block for task planner when enough feedback exists for this project_type.
    Returns empty string when below MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE.
    """
    ptype = _normalize_project_type(project_type)
    aggregates = aggregate_feedback_by_project_type()
    data = aggregates.get(ptype)
    if not data or data["count"] < _min_feedback_rows():
        return ""

    actions: Counter = data["actions"]
    lines = [
        f"Learned plan preferences for project type «{ptype}» "
        f"(from {data['count']} prior PM review(s) via tutorial/plan feedback):",
    ]
    if actions.get(TaskPlanFeedbackActionChoices.EDITED):
        lines.append(
            f"- PMs often edit AI suggestions ({actions[TaskPlanFeedbackActionChoices.EDITED]} edits)."
        )
    if actions.get(TaskPlanFeedbackActionChoices.REORDERED):
        lines.append(
            f"- Sequencing changes are common ({actions[TaskPlanFeedbackActionChoices.REORDERED]} reorders)."
        )
    if actions.get(TaskPlanFeedbackActionChoices.SKIPPED):
        lines.append(
            f"- Some suggested tasks are skipped ({actions[TaskPlanFeedbackActionChoices.SKIPPED]} skipped)."
        )
    for reason in data["sample_reasons"][:3]:
        lines.append(f'- PM note: "{reason}"')
    lines.append(
        "Apply these patterns when ordering tasks, choosing assignees, and setting estimates."
    )
    return "\n".join(lines)
