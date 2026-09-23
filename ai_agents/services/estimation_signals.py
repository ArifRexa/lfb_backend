"""
Throttle A8 — Phase 3 EstimationSignal computation from TimeTracker history.
"""

from __future__ import annotations

import logging
import statistics
from collections import defaultdict
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

logger = logging.getLogger(__name__)

MIN_SIGNAL_SAMPLES = 5

SIGNAL_PERSON = "person_velocity"
SIGNAL_CLIENT = "client_multiplier"
SIGNAL_REVISION = "revision_probability"


def _hours_from_task(task) -> Decimal | None:
    total_seconds = sum(
        tt.total_duration.total_seconds() for tt in task.user_time_trackers.all()
    )
    if total_seconds <= 0:
        return None
    return Decimal(str(total_seconds / 3600.0)).quantize(Decimal("0.01"))


def _baseline_average(task_type: str, complexity: str) -> Decimal | None:
    from ai_agents.models import EstimationBaseline

    row = (
        EstimationBaseline.objects.filter(
            task_type=task_type,
            complexity=complexity,
            sample_count__gte=3,
        )
        .only("average_hours")
        .first()
    )
    if row is None:
        return None
    return row.average_hours


def _completed_tasks_qs():
    from project.constants import TaskStatusChoices
    from project.models import Task

    return (
        Task.objects.filter(
            status=TaskStatusChoices.COMPLETED,
            task_type__isnull=False,
            complexity__isnull=False,
        )
        .exclude(task_type="")
        .exclude(complexity="")
        .select_related("project", "assignee")
        .prefetch_related("user_time_trackers")
    )


def aggregate_person_velocity_signals() -> dict[tuple[str, str, int], dict[str, Any]]:
    groups: dict[tuple[str, str, int], list[Decimal]] = defaultdict(list)
    for task in _completed_tasks_qs():
        if not task.assignee_id:
            continue
        hours = _hours_from_task(task)
        if hours is None:
            continue
        key = (task.task_type, task.complexity, task.assignee_id)
        groups[key].append(hours)

    result: dict[tuple[str, str, int], dict[str, Any]] = {}
    for (task_type, complexity, user_id), samples in groups.items():
        if len(samples) < MIN_SIGNAL_SAMPLES:
            continue
        baseline = _baseline_average(task_type, complexity)
        if baseline is None or baseline <= 0:
            continue
        actual_avg = Decimal(str(statistics.mean([float(s) for s in samples]))).quantize(
            Decimal("0.001")
        )
        multiplier = (actual_avg / baseline).quantize(Decimal("0.001"))
        result[(task_type, complexity, user_id)] = {
            "multiplier": multiplier,
            "sample_count": len(samples),
        }
    return result


def aggregate_client_multiplier_signals() -> dict[tuple[str, str, int], dict[str, Any]]:
    groups: dict[tuple[str, str, int], list[Decimal]] = defaultdict(list)
    for task in _completed_tasks_qs():
        if not task.project_id or not task.project.client_id:
            continue
        hours = _hours_from_task(task)
        if hours is None:
            continue
        key = (task.task_type, task.complexity, task.project.client_id)
        groups[key].append(hours)

    result: dict[tuple[str, str, int], dict[str, Any]] = {}
    for (task_type, complexity, client_id), samples in groups.items():
        if len(samples) < MIN_SIGNAL_SAMPLES:
            continue
        baseline = _baseline_average(task_type, complexity)
        if baseline is None or baseline <= 0:
            continue
        actual_avg = Decimal(str(statistics.mean([float(s) for s in samples]))).quantize(
            Decimal("0.001")
        )
        multiplier = (actual_avg / baseline).quantize(Decimal("0.001"))
        result[(task_type, complexity, client_id)] = {
            "multiplier": multiplier,
            "sample_count": len(samples),
        }
    return result


def aggregate_revision_probability_signals() -> dict[tuple[str, str, int], dict[str, Any]]:
    from project.constants import TaskStatusChoices
    from project.models import Task

    child_exists = Task.objects.filter(parent_id=OuterRef("pk"))
    parents = (
        Task.objects.filter(
            parent__isnull=True,
            task_type__isnull=False,
            complexity__isnull=False,
            project__client_id__isnull=False,
        )
        .exclude(status__in=[TaskStatusChoices.CANCELLED, TaskStatusChoices.ARCHIVED])
        .exclude(task_type="")
        .exclude(complexity="")
        .annotate(has_child=Exists(child_exists))
    )

    totals: dict[tuple[str, str, int], int] = defaultdict(int)
    revisions: dict[tuple[str, str, int], int] = defaultdict(int)
    for task in parents.iterator():
        key = (task.task_type, task.complexity, task.project.client_id)
        totals[key] += 1
        if task.has_child:
            revisions[key] += 1

    result: dict[tuple[str, str, int], dict[str, Any]] = {}
    for key, total in totals.items():
        if total < MIN_SIGNAL_SAMPLES:
            continue
        rate = Decimal(str(revisions[key] / total)).quantize(Decimal("0.001"))
        result[key] = {
            "multiplier": rate,
            "sample_count": total,
        }
    return result


def compute_estimation_signals() -> dict[str, int]:
    from ai_agents.models import EstimationSignal

    now = timezone.now()
    person = aggregate_person_velocity_signals()
    client = aggregate_client_multiplier_signals()
    revision = aggregate_revision_probability_signals()

    upserted = 0
    valid_keys: set[tuple] = set()

    with transaction.atomic():
        for (task_type, complexity, user_id), data in person.items():
            EstimationSignal.objects.update_or_create(
                signal_type=SIGNAL_PERSON,
                task_type=task_type,
                complexity=complexity,
                user_id=user_id,
                client_id=None,
                defaults={
                    "multiplier": data["multiplier"],
                    "sample_count": data["sample_count"],
                    "last_computed_at": now,
                },
            )
            valid_keys.add((SIGNAL_PERSON, task_type, complexity, user_id, None))
            upserted += 1

        for (task_type, complexity, client_id), data in client.items():
            EstimationSignal.objects.update_or_create(
                signal_type=SIGNAL_CLIENT,
                task_type=task_type,
                complexity=complexity,
                user_id=None,
                client_id=client_id,
                defaults={
                    "multiplier": data["multiplier"],
                    "sample_count": data["sample_count"],
                    "last_computed_at": now,
                },
            )
            valid_keys.add((SIGNAL_CLIENT, task_type, complexity, None, client_id))
            upserted += 1

        for (task_type, complexity, client_id), data in revision.items():
            EstimationSignal.objects.update_or_create(
                signal_type=SIGNAL_REVISION,
                task_type=task_type,
                complexity=complexity,
                user_id=None,
                client_id=client_id,
                defaults={
                    "multiplier": data["multiplier"],
                    "sample_count": data["sample_count"],
                    "last_computed_at": now,
                },
            )
            valid_keys.add((SIGNAL_REVISION, task_type, complexity, None, client_id))
            upserted += 1

        removed = 0
        for row in EstimationSignal.objects.all():
            key = (
                row.signal_type,
                row.task_type,
                row.complexity,
                row.user_id,
                row.client_id,
            )
            if key not in valid_keys:
                row.delete()
                removed += 1

    logger.info(
        "Estimation signals complete: upserted=%s removed=%s person=%s client=%s revision=%s",
        upserted,
        removed,
        len(person),
        len(client),
        len(revision),
    )
    return {
        "upserted": upserted,
        "removed": removed,
        "person_groups": len(person),
        "client_groups": len(client),
        "revision_groups": len(revision),
    }
