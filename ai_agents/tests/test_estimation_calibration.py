"""
Throttle A4 — EstimationBaseline calibration tests.
"""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from ai_agents.models import EstimationBaseline
from ai_agents.services.estimation import estimate_task_hours
from ai_agents.services.estimation_calibration import (
    aggregate_completed_task_hours,
    calibrate_estimation_model,
)
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task, TimeTracker
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"user_{_counter}@example.com",
        "username": f"user_{_counter}",
        "name": f"User {_counter}",
        "password": "Password123",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


class EstimationCalibrationTests(TestCase):
    def setUp(self):
        self.user = _make_user()
        self.project = Project.objects.create(name="Cal Project", code="CAL-1")

    def _completed_task(self, hours: float, index: int = 0) -> Task:
        task = Task.objects.create(
            project=self.project,
            name=f"Design task {index}",
            assignee=self.user,
            status=TaskStatusChoices.COMPLETED,
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
            estimated_hours=Decimal("8"),
        )
        TimeTracker.objects.create(
            user=self.user,
            task=task,
            date=timezone.localdate(),
            total_duration=timedelta(hours=hours),
        )
        return task

    def test_aggregate_requires_three_samples(self):
        self._completed_task(2.0, 0)
        self._completed_task(4.0, 1)
        stats = aggregate_completed_task_hours()
        self.assertNotIn((TaskTypeChoices.DESIGN, TaskComplexityChoices.MEDIUM), stats)

        self._completed_task(6.0, 2)
        stats = aggregate_completed_task_hours()
        key = (TaskTypeChoices.DESIGN, TaskComplexityChoices.MEDIUM)
        self.assertIn(key, stats)
        self.assertEqual(stats[key]["sample_count"], 3)
        self.assertEqual(stats[key]["average_hours"], Decimal("4.00"))

    def test_calibrate_upserts_and_estimate_uses_baseline(self):
        self._completed_task(2.0, 0)
        self._completed_task(4.0, 1)
        self._completed_task(6.0, 2)

        result = calibrate_estimation_model()
        self.assertEqual(result["upserted"], 1)

        row = EstimationBaseline.objects.get(
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
        )
        self.assertGreaterEqual(row.sample_count, 3)
        hours = estimate_task_hours("design", "medium", "Logo", "")
        self.assertEqual(hours, float(row.average_hours))

    def test_baseline_ignored_when_sample_below_three(self):
        EstimationBaseline.objects.create(
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.MEDIUM,
            average_hours=Decimal("99.00"),
            median_hours=Decimal("99.00"),
            sample_count=2,
            p75_hours=Decimal("99.00"),
            last_calibrated_at=timezone.now(),
        )
        hours = estimate_task_hours("design", "medium", "Logo", "")
        self.assertEqual(hours, 8.0)

    def test_zero_time_tracker_tasks_excluded(self):
        for i in range(3):
            Task.objects.create(
                project=self.project,
                name=f"No time {i}",
                assignee=self.user,
                status=TaskStatusChoices.COMPLETED,
                task_type=TaskTypeChoices.DESIGN,
                complexity=TaskComplexityChoices.SIMPLE,
            )
        stats = aggregate_completed_task_hours()
        self.assertEqual(stats, {})
