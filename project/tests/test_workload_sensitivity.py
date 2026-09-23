"""B20 — analyze_workload_sensitivity service tests."""

from datetime import datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.services.workload_sensitivity import analyze_workload_sensitivity
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"ws_{_counter}@example.com",
        "username": f"ws_{_counter}",
        "name": f"WS User {_counter}",
        "password": "Password123",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
        "weekly_capacity_hours": Decimal("32"),
        "non_scout_weekly_hours": Decimal("0"),
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def _weekday(d=None):
    d = d or timezone.localdate()
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _due_on(day):
    return timezone.make_aware(datetime.combine(day, datetime.min.time()))


class WorkloadSensitivityServiceTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Sens P", code="SENS-1")
        self.day = _weekday()

    def test_moveable_excludes_capacity_free_blocked(self):
        overloaded = _make_user()
        light = _make_user()
        blocked = Task.objects.create(
            project=self.project,
            name="Blocked external",
            assignee=overloaded,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("10"),
            due_at=_due_on(self.day),
        )
        blocked._blocking_reason = "Waiting on client approval"
        blocked.status = TaskStatusChoices.BLOCKED
        blocked.save()

        Task.objects.create(
            project=self.project,
            name="Heavy",
            assignee=overloaded,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("6"),
            due_at=_due_on(self.day),
        )

        result = analyze_workload_sensitivity(
            users=[overloaded, light],
            period_start=self.day,
            period_end=self.day,
            target_utilization_pct=90.0,
        )
        blocked_row = next(
            t for t in result["moveable_tasks"] if t["task_id"] == blocked.pk
        )
        self.assertFalse(blocked_row["moveable"])
        self.assertEqual(blocked_row["ineligible_reason"], "capacity_free_blocked")

    def test_ranking_prefers_lower_team_max_utilization(self):
        """Locked sort: min post-move max util, then over-target count, then task_id."""
        hot = _make_user(name="Hot")
        warm = _make_user(name="Warm")
        cool = _make_user(name="Cool")

        mon = self.day
        fri = mon + timedelta(days=4)

        Task.objects.create(
            project=self.project,
            name="Warm baseline",
            assignee=warm,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("8"),
            due_at=_due_on(fri),
        )
        Task.objects.create(
            project=self.project,
            name="Cool baseline",
            assignee=cool,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("4"),
            due_at=_due_on(fri),
        )

        big = Task.objects.create(
            project=self.project,
            name="Big move",
            assignee=hot,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("22"),
            due_at=_due_on(fri),
        )
        small = Task.objects.create(
            project=self.project,
            name="Small move",
            assignee=hot,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("10"),
            due_at=_due_on(fri),
        )

        result = analyze_workload_sensitivity(
            users=[hot, warm, cool],
            period_start=mon,
            period_end=fri,
            target_utilization_pct=90.0,
        )
        moves_for_hot = [
            m
            for m in result["moves"]
            if m["from_user_id"] == hot.pk and m["move_type"] == "reassign"
        ]
        self.assertGreaterEqual(len(moves_for_hot), 2)
        ranked_ids = [m["task_id"] for m in moves_for_hot]
        self.assertIn(big.pk, ranked_ids)
        self.assertIn(small.pk, ranked_ids)
        self.assertLess(
            ranked_ids.index(small.pk),
            ranked_ids.index(big.pk),
            "10h move should rank before 22h move (lower team max util)",
        )
