"""B18 — WorkflowDraft pm-approve and commit-all."""

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.services import task_planner as planner
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User


class WorkflowDraftB18Tests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="b18_client@wearelfb.com",
            username="b18_client@wearelfb.com",
            password="Password123!",
            name="B18 Client",
            role=UserRoleChoices.CLIENT,
        )
        self.pm = User.objects.create_user(
            email="b18_pm@wearelfb.com",
            username="b18_pm@wearelfb.com",
            password="Password123!",
            name="B18 PM",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        self.owner = User.objects.create_user(
            email="b18_owner@wearelfb.com",
            username="b18_owner@wearelfb.com",
            password="Password123!",
            name="B18 Owner",
            role=UserRoleChoices.OWNER,
        )
        self.assignee = User.objects.create_user(
            email="b18_staff@wearelfb.com",
            username="b18_staff@wearelfb.com",
            password="Password123!",
            name="B18 Staff",
            role=UserRoleChoices.ADMIN,
            weekly_capacity_hours=Decimal("32"),
        )
        self.project = Project.objects.create(
            name="B18 Project", code="B18P", client=self.client_user
        )
        self.session = BusinessSession.objects.create(
            session_id="b18-session",
            user=self.pm,
        )
        init = planner.initialize_draft(session=self.session, project_id=self.project.id)
        self.draft_id = init["draft_id"]
        planner.populate_draft_tasks(
            self.draft_id,
            [
                {
                    "draft_id": "t1",
                    "name": "Plan task A",
                    "estimated_hours": 8,
                    "task_type": TaskTypeChoices.DESIGN,
                    "complexity": TaskComplexityChoices.MEDIUM,
                    "assignee_id": self.assignee.pk,
                    "due_at": "2026-09-25",
                },
                {
                    "draft_id": "t2",
                    "name": "Plan task B",
                    "estimated_hours": 4,
                    "task_type": TaskTypeChoices.DESIGN,
                    "complexity": TaskComplexityChoices.SIMPLE,
                    "assignee_id": self.assignee.pk,
                },
            ],
        )
        self.api = APIClient()

    def test_pm_approve_success(self):
        result = planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        self.assertTrue(result.get("success"))
        draft = WorkflowDraft.objects.get(pk=self.draft_id)
        self.assertEqual(draft.status, WorkflowDraft.Status.PM_APPROVED)
        self.assertEqual(draft.pm_approved_by_id, self.pm.pk)

    def test_pm_approve_blocked_after_hitl_commit(self):
        planner.commit_draft_task(self.draft_id)
        result = planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        self.assertIn("error", result)

    def test_commit_draft_task_blocked_when_pm_approved(self):
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        result = planner.commit_draft_task(self.draft_id)
        self.assertIn("error", result)

    def test_commit_all_creates_tasks_and_owner_committed(self):
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        result = planner.commit_all_draft_tasks(self.draft_id, committed_by=self.owner)
        self.assertTrue(result.get("success"))
        self.assertEqual(result["created_count"], 2)
        draft = WorkflowDraft.objects.get(pk=self.draft_id)
        self.assertEqual(draft.status, WorkflowDraft.Status.OWNER_COMMITTED)
        self.assertEqual(Task.objects.filter(project=self.project).count(), 2)

    def test_pm_approve_api(self):
        url = reverse("ai_agents:workflow-draft-pm-approve", args=[self.draft_id])
        self.api.force_authenticate(user=self.pm)
        resp = self.api.post(url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data.get("success"))

    def test_commit_api_forbidden_for_pm(self):
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        url = reverse("ai_agents:workflow-draft-commit", args=[self.draft_id])
        self.api.force_authenticate(user=self.pm)
        resp = self.api.post(url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_commit_api_owner(self):
        planner.pm_approve_draft(self.draft_id, approved_by=self.pm)
        url = reverse("ai_agents:workflow-draft-commit", args=[self.draft_id])
        self.api.force_authenticate(user=self.owner)
        resp = self.api.post(url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data.get("created_count"), 2)
