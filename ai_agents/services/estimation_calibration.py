"""
Throttle A4 — weekly calibration of EstimationBaseline from completed tasks + TimeTracker.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MIN_SAMPLE_COUNT = 3


def _hours_from_duration_seconds(total_seconds: float) -> Decimal:
    return Decimal(str(total_seconds / 3600.0)).quantize(Decimal("0.01"))


def _percentile(values: list[Decimal], pct: float) -> Decimal:
    """Linear interpolation percentile on sorted Decimal values."""
    if not values:
        raise ValueError("empty values")
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    d0 = float(sorted_vals[f])
    d1 = float(sorted_vals[c])
    return Decimal(str(d0 + (d1 - d0) * (k - f))).quantize(Decimal("0.01"))


def aggregate_completed_task_hours() -> dict[tuple[str, str], dict[str, Any]]:
    """
    Group actual hours by (task_type, complexity).

    Each completed task contributes one sample: sum of TimeTracker.total_duration
    on that task. Tasks with zero tracked time are excluded.
    """
    from project.constants import TaskStatusChoices
    from project.models import Task

    groups: dict[tuple[str, str], list[Decimal]] = defaultdict(list)

    qs = (
        Task.objects.filter(
            status=TaskStatusChoices.COMPLETED,
            task_type__isnull=False,
            complexity__isnull=False,
        )
        .exclude(task_type="")
        .exclude(complexity="")
    )

    for task in qs:
        total_seconds = sum(
            tt.total_duration.total_seconds()
            for tt in task.user_time_trackers.all()
        )
        if total_seconds <= 0:
            continue
        hours = _hours_from_duration_seconds(total_seconds)
        groups[(task.task_type, task.complexity)].append(hours)

    result: dict[tuple[str, str], dict[str, Any]] = {}
    for key, samples in groups.items():
        if len(samples) < MIN_SAMPLE_COUNT:
            continue
        floats = [float(s) for s in samples]
        result[key] = {
            "sample_count": len(samples),
            "average_hours": Decimal(str(statistics.mean(floats))).quantize(
                Decimal("0.01")
            ),
            "median_hours": Decimal(str(statistics.median(floats))).quantize(
                Decimal("0.01")
            ),
            "p75_hours": _percentile(samples, 75.0),
        }
    return result


def calibrate_estimation_model() -> dict[str, int]:
    """
    Upsert EstimationBaseline rows where sample_count >= 3.
    Remove baseline rows for pairs that no longer meet the threshold.
    """
    from ai_agents.models import EstimationBaseline

    stats = aggregate_completed_task_hours()
    now = timezone.now()
    upserted = 0
    removed = 0

    with transaction.atomic():
        for (task_type, complexity), data in stats.items():
            EstimationBaseline.objects.update_or_create(
                task_type=task_type,
                complexity=complexity,
                defaults={
                    "average_hours": data["average_hours"],
                    "median_hours": data["median_hours"],
                    "p75_hours": data["p75_hours"],
                    "sample_count": data["sample_count"],
                    "last_calibrated_at": now,
                },
            )
            upserted += 1

        valid_keys = set(stats.keys())
        stale = EstimationBaseline.objects.all()
        for row in stale:
            key = (row.task_type, row.complexity)
            if key not in valid_keys:
                row.delete()
                removed += 1

    logger.info(
        "Estimation calibration complete: upserted=%s removed=%s",
        upserted,
        removed,
    )
    return {"upserted": upserted, "removed": removed, "groups": len(stats)}
