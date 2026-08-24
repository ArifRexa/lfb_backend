"""
Regression tests for Bravo staff person → workload resolution.

Covers Andy's reported issue: "What's Ella working on?" must resolve Ella
from name/email without asking for a numeric user ID.

Run:
    python manage.py test ai_agents.tests.test_team_member_lookup --keepdb -v2
"""

import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from langchain_core.messages import ToolMessage

from ai_agents.agents.task_management_agent import TaskManagementAgent
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.tools.dashboard_tools import GetPersonalSummaryTool
from ai_agents.tools.shared_registry import get_shared_tools_for_agent
from ai_agents.tools.task_tools import SearchTasksTool
from ai_agents.tools.team_tools import (
    SearchTeamMembersTool,
    resolve_staff_user,
    search_staff_users,
)
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_staff(name: str, email: str, role=UserRoleChoices.PROJECT_MANAGER):
    uid = _uid()
    return User.objects.create_user(
        email=email,
        username=f"staff_{uid}",
        name=name,
        password="Password123",
        role=role,
        is_active=True,
    )


def _make_client(name: str = "Client"):
    uid = _uid()
    return User.objects.create_user(
        email=f"client_{uid}@example.com",
        username=f"client_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )


class TeamMemberLookupTests(TestCase):
    """Core name/email → user ID resolution."""

    def setUp(self):
        self.pm = _make_staff("PM User", f"pm_{_uid()}@example.com")
        self.ella = _make_staff("Ella Merkel", "ella@wearelfb.com")
        self.other_ella = _make_staff(
            "Ella Smith", f"ella.smith_{_uid()}@example.com"
        )

    def test_search_by_first_name_finds_ella_merkel(self):
        token = set_acting_user(self.pm)
        try:
            result = SearchTeamMembersTool()._run(query="Ella")
        finally:
            reset_acting_user(token)

        self.assertEqual(result["match_status"], "ambiguous")
        self.assertTrue(result["requires_clarification"])
        emails = {m["email"] for m in result["candidates"]}
        self.assertIn(self.ella.email, emails)
        self.assertNotIn("team_members", result)

    def test_search_by_full_name(self):
        token = set_acting_user(self.pm)
        try:
            result = SearchTeamMembersTool()._run(query="Ella Merkel")
        finally:
            reset_acting_user(token)

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["match_status"], "unique")
        self.assertFalse(result["requires_clarification"])
        self.assertEqual(result["team_members"][0]["id"], self.ella.id)
        self.assertEqual(result["resolved_user"]["id"], self.ella.id)
        self.assertEqual(result["team_members"][0]["email"], "ella@wearelfb.com")

    def test_search_by_email(self):
        token = set_acting_user(self.pm)
        try:
            result = SearchTeamMembersTool()._run(query="ella@wearelfb.com")
        finally:
            reset_acting_user(token)

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["match_status"], "unique")
        self.assertEqual(result["team_members"][0]["name"], "Ella Merkel")

    def test_resolve_staff_user_by_name(self):
        user, error, candidates = resolve_staff_user(user_name="Ella Merkel")
        self.assertIsNone(error)
        self.assertIsNone(candidates)
        self.assertEqual(user.id, self.ella.id)

    def test_resolve_staff_user_by_email(self):
        user, error, candidates = resolve_staff_user(email="ella@wearelfb.com")
        self.assertIsNone(error)
        self.assertEqual(user.id, self.ella.id)

    def test_ambiguous_name_returns_candidates(self):
        user, error, candidates = resolve_staff_user(user_name="Ella")
        self.assertIsNone(user)
        self.assertIn("Multiple", error)
        self.assertGreaterEqual(len(candidates), 2)

    def test_unknown_person_not_found(self):
        token = set_acting_user(self.pm)
        try:
            result = SearchTeamMembersTool()._run(query="Nobody McMissing")
        finally:
            reset_acting_user(token)

        self.assertEqual(result["count"], 0)
        self.assertEqual(result["match_status"], "not_found")
        self.assertIsNone(result["resolved_user"])
        self.assertEqual(result["team_members"], [])

    def test_client_users_blocked_from_team_search(self):
        client = _make_client()
        token = set_acting_user(client)
        try:
            result = SearchTeamMembersTool()._run(query="Ella")
        finally:
            reset_acting_user(token)

        self.assertIn("error", result)
        self.assertNotIn("team_members", result)

    def test_staff_search_excludes_client_role(self):
        client = _make_client("Ella Client")
        matches = search_staff_users("Ella Client")
        ids = {u.id for u in matches}
        self.assertNotIn(client.id, ids)

    def test_tool_available_to_dashboard_and_task_management(self):
        dash_names = {t.name for t in get_shared_tools_for_agent("dashboard")}
        task_names = {t.name for t in get_shared_tools_for_agent("task_management")}
        self.assertIn("search_team_members", dash_names)
        self.assertIn("search_team_members", task_names)


class EllaWorkRetrievalTests(TestCase):
    """Work summary and task search after person resolution."""

    def setUp(self):
        self.pm = _make_staff("PM User", f"pm_{_uid()}@example.com")
        self.ella = _make_staff("Ella Merkel", "ella@wearelfb.com")
        self.project = Project.objects.create(
            name="Ella Project",
            code=f"ELA{_uid()}",
            created_by=self.pm,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        self.project.assignees.add(self.ella)

        today = timezone.now()
        self.in_progress_task = Task.objects.create(
            name="Ella in-progress task",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.ella,
            due_at=today + timedelta(days=3),
        )
        self.overdue_task = Task.objects.create(
            name="Ella overdue task",
            project=self.project,
            status=TaskStatusChoices.PENDING,
            assignee=self.ella,
            due_at=today - timedelta(days=2),
        )
        # Noise: PM's own task — must not appear in Ella's results
        self.pm_task = Task.objects.create(
            name="PM only task",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.pm,
        )

    def _acting(self, fn):
        token = set_acting_user(self.pm)
        try:
            return fn()
        finally:
            reset_acting_user(token)

    def test_personal_summary_by_name(self):
        result = self._acting(
            lambda: GetPersonalSummaryTool()._run(user_name="Ella Merkel")
        )
        self.assertNotIn("error", result)
        self.assertEqual(result["user"]["id"], self.ella.id)
        self.assertEqual(result["user"]["name"], "Ella Merkel")

        in_progress_ids = {t["id"] for t in result["in_progress"]}
        self.assertIn(self.in_progress_task.id, in_progress_ids)
        self.assertNotIn(self.pm_task.id, in_progress_ids)

        overdue_ids = {t["id"] for t in result["overdue"]}
        self.assertIn(self.overdue_task.id, overdue_ids)

        project_ids = {p["id"] for p in result["active_projects"]}
        self.assertIn(self.project.id, project_ids)

    def test_personal_summary_by_email(self):
        result = self._acting(
            lambda: GetPersonalSummaryTool()._run(email="ella@wearelfb.com")
        )
        self.assertEqual(result["user"]["id"], self.ella.id)
        self.assertGreater(result["summary"]["in_progress_count"], 0)

    def test_search_tasks_by_assignee_name(self):
        result = self._acting(
            lambda: SearchTasksTool()._run(
                query="", assignee_name="Ella Merkel", limit=50
            )
        )
        self.assertNotIn("error", result)
        ids = {t["id"] for t in result.get("tasks", [])}
        self.assertIn(self.in_progress_task.id, ids)
        self.assertIn(self.overdue_task.id, ids)
        self.assertNotIn(self.pm_task.id, ids)

    def test_search_tasks_assignee_first_name(self):
        result = self._acting(
            lambda: SearchTasksTool()._run(query="", assignee_name="Ella Merkel")
        )
        self.assertNotIn("error", result)
        self.assertTrue(result.get("tasks"))

    def test_personal_summary_still_accepts_user_id(self):
        result = self._acting(
            lambda: GetPersonalSummaryTool()._run(user_id=self.ella.id)
        )
        self.assertEqual(result["user"]["id"], self.ella.id)


class NaturalLanguageScenarioTests(TestCase):
    """
    Behavioral checks mirroring Andy's reported prompts (tool-chain level).
    """

    def setUp(self):
        self.pm = _make_staff("Andy", f"andy_{_uid()}@example.com")
        self.ella = _make_staff("Ella Merkel", "ella@wearelfb.com")
        self.project = Project.objects.create(
            name="Brand Refresh",
            code=f"BRF{_uid()}",
            created_by=self.pm,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        self.project.assignees.add(self.ella)
        self.task = Task.objects.create(
            name="Logo concepts",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.ella,
        )

    def _resolve_and_summarize(self, name_query: str):
        token = set_acting_user(self.pm)
        try:
            lookup = SearchTeamMembersTool()._run(query=name_query)
            self.assertEqual(lookup["match_status"], "unique", lookup)
            member = lookup["resolved_user"]
            summary = GetPersonalSummaryTool()._run(user_id=member["id"])
            return lookup, summary
        finally:
            reset_acting_user(token)

    def test_case_a_what_is_ella_working_on(self):
        lookup, summary = self._resolve_and_summarize("Ella")
        self.assertEqual(lookup["resolved_user"]["name"], "Ella Merkel")
        task_names = {t["name"] for t in summary["in_progress"]}
        self.assertIn("Logo concepts", task_names)

    def test_case_b_what_is_ella_working_on_right_now(self):
        lookup, summary = self._resolve_and_summarize("Ella Merkel")
        self.assertEqual(summary["user"]["email"], "ella@wearelfb.com")
        self.assertGreater(summary["summary"]["active_projects_count"], 0)

    def test_case_c_what_all_is_ella_working_on(self):
        lookup, summary = self._resolve_and_summarize("ella@wearelfb.com")
        self.assertEqual(lookup["resolved_user"]["id"], self.ella.id)
        self.assertIn("Logo concepts", [t["name"] for t in summary["in_progress"]])

    def test_case_d_what_projects_is_ella_on(self):
        token = set_acting_user(self.pm)
        try:
            summary = GetPersonalSummaryTool()._run(user_name="Ella Merkel")
        finally:
            reset_acting_user(token)

        names = {p["name"] for p in summary["active_projects"]}
        self.assertIn("Brand Refresh", names)

    def test_case_e_what_tasks_is_ella_on(self):
        token = set_acting_user(self.pm)
        try:
            result = SearchTasksTool()._run(query="", assignee_name="Ella")
        finally:
            reset_acting_user(token)

        # Single Ella in this fixture — assignee_name resolves cleanly
        self.assertNotIn("error", result)
        self.assertEqual(result["tasks"][0]["name"], "Logo concepts")


class AmbiguousPersonWorkChainTests(TestCase):
    """Regression coverage for the live admin_other user/task-ID collision."""

    def setUp(self):
        self.caller = _make_staff("Manager", f"manager_{_uid()}@example.com")
        self.admin_a = _make_staff(
            "admin_other",
            f"parity_admin_other_{_uid()}@example.com",
            role=UserRoleChoices.ADMIN,
        )
        self.admin_b = _make_staff(
            "admin_other",
            f"parity2_admin_other_{_uid()}@example.com",
            role=UserRoleChoices.ADMIN,
        )
        self.jana = _make_staff("Jana Misener", f"jana_{_uid()}@example.com")
        self.project = Project.objects.create(
            name="Ambiguity Regression",
            code=f"AMB{_uid()}",
            created_by=self.caller,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        self.admin_a_task = Task.objects.create(
            id=self.admin_a.id + 100000,
            name="First admin task",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.admin_a,
        )
        self.admin_b_task = Task.objects.create(
            id=self.admin_b.id + 200000,
            name="Second admin task",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.admin_b,
        )
        # Reproduce production's cross-model ID collision: user admin_a.id
        # equals an unrelated task's ID. This must never make that task appear.
        self.jana_collision_task = Task.objects.create(
            id=self.admin_a.id,
            name="Compile Uniform Options",
            project=self.project,
            status=TaskStatusChoices.COMPLETED,
            assignee=self.jana,
        )

    def _work_chain(self, person_query):
        """Strongest local deterministic lookup → task retrieval chain."""
        token = set_acting_user(self.caller)
        try:
            lookup = SearchTeamMembersTool()._run(query=person_query)
            if lookup["match_status"] != "unique":
                return {"lookup": lookup, "tasks": None}
            tasks = SearchTasksTool()._run(
                query="",
                assignee_id=lookup["resolved_user"]["id"],
                limit=20,
            )
            return {"lookup": lookup, "tasks": tasks}
        finally:
            reset_acting_user(token)

    def test_ambiguous_person_stops_before_task_retrieval(self):
        result = self._work_chain("admin_other")

        self.assertEqual(result["lookup"]["match_status"], "ambiguous")
        self.assertTrue(result["lookup"]["requires_clarification"])
        self.assertEqual(len(result["lookup"]["candidates"]), 2)
        self.assertIsNone(result["lookup"]["resolved_user"])
        self.assertIsNone(result["tasks"])
        self.assertNotIn("id", result["lookup"]["candidates"][0])

    def test_task_agent_deterministically_returns_clarification(self):
        token = set_acting_user(self.caller)
        try:
            lookup = SearchTeamMembersTool()._run(query="admin_other")
            decision = TaskManagementAgent().continue_with_tool_results(
                [
                    ToolMessage(
                        content=json.dumps(lookup),
                        tool_call_id="lookup-admin-other",
                    )
                ],
                {"messages": [], "agent_context": {}},
            )
        finally:
            reset_acting_user(token)

        self.assertEqual(decision["response_type"], "text")
        self.assertEqual(decision.get("tool_calls"), [])
        response = decision["ai_message"].content
        self.assertIn(self.admin_a.email, response)
        self.assertIn(self.admin_b.email, response)

    def test_exact_unique_email_returns_only_that_users_tasks(self):
        result = self._work_chain(self.admin_a.email)

        self.assertEqual(result["lookup"]["match_status"], "unique")
        self.assertEqual(
            result["lookup"]["resolved_user"]["id"], self.admin_a.id
        )
        task_ids = {task["id"] for task in result["tasks"]["tasks"]}
        self.assertEqual(task_ids, {self.admin_a_task.id})
        self.assertNotIn(self.jana_collision_task.id, task_ids)

    def test_every_returned_task_matches_resolved_assignee(self):
        result = self._work_chain(self.admin_b.email)
        resolved_id = result["lookup"]["resolved_user"]["id"]

        self.assertTrue(result["tasks"]["tasks"])
        self.assertEqual(result["tasks"]["resolved_assignee"]["id"], resolved_id)
        self.assertTrue(
            all(
                task["assignee_id"] == resolved_id
                for task in result["tasks"]["tasks"]
            )
        )

    def test_unknown_person_returns_no_tasks_without_fallback(self):
        result = self._work_chain("not_a_real_staff_member")

        self.assertEqual(result["lookup"]["match_status"], "not_found")
        self.assertEqual(result["lookup"]["count"], 0)
        self.assertIsNone(result["lookup"]["resolved_user"])
        self.assertIsNone(result["tasks"])

    def test_ambiguous_assignee_name_is_rejected_by_task_search(self):
        token = set_acting_user(self.caller)
        try:
            result = SearchTasksTool()._run(
                query="", assignee_name="admin_other", limit=20
            )
        finally:
            reset_acting_user(token)

        self.assertIn("Multiple staff users", result["error"])
        self.assertIn("candidates", result)
        self.assertNotIn("tasks", result)
