"""A14 — reschedule and split recommendation types."""

from datetime import datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.services.workload_reschedule import apply_task_reschedule
from project.services.workload_sensitivity import analyze_workload_sensitivity
from project.services.workload_split import apply_task_split
from user.constants import UserRoleChoices
from user.models import User


class WorkloadSensitivityMoveTypeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="mv@wearelfb.com",
            username="mv@wearelfb.com",
            password="Password123!",
            name="Heavy",
            role=UserRoleChoices.ADMIN,
            weekly_capacity_hours=Decimal("32"),
        )
        self.project = Project.objects.create(name="MV", code="MV1")
        self.mon = timezone.localdate()
        while self.mon.weekday() >= 5:
            self.mon += timedelta(days=1)
        self.fri = self.mon + timedelta(days=4)
        due = timezone.make_aware(datetime.combine(self.fri, datetime.min.time()))
        Task.objects.create(
            project=self.project,
            name="Big social package",
            assignee=self.user,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("30"),
            due_at=due,
        )

    def test_analyze_includes_reschedule_and_split_types(self):
        out = analyze_workload_sensitivity(
            users=[self.user],
            period_start=self.mon,
            period_end=self.fri,
            target_utilization_pct=90,
        )
        types = {m["move_type"] for m in out["recommendations"]}
        self.assertIn("reschedule", types)
        self.assertIn("split", types)

    def test_apply_reschedule_and_split(self):
        task = Task.objects.get(name="Big social package")
        before_due = task.due_at
        r = apply_task_reschedule(task.pk, shift_days=7)
        self.assertTrue(r["success"])
        task.refresh_from_db()
        self.assertGreater(task.due_at, before_due)

        s = apply_task_split(task.pk)
        self.assertTrue(s["success"])
        self.assertEqual(Task.objects.filter(parent_id=task.pk).count(), 1)
