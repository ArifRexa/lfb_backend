"""B20 — POST /api/v1/project/workload/analyze/"""

from datetime import datetime, timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from project.constants import TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"wa_{_counter}@example.com",
        "username": f"wa_{_counter}",
        "name": f"WA User {_counter}",
        "password": "Password123!",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
        "weekly_capacity_hours": Decimal("32"),
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def _weekday():
    d = timezone.localdate()
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


class WorkloadAnalyzeAPITests(APITestCase):
    def setUp(self):
        self.url = "/api/v1/project/workload/analyze/"
        self.owner = _make_user(role=UserRoleChoices.OWNER)
        self.worker = _make_user()
        self.project = Project.objects.create(name="Analyze P", code="AN-1")
        self.day = _weekday()
        due = timezone.make_aware(
            datetime.combine(self.day, datetime.min.time())
        )
        Task.objects.create(
            project=self.project,
            name="Overload",
            assignee=self.worker,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("6"),
            due_at=due,
        )

    def test_analyze_returns_contract_keys(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.url,
            {
                "target_utilization_pct": 90,
                "include_pipeline": False,
                "start_date": str(self.day),
                "end_date": str(self.day),
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        for key in (
            "period",
            "target_utilization_pct",
            "members_over_target",
            "moveable_tasks",
            "moves",
            "summary",
            "limitations",
        ):
            self.assertIn(key, response.data)
        if response.data["summary"]["over_target_count"] > 0:
            self.assertGreater(response.data["summary"]["recommendation_count"], 0)
            self.assertTrue(
                any(
                    m["move_type"] in ("reassign", "reschedule", "split")
                    for m in response.data["moves"]
                )
            )

    def test_client_forbidden(self):
        client_user = _make_user(role=UserRoleChoices.CLIENT)
        self.client.force_authenticate(user=client_user)
        response = self.client.post(
            self.url,
            {"target_utilization_pct": 90},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_unauthenticated(self):
        response = self.client.post(
            self.url,
            {"target_utilization_pct": 90},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_analyze_does_not_mutate_tasks(self):
        self.client.force_authenticate(user=self.owner)
        before = list(
            Task.objects.filter(project=self.project).values(
                "id", "assignee_id", "estimated_hours"
            )
        )
        self.client.post(
            self.url,
            {
                "target_utilization_pct": 90,
                "start_date": str(self.day),
                "end_date": str(self.day),
            },
            format="json",
        )
        after = list(
            Task.objects.filter(project=self.project).values(
                "id", "assignee_id", "estimated_hours"
            )
        )
        self.assertEqual(before, after)
