"""
Throttle B11 — utilization overload badge scan.
"""

from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.conf import settings
from django.utils import timezone

from ai_agents.models import Badge, UtilizationAlertState
from ai_agents.services.utilization_alerts import (
    RULE_KEY_HEAVY,
    RULE_KEY_OVERLOADED,
    run_utilization_overload_scan,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"util_{_counter}@example.com",
        "username": f"util_{_counter}",
        "name": f"Util User {_counter}",
        "password": "Password123",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


class UtilizationOverloadBadgeTests(TestCase):
    def setUp(self):
        self.owner = _make_user(
            email="michael@example.com",
            username="michael@example.com",
            name="Michael",
            role=UserRoleChoices.OWNER,
        )
        self.worker = _make_user(
            weekly_capacity_hours=Decimal("32"),
            non_scout_weekly_hours=Decimal("0"),
        )
        self.project = Project.objects.create(name="W", code="W-1")

    def _schedule_heavy_load(self, *, on_date=None):
        """Enough estimated hours to exceed 85% for a single workday period."""
        on_date = on_date or timezone.localdate()
        while on_date.weekday() >= 5:
            on_date += timedelta(days=1)
        due = timezone.make_aware(datetime.combine(on_date, datetime.min.time()))
        Task.objects.create(
            project=self.project,
            name="Big task",
            assignee=self.worker,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("30"),
            due_at=due,
        )
        return on_date

    def test_cross_85_creates_badge_once(self):
        day = self._schedule_heavy_load()
        first = run_utilization_overload_scan(period_start=day, period_end=day)
        self.assertGreaterEqual(first["heavy_created"], 1)

        user_ct = ContentType.objects.get_for_model(self.worker)
        badges = Badge.objects.filter(
            rule_key=RULE_KEY_HEAVY,
            content_type=user_ct,
            object_id=self.worker.pk,
            resolved_at__isnull=True,
        )
        self.assertEqual(badges.count(), 1)
        self.assertEqual(badges.first().owner_id, self.owner.pk)

        second = run_utilization_overload_scan(period_start=day, period_end=day)
        self.assertEqual(second["heavy_created"], 0)

    def test_drop_below_resets_and_refires(self):
        day = self._schedule_heavy_load()
        run_utilization_overload_scan(period_start=day, period_end=day)

        state = UtilizationAlertState.objects.get(
            user=self.worker, threshold_key="85"
        )
        state.is_above = True
        state.save()

        Task.objects.filter(assignee=self.worker).update(estimated_hours=Decimal("1"))
        run_utilization_overload_scan(period_start=day, period_end=day)
        state.refresh_from_db()
        self.assertFalse(state.is_above)

        Task.objects.filter(assignee=self.worker).update(estimated_hours=Decimal("30"))
        result = run_utilization_overload_scan(period_start=day, period_end=day)
        self.assertGreaterEqual(result["heavy_created"], 1)

    def test_beat_schedule_entry(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("run-utilization-overload-scan", schedule)
        self.assertEqual(
            schedule["run-utilization-overload-scan"]["task"],
            "ai_agents.run_utilization_overload_scan",
        )

    def test_calibrate_beat_schedule_entry(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("calibrate-estimation-model", schedule)
        self.assertEqual(
            schedule["calibrate-estimation-model"]["task"],
            "ai_agents.calibrate_estimation_model",
        )
