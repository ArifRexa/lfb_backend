"""B18 swimlane — tentative bars and utilization."""

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from rest_framework import status
from rest_framework.test import APIClient

from ai_agents.models import BusinessSession
from ai_agents.services import task_planner as planner
from project.constants import TaskComplexityChoices, TaskTypeChoices
from project.services.workload import build_team_swimlane
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User


class SwimlaneTentativeTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="sw_client@wearelfb.com",
            username="sw_client@wearelfb.com",
            password="Password123!",
            name="Sw Client",
            role=UserRoleChoices.CLIENT,
        )
        self.pm = User.objects.create_user(
            email="sw_pm@wearelfb.com",
            username="sw_pm@wearelfb.com",
            password="Password123!",
            name="Sw PM",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        self.assignee = User.objects.create_user(
            email="sw_staff@wearelfb.com",
            username="sw_staff@wearelfb.com",
            password="Password123!",
            name="Sw Staff",
            role=UserRoleChoices.ADMIN,
            weekly_capacity_hours=Decimal("32"),
        )
        self.project = Project.objects.create(
            name="Swimlane Project", code="SWIM", client=self.client_user
        )
        self.session = BusinessSession.objects.create(
            session_id="sw-session",
            user=self.pm,
        )
        init = planner.initialize_draft(session=self.session, project_id=self.project.id)
        self.draft_id = init["draft_id"]
        due = (timezone.localdate() + timedelta(days=3)).isoformat()
        planner.populate_draft_tasks(
            self.draft_id,
            [
                {
                    "draft_id": "t1",
                    "name": "Tentative bar",
                    "estimated_hours": 16,
                    "task_type": TaskTypeChoices.DESIGN,
                    "complexity": TaskComplexityChoices.MEDIUM,
                    "assignee_id": self.assignee.pk,
                    "due_at": due,
                },
            ],
        )
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)

    def test_tentative_in_swimlane_payload(self):
        today = timezone.localdate()
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
        payload = build_team_swimlane(
            users=[self.assignee],
            period_start=start,
            period_end=end,
            include_tentative=True,
        )
        member = payload["members"][0]
        tentative = [t for t in member["tasks"] if t.get("is_tentative")]
        self.assertEqual(len(tentative), 1)
        self.assertEqual(tentative[0]["draft_id"], self.draft_id)
        self.assertEqual(tentative[0]["draft_task_id"], "t1")
        self.assertGreater(member["capacity"]["estimated_assigned_hours"], 0)
        self.assertIn("pending_commitments", payload)
        self.assertEqual(len(payload["pending_commitments"]), 1)

    def test_include_tentative_false_excludes_bars(self):
        today = timezone.localdate()
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
        payload = build_team_swimlane(
            users=[self.assignee],
            period_start=start,
            period_end=end,
            include_tentative=False,
        )
        member = payload["members"][0]
        self.assertFalse(any(t.get("is_tentative") for t in member["tasks"]))
        self.assertNotIn("pending_commitments", payload)

    def test_team_swimlane_api_include_tentative(self):
        api = APIClient()
        api.force_authenticate(user=self.pm)
        url = reverse("project:workload-team-swimlane")
        resp = api.get(url, {"include_tentative": "true"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data.get("include_tentative"))
        member = next(
            m for m in resp.data["members"] if m["user"]["id"] == self.assignee.pk
        )
        self.assertTrue(any(t.get("is_tentative") for t in member["tasks"]))
