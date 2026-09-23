"""A14 — AnalyzeWorkloadSensitivityTool parity with B20 service wrapper."""

from datetime import datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from ai_agents.services.workload_sensitivity_tool import run_workload_sensitivity_analysis
from ai_agents.tools.workload_sensitivity_tools import AnalyzeWorkloadSensitivityTool
from project.constants import TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"a14_{_counter}@example.com",
        "username": f"a14_{_counter}",
        "name": f"A14 User {_counter}",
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


class WorkloadSensitivityToolTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="A14 P", code="A14-1")
        self.day = _weekday()
        self.overloaded = _make_user(name="Heavy")
        self.light = _make_user(name="Light")
        Task.objects.create(
            project=self.project,
            name="Heavy task",
            assignee=self.overloaded,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("20"),
            due_at=_due_on(self.day),
        )

    def test_wrapper_matches_direct_service_call(self):
        direct = run_workload_sensitivity_analysis(
            target_utilization_pct=90.0,
            start_date=self.day,
            end_date=self.day,
            user_ids=[self.overloaded.id, self.light.id],
        )
        tool = AnalyzeWorkloadSensitivityTool()
        via_tool = tool._run(
            target_utilization_pct=90.0,
            start_date=self.day.isoformat(),
            end_date=self.day.isoformat(),
            user_ids=[self.overloaded.id, self.light.id],
        )
        self.assertEqual(via_tool.get("members_over_target"), direct.get("members_over_target"))
        self.assertEqual(len(via_tool.get("moves", [])), len(direct.get("moves", [])))
        self.assertIn("recommendations", via_tool)
        move_types = {m.get("move_type") for m in via_tool.get("recommendations", [])}
        self.assertTrue(move_types.issubset({"reassign", "reschedule", "split"}))
