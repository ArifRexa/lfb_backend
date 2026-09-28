"""
Dashboard tools — awaiting approval projects parity with CEO widget API.

Run:
    python manage.py test ai_agents.tests.test_dashboard_tools -v2
"""

from django.test import TestCase
from rest_framework.test import APIClient

from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.tools.dashboard_tools import GetAttentionItemsTool
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task
from project.services.dashboard_pending_projects import (
    pending_projects_for_dashboard,
    pending_projects_queryset_for_user,
)
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid() -> int:
    global _counter
    _counter += 1
    return _counter


def _make_owner(name: str = "Owner") -> User:
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}_{uid}@example.com",
        username=f"owner_{uid}",
        name=name,
        password="Password123!",
        role=UserRoleChoices.OWNER,
        is_active=True,
    )


def _make_client_user(name: str = "Acme Client") -> User:
    uid = _uid()
    return User.objects.create_user(
        email=f"client_{uid}@example.com",
        username=f"client_{uid}",
        name=name,
        password="Password123!",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )


class GetAttentionItemsAwaitingProjectsTests(TestCase):
    def setUp(self):
        self.owner = _make_owner()
        self.client_user = _make_client_user()
        self.baseline_pending_count = pending_projects_queryset_for_user(
            self.owner
        ).count()
        self.baseline_task_approval_count = Task.objects.filter(
            status=TaskStatusChoices.AWAITING_APPROVAL
        ).count()
        self.approved_project = Project.objects.create(
            name="In progress",
            code="IP-1",
            client=self.client_user,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        self.pending_a = Project.objects.create(
            name="Pending Alpha",
            code="PA-1",
            client=self.client_user,
            status=ProjectStatusChoices.PENDING,
        )
        self.pending_b = Project.objects.create(
            name="Pending Beta",
            code="PB-1",
            client=self.client_user,
            status=ProjectStatusChoices.PENDING,
        )
        self.expected_pending_count = self.baseline_pending_count + 2
        for _ in range(3):
            Task.objects.create(
                project=self.approved_project,
                name="Awaiting PM sign-off",
                status=TaskStatusChoices.AWAITING_APPROVAL,
            )
        self.expected_task_approval_count = self.baseline_task_approval_count + 3

    def _run_tool(self):
        token = set_acting_user(self.owner)
        try:
            return GetAttentionItemsTool()._run()
        finally:
            reset_acting_user(token)

    def test_service_count_matches_pending_projects_for_owner(self):
        expected = pending_projects_queryset_for_user(self.owner).count()
        payload = pending_projects_for_dashboard(self.owner)
        self.assertEqual(payload["count"], expected)
        self.assertEqual(payload["count"], self.expected_pending_count)

    def test_tool_awaiting_approval_projects_count_and_shape(self):
        result = self._run_tool()
        projects = result["awaiting_approval_projects"]
        self.assertEqual(projects["count"], self.expected_pending_count)
        for item in projects["items"]:
            self.assertEqual(
                set(item.keys()),
                {"id", "code", "name", "client_name", "updated_at"},
            )
        by_id = {item["id"]: item for item in projects["items"]}
        self.assertIn(self.pending_a.id, by_id)
        self.assertIn(self.pending_b.id, by_id)
        self.assertEqual(by_id[self.pending_a.id]["client_name"], self.client_user.name)

    def test_tasks_awaiting_pm_approval_independent_of_project_widget(self):
        result = self._run_tool()
        self.assertEqual(
            result["tasks_awaiting_pm_approval"]["count"],
            self.expected_task_approval_count,
        )
        self.assertEqual(
            result["awaiting_approval_projects"]["count"],
            self.expected_pending_count,
        )
        self.assertEqual(
            result["tasks_awaiting_pm_approval"]["count"],
            self.baseline_task_approval_count + 3,
        )
        self.assertNotIn("pending_approvals", result)

    def test_api_list_count_matches_tool_for_same_user(self):
        api = APIClient()
        api.force_authenticate(user=self.owner)
        response = api.get(
            "/api/v1/project/projects/",
            {
                "page": 1,
                "page_size": 20,
                "ordering": "-updated_at",
                "status": "pending",
            },
        )
        self.assertEqual(response.status_code, 200)
        api_count = response.data["count"]
        tool_count = self._run_tool()["awaiting_approval_projects"]["count"]
        self.assertEqual(tool_count, api_count)
