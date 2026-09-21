"""B19 — workload reassign API."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.services import task_planner as planner
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User


class WorkloadReassignB19Tests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="b19_client@wearelfb.com",
            username="b19_client@wearelfb.com",
            password="Password123!",
            name="B19 Client",
            role=UserRoleChoices.CLIENT,
        )
        self.pm = User.objects.create_user(
            email="b19_pm@wearelfb.com",
            username="b19_pm@wearelfb.com",
            password="Password123!",
            name="B19 PM",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        self.user_a = User.objects.create_user(
            email="b19_a@wearelfb.com",
            username="b19_a@wearelfb.com",
            password="Password123!",
            name="User A",
            role=UserRoleChoices.ADMIN,
            weekly_capacity_hours=Decimal("32"),
        )
        self.user_b = User.objects.create_user(
            email="b19_b@wearelfb.com",
            username="b19_b@wearelfb.com",
            password="Password123!",
            name="User B",
            role=UserRoleChoices.ADMIN,
            weekly_capacity_hours=Decimal("32"),
        )
        self.project = Project.objects.create(
            name="B19 Project", code="B19P", client=self.client_user
        )
        self.session = BusinessSession.objects.create(
            session_id="b19-session",
            user=self.pm,
        )
        init = planner.initialize_draft(session=self.session, project_id=self.project.id)
        self.draft_id = init["draft_id"]
        planner.populate_draft_tasks(
            self.draft_id,
            [
                {
                    "draft_id": "t1",
                    "name": "Tentative move",
                    "estimated_hours": 6,
                    "task_type": TaskTypeChoices.DESIGN,
                    "complexity": TaskComplexityChoices.MEDIUM,
                    "assignee_id": self.user_a.pk,
                },
            ],
        )
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        self.api = APIClient()
        self.api.force_authenticate(user=self.pm)
        self.reassign_url = reverse("project:workload-reassign")

    def test_tentative_reassign_updates_payload(self):
        resp = self.api.post(
            self.reassign_url,
            {
                "draft_id": self.draft_id,
                "draft_task_id": "t1",
                "new_assignee_id": self.user_b.pk,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        draft = WorkflowDraft.objects.get(pk=self.draft_id)
        task_entry = draft.draft_payload["tasks"][0]
        self.assertEqual(task_entry["assignee_id"], self.user_b.pk)

    def test_active_task_reassign(self):
        due = timezone.now() + timedelta(days=2)
        task = Task.objects.create(
            project=self.project,
            name="Active task",
            assignee=self.user_a,
            estimated_hours=Decimal("10"),
            status=TaskStatusChoices.IN_PROGRESS,
            due_at=due,
        )
        resp = self.api.post(
            self.reassign_url,
            {"task_id": task.pk, "new_assignee_id": self.user_b.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        task.refresh_from_db()
        self.assertEqual(task.assignee_id, self.user_b.pk)

    def test_batch_reassign(self):
        resp = self.api.post(
            self.reassign_url,
            {
                "reassignments": [
                    {
                        "draft_id": self.draft_id,
                        "draft_task_id": "t1",
                        "new_assignee_id": self.user_b.pk,
                    },
                ]
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data["applied"]), 1)

    def test_soft_block_warning_when_overloaded(self):
        due = timezone.now() + timedelta(days=1)
        Task.objects.create(
            project=self.project,
            name="Heavy load",
            assignee=self.user_b,
            estimated_hours=Decimal("40"),
            status=TaskStatusChoices.IN_PROGRESS,
            due_at=due,
        )
        resp = self.api.post(
            self.reassign_url,
            {
                "draft_id": self.draft_id,
                "draft_task_id": "t1",
                "new_assignee_id": self.user_b.pk,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data.get("success"))
        self.assertTrue(
            any(w.get("user_id") == self.user_b.pk for w in resp.data.get("warnings", []))
        )
