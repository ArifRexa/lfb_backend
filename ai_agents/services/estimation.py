"""
Throttle Phase 1 — static bootstrap estimation engine.

Phase 1 defaults are deliberately rough: their job is to not be zero.
Phases 2–3 (EstimationBaseline calibration, EstimationSignal multipliers)
replace them progressively when data exists.

Used by Task.save() auto-population (A2) and the generate_tasks bulk path.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from django.db import DatabaseError

logger = logging.getLogger(__name__)

ABSOLUTE_FALLBACK_HOURS = 4.0

# (task_type, complexity) → estimated hours
STATIC_DEFAULTS: dict[tuple[str, str], float] = {
    ("production", "simple"): 2.0,
    ("production", "medium"): 5.0,
    ("production", "complex"): 12.0,
    ("design", "simple"): 3.0,
    ("design", "medium"): 8.0,
    ("design", "complex"): 24.0,
    ("photography", "simple"): 2.0,
    ("photography", "medium"): 4.0,
    ("photography", "complex"): 8.0,
    ("video_edit", "simple"): 3.0,
    ("video_edit", "medium"): 6.0,
    ("video_edit", "complex"): 15.0,
    ("warehouse", "simple"): 0.5,
    ("warehouse", "medium"): 1.5,
    ("warehouse", "complex"): 3.0,
    ("social_post", "simple"): 1.0,
    ("social_post", "medium"): 2.5,
    ("social_post", "complex"): 5.0,
    ("system", "simple"): 1.0,
    ("system", "medium"): 3.0,
    ("system", "complex"): 8.0,
}

COMPLEX_SIGNALS = [
    "brand",
    "identity",
    "rebrand",
    "full",
    "complete",
    "suite",
    "campaign",
]
SIMPLE_SIGNALS = [
    "quick",
    "edit",
    "tweak",
    "fix",
    "update",
    "small",
    "minor",
    "swap",
]


def infer_complexity(name: str, description: str = "") -> str:
    """
    Infer simple / medium / complex from task title and description.

    Complex signals win over simple when both appear.
    Default is medium when no signal matches.
    """
    text = f"{name} {description}".lower()
    if any(s in text for s in COMPLEX_SIGNALS):
        return "complex"
    if any(s in text for s in SIMPLE_SIGNALS):
        return "simple"
    return "medium"


def _baseline_hours(task_type: str | None, complexity: str | None) -> float | None:
    """
    Soft Phase-2 lookup. Returns average_hours when a baseline row exists.

    Gracefully returns None when the table is missing (no migration yet),
    empty, or the query fails — Phase 1 must not break on absent baselines.

    Query runs inside transaction.atomic() so a missing-table ProgrammingError
    rolls back only a savepoint and does not abort Task.save()'s transaction.
    """
    if not task_type or not complexity:
        return None

    from django.db import transaction

    try:
        from ai_agents.models import EstimationBaseline
    except ImportError as exc:
        logger.debug("[estimate_task_hours] baseline import skipped: %s", exc)
        return None

    try:
        with transaction.atomic():
            row = (
                EstimationBaseline.objects.filter(
                    task_type=task_type,
                    complexity=complexity,
                    sample_count__gte=3,
                )
                .only("average_hours", "sample_count")
                .first()
            )
    except DatabaseError as exc:
        logger.debug("[estimate_task_hours] baseline lookup skipped: %s", exc)
        return None
    except Exception as exc:  # pragma: no cover — defensive
        logger.debug("[estimate_task_hours] baseline lookup error: %s", exc)
        return None

    if row is None:
        return None
    return float(row.average_hours)


def _apply_estimation_signals(
    hours: float,
    *,
    task_type: str | None,
    complexity: str | None,
    assignee: Any = None,
    client: Any = None,
) -> float:
    """
    Phase 3 — apply person_velocity and client_multiplier when sample_count >= 5.
    Revision probability rows are stored but not applied to hours (approved decision).
    """
    if not task_type or not complexity:
        return hours

    assignee_id = getattr(assignee, "pk", None) if assignee else None
    client_id = getattr(client, "pk", None) if client else None
    if not assignee_id and not client_id:
        return hours

    from django.db import DatabaseError, transaction

    try:
        from ai_agents.models import EstimationSignal
    except ImportError:
        return hours

    multiplier = 1.0
    try:
        with transaction.atomic():
            if assignee_id:
                person = (
                    EstimationSignal.objects.filter(
                        signal_type="person_velocity",
                        task_type=task_type,
                        complexity=complexity,
                        user_id=assignee_id,
                        client_id__isnull=True,
                        sample_count__gte=5,
                    )
                    .only("multiplier")
                    .first()
                )
                if person is not None:
                    multiplier *= float(person.multiplier)

            if client_id:
                client_row = (
                    EstimationSignal.objects.filter(
                        signal_type="client_multiplier",
                        task_type=task_type,
                        complexity=complexity,
                        client_id=client_id,
                        user_id__isnull=True,
                        sample_count__gte=5,
                    )
                    .only("multiplier")
                    .first()
                )
                if client_row is not None:
                    multiplier *= float(client_row.multiplier)
    except DatabaseError as exc:
        logger.debug("[estimate_task_hours] signal lookup skipped: %s", exc)
        return hours

    return float(hours) * multiplier


def estimate_task_hours(
    task_type: str | None,
    complexity: str | None,
    name: str,
    description: str = "",
    assignee: Any = None,
    client: Any = None,
) -> float:
    """
    Resolve estimated hours for a task.

    Strategy:
      1. EstimationBaseline (Phase 2) when a calibrated row exists
      2. EstimationSignals (Phase 3) — no-op until model exists
      3. STATIC_DEFAULTS for (task_type, complexity)
      4. Absolute fallback 4.0h
    """
    hours = _baseline_hours(task_type, complexity)
    if hours is None:
        key = (task_type or "", complexity or "")
        hours = STATIC_DEFAULTS.get(key, ABSOLUTE_FALLBACK_HOURS)

    hours = _apply_estimation_signals(
        hours,
        task_type=task_type,
        complexity=complexity,
        assignee=assignee,
        client=client,
    )
    return float(hours)


def apply_estimation_fields(task) -> list[str]:
    """
    Fill null task_type / complexity / estimated_hours on a Task instance.

    Does not save. Returns the list of field names that were mutated.
    Safe to call for both save()-path and bulk_create pre-population.
    """
    from project.services.task_routing import infer_task_type

    mutated: list[str] = []
    name = getattr(task, "name", "") or ""
    description = (
        getattr(task, "description_text", None)
        or getattr(task, "description", None)
        or ""
    )

    if not task.task_type:
        inferred = infer_task_type(name, description)
        if inferred:
            task.task_type = inferred
            mutated.append("task_type")

    if not task.complexity:
        task.complexity = infer_complexity(name, description)
        mutated.append("complexity")

    if task.estimated_hours is None:
        client = None
        project = getattr(task, "project", None)
        if project is not None:
            client = getattr(project, "client", None)
        hours = estimate_task_hours(
            task.task_type,
            task.complexity,
            name,
            description,
            assignee=getattr(task, "assignee", None),
            client=client,
        )
        task.estimated_hours = Decimal(str(hours))
        mutated.append("estimated_hours")

    return mutated
