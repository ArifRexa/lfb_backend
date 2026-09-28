"""
Throttle A12 — aggregate TaskPlanFeedback for task planner prompt context.

Source of truth for feedback rows: POST /projects/{id}/plan-feedback/ (B21).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from django.conf import settings

from django.utils import timezone

from project.constants import TaskPlanFeedbackActionChoices
from project.models import TaskPlanFeedback

# Implementation decision (not spec-defined): align with A4 EstimationBaseline upsert gate.
def _min_feedback_rows() -> int:
    return int(getattr(settings, "TASK_PLAN_LEARNING_MIN_ROWS", 3))


MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE: int = _min_feedback_rows()


def _normalize_project_type(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return value or "other"


def persist_learning_snapshots(aggregates: dict[str, dict[str, Any]] | None = None) -> dict[str, int]:
    """
    Upsert TaskPlanLearningSnapshot rows from live aggregates (A12 periodic job).
    """
    from ai_agents.models import TaskPlanLearningSnapshot

    if aggregates is None:
        aggregates = aggregate_feedback_by_project_type()
    now = timezone.now()
    upserted = 0
    for ptype, data in aggregates.items():
        actions = dict(data.get("actions") or {})
        TaskPlanLearningSnapshot.objects.update_or_create(
            project_type=ptype,
            defaults={
                "feedback_count": int(data.get("count") or 0),
                "actions": dict(actions),
                "sample_reasons": list(data.get("sample_reasons") or []),
                "aggregated_at": now,
            },
        )
        upserted += 1
    stale = TaskPlanLearningSnapshot.objects.exclude(project_type__in=aggregates.keys())
    removed = stale.count()
    stale.delete()
    return {"upserted": upserted, "removed": removed}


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
    data = _snapshot_for_project_type(ptype)
    if data is None:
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


def _snapshot_for_project_type(project_type: str) -> dict[str, Any] | None:
    """Prefer pre-aggregated snapshot (A12 Celery); fall back to live query."""
    from ai_agents.models import TaskPlanLearningSnapshot

    row = TaskPlanLearningSnapshot.objects.filter(project_type=project_type).first()
    if not row:
        return None
    actions = row.actions or {}
    return {
        "count": row.feedback_count,
        "actions": Counter(actions),
        "sample_reasons": list(row.sample_reasons or []),
    }
