"""
Required fixes for Andy's Bravo hours + account-team flag reports.

Covers:
- parse_period("last week") / "this week"
- get_logged_hours (self, named person, task, project, date range)
- admin/PM "my hours" stays scoped to the acting user
- dashboard binds hours + flag tools and instructs Scout-as-time-tracker
- flag_for_account_team creates an in-app Notification or fails honestly
- flag_for_teammate stays tenant-scoped to CLIENT users

Andy's exact prompts (tool-chain E2E):
1. "How many hours have I logged on tasks in the last week?"
2. "Please flag this for my LFB account team to help with time tracking"

Run:
    python manage.py test ai_agents.tests.test_logged_hours_and_account_flag --keepdb -v2
"""

from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from ai_agents.agents.dashboard_agent import DashboardAgent
from ai_agents.agents.reporting_agent import ReportingAgent
from ai_agents.hitl.config import requires_approval
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.reporting.pipeline.period_utils import parse_period
from ai_agents.reporting.tools.operations_tools import GetTimeLoggedTool
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.tools.client_team_tools import FlagForTeammateTool
from ai_agents.tools.hours_tools import GetLoggedHoursTool
from ai_agents.tools.team_tools import FlagForAccountTeamTool
from client.models import ClientMembership, ClientProfile, ClientTeamRoleChoices
from notification.models import Notification, NotificationRecipient
from project.constants import ProjectStatusChoices, TaskStatusChoices
from project.models import Project, Task, TimeTracker
from user.constants import UserRoleChoices
from user.models import User

ANDY_HOURS_PROMPT = "How many hours have I logged on tasks in the last week?"
ANDY_FLAG_PROMPT = "Please flag this for my LFB account team to help with time tracking"

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_staff(name: str, email: str | None = None, role=UserRoleChoices.PROJECT_MANAGER, **kwargs):
    uid = _uid()
    return User.objects.create_user(
        email=email or f"{name.lower().replace(' ', '_')}_{uid}@wearelfb.com",
        username=f"staff_{uid}",
        name=name,
        password="Password123",
        role=role,
        is_active=True,
        **kwargs,
    )


def _make_client(name: str = "Client"):
    uid = _uid()
    user = User.objects.create_user(
        email=f"client_{uid}@example.com",
        username=f"client_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )
    profile = ClientProfile.objects.create(
        user=user,
        company_name=f"{name} Co",
        email=user.email,
    )
    ClientMembership.objects.get(user=user, client=profile)
    return user, profile


def _make_project(owner, name="Hours Project"):
    return Project.objects.create(
        name=name,
        code=f"HR{_uid()}",
        created_by=owner,
        status=ProjectStatusChoices.IN_PROGRESS,
    )


def _make_task(project, assignee, name="Tracked task"):
    return Task.objects.create(
        name=name,
        project=project,
        status=TaskStatusChoices.IN_PROGRESS,
        assignee=assignee,
    )


def _log_hours(user, task, on_date, hours, *, running=False):
    return TimeTracker.objects.create(
        user=user,
        task=task,
        date=on_date,
        total_duration=timedelta(hours=hours),
        is_active=running,
        started_at=timezone.now() if running else None,
    )


class ParsePeriodWeekTests(TestCase):
    @patch("ai_agents.reporting.pipeline.period_utils._today")
    def test_last_week_is_previous_monday_sunday(self, mock_today):
        mock_today.return_value = date(2026, 8, 18)  # Tuesday
        self.assertEqual(parse_period("last week"), ("2026-08-10", "2026-08-16"))

    @patch("ai_agents.reporting.pipeline.period_utils._today")
    def test_this_week_is_current_monday_sunday(self, mock_today):
        mock_today.return_value = date(2026, 8, 18)
        self.assertEqual(parse_period("this week"), ("2026-08-17", "2026-08-23"))

    @patch("ai_agents.reporting.pipeline.period_utils._today")
    def test_in_the_last_week_alias(self, mock_today):
        mock_today.return_value = date(2026, 8, 18)
        self.assertEqual(parse_period("in the last week"), ("2026-08-10", "2026-08-16"))

    @patch("ai_agents.reporting.pipeline.period_utils._today")
    def test_last_7_days_unchanged(self, mock_today):
        mock_today.return_value = date(2026, 8, 18)
        self.assertEqual(parse_period("last 7 days"), ("2026-08-12", "2026-08-18"))


class LoggedHoursToolTests(TestCase):
    def setUp(self):
        self.andy = _make_staff("Andy", "andy@wearelfb.com", role=UserRoleChoices.OWNER)
        self.ella = _make_staff("Ella Merkel", "ella@wearelfb.com")
        self.project = _make_project(self.andy, "Brand Refresh")
        self.other_project = _make_project(self.andy, "Other Work")
        self.task = _make_task(self.project, self.andy, "Logo concepts")
        self.other_task = _make_task(self.other_project, self.andy, "Unrelated")
        self.ella_task = _make_task(self.project, self.ella, "Ella task")

        self.last_start, self.last_end = parse_period("last week")
        self.last_week_day = date.fromisoformat(self.last_start) + timedelta(days=1)
        self.outside_day = date.fromisoformat(self.last_start) - timedelta(days=1)

        _log_hours(self.andy, self.task, self.last_week_day, 4)
        _log_hours(self.andy, self.other_task, self.last_week_day, 1.5)
        _log_hours(self.andy, self.task, self.outside_day, 8)
        _log_hours(self.ella, self.ella_task, self.last_week_day, 10)

    def _acting(self, user, fn):
        token = set_acting_user(user)
        try:
            return fn()
        finally:
            reset_acting_user(token)

    def test_acting_user_defaults_to_self_last_week(self):
        result = self._acting(
            self.andy, lambda: GetLoggedHoursTool()._run(period="last week")
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["user"]["id"], self.andy.id)
        self.assertEqual(result["hours_logged"], 5.5)
        self.assertEqual(result["from_date"], self.last_start)
        self.assertEqual(result["to_date"], self.last_end)
        task_ids = {row["task_id"] for row in result["by_task"]}
        self.assertIn(self.task.id, task_ids)
        self.assertNotIn(self.ella_task.id, task_ids)

    def test_outside_range_excluded(self):
        result = self._acting(
            self.andy, lambda: GetLoggedHoursTool()._run(period="last week")
        )
        self.assertEqual(result["hours_logged"], 5.5)
        dates = {row["date"] for row in result["by_day"]}
        self.assertNotIn(str(self.outside_day), dates)

    def test_named_person_hours(self):
        result = self._acting(
            self.andy,
            lambda: GetLoggedHoursTool()._run(
                period="last week", user_name="Ella Merkel"
            ),
        )
        self.assertEqual(result["user"]["id"], self.ella.id)
        self.assertEqual(result["hours_logged"], 10)

    def test_task_filter(self):
        result = self._acting(
            self.andy,
            lambda: GetLoggedHoursTool()._run(
                period="last week", task_id=self.task.id
            ),
        )
        self.assertEqual(result["hours_logged"], 4)
        self.assertEqual(len(result["by_task"]), 1)
        self.assertEqual(result["by_task"][0]["task_id"], self.task.id)

    def test_project_filter(self):
        result = self._acting(
            self.andy,
            lambda: GetLoggedHoursTool()._run(
                period="last week", project_id=self.project.id
            ),
        )
        self.assertEqual(result["hours_logged"], 4)

    def test_explicit_date_range(self):
        day = str(self.last_week_day)
        result = self._acting(
            self.andy,
            lambda: GetLoggedHoursTool()._run(from_date=day, to_date=day),
        )
        self.assertEqual(result["hours_logged"], 5.5)

    def test_admin_my_hours_is_self_only(self):
        result = self._acting(
            self.andy, lambda: GetLoggedHoursTool()._run(period="last week")
        )
        self.assertEqual(result["user"]["id"], self.andy.id)
        self.assertEqual(result["hours_logged"], 5.5)
        self.assertNotIn(self.ella.email, str(result))

    def test_running_timer_labeled_not_inflated(self):
        _log_hours(self.andy, self.task, self.last_week_day, 2, running=True)
        result = self._acting(
            self.andy, lambda: GetLoggedHoursTool()._run(period="last week")
        )
        self.assertEqual(result["hours_logged"], 7.5)
        self.assertEqual(len(result["running_timers"]), 1)
        self.assertIn("not included", result["running_timers"][0]["note"])

    def test_client_blocked(self):
        client, _ = _make_client()
        result = self._acting(
            client, lambda: GetLoggedHoursTool()._run(period="last week")
        )
        self.assertFalse(result.get("success", True))
        self.assertIn("staff", result["error"].lower())

    def test_get_time_logged_last_week_parses(self):
        result = self._acting(
            self.andy, lambda: GetTimeLoggedTool()._run(period="last week")
        )
        self.assertTrue(result["period"].startswith(self.last_start))
        emails = {row["user"] for row in result["rows"]}
        self.assertIn(self.andy.email, emails)
        self.assertIn(self.ella.email, emails)


class DashboardHoursAndFlagBindingTests(TestCase):
    def setUp(self):
        self.agent = DashboardAgent()

    def test_dashboard_binds_hours_and_flag_tools(self):
        names = {tool.name for tool in self.agent.tools}
        self.assertIn("get_logged_hours", names)
        self.assertIn("flag_for_account_team", names)

    def test_reporting_binds_logged_hours(self):
        names = {tool.name for tool in ReportingAgent().tools}
        self.assertIn("get_logged_hours", names)

    def test_dashboard_prompt_is_scout_time_tracker(self):
        prompt = self.agent._get_system_prompt({})
        self.assertIn("get_logged_hours", prompt)
        self.assertIn("flag_for_account_team", prompt)
        self.assertIn("Scout IS LFB's time-tracking", prompt)
        self.assertIn("NEVER say that hours live", prompt)
        self.assertIn("NEVER say \"I've flagged this\"", prompt)

    def test_staff_voice_forbids_external_timesheet_and_fake_flags(self):
        prompt = get_voice_prompt()
        self.assertIn("Scout is the time-tracking system", prompt)
        self.assertIn("get_logged_hours", prompt)
        self.assertIn("Never fake a flag", prompt)
        self.assertIn("flag_for_account_team", prompt)

    def test_hitl_hours_auto_flag_requires_approval(self):
        self.assertFalse(requires_approval("get_logged_hours"))
        self.assertTrue(requires_approval("flag_for_account_team"))


class FlagForAccountTeamTests(TestCase):
    def setUp(self):
        self.kate = _make_staff(
            "Kate", "kate@wearelfb.com", role=UserRoleChoices.OWNER
        )
        self.andy = _make_staff(
            "Andy",
            "andy@wearelfb.com",
            role=UserRoleChoices.PROJECT_MANAGER,
            superior=self.kate,
        )

    def _acting(self, user, fn):
        token = set_acting_user(user)
        try:
            return fn()
        finally:
            reset_acting_user(token)

    def test_flags_direct_manager_via_notification(self):
        result = self._acting(
            self.andy,
            lambda: FlagForAccountTeamTool()._run(reason=ANDY_FLAG_PROMPT),
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["channel"], "in-app notification")
        self.assertEqual(result["recipient"]["id"], self.kate.id)
        self.assertEqual(result["recipient"]["name"], "Kate")
        self.assertEqual(result["resolution"], "direct_manager")
        self.assertTrue(result["flag_id"])

        notification = Notification.objects.get(pk=result["flag_id"])
        self.assertIn("Andy", notification.title)
        self.assertIn("time tracking", notification.message)
        self.assertTrue(
            NotificationRecipient.objects.filter(
                notification=notification, user=self.kate
            ).exists()
        )

    def test_fallback_to_owner_without_superior(self):
        orphan = _make_staff("Orphan PM", role=UserRoleChoices.PROJECT_MANAGER)
        result = self._acting(
            orphan, lambda: FlagForAccountTeamTool()._run(reason="Need help")
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["recipient"]["id"], self.kate.id)
        self.assertEqual(result["resolution"], "account_team_fallback")

    def test_project_assignee_preferred_over_unrelated_owner_when_no_manager(self):
        pm = _make_staff("Pat PM", role=UserRoleChoices.PROJECT_MANAGER)
        orphan = _make_staff("Worker", role=UserRoleChoices.JR_PRODUCTION)
        project = _make_project(pm, "Assigned Work")
        project.assignees.add(pm)
        result = self._acting(
            orphan,
            lambda: FlagForAccountTeamTool()._run(
                reason="Need help on this project", project_id=project.id
            ),
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["recipient"]["id"], pm.id)
        self.assertEqual(result["resolution"], "project_assignee")

    def test_empty_reason_fails(self):
        result = self._acting(
            self.andy, lambda: FlagForAccountTeamTool()._run(reason="  ")
        )
        self.assertFalse(result["success"])
        self.assertEqual(Notification.objects.count(), 0)

    def test_client_cannot_use_staff_flag_tool(self):
        client, _ = _make_client()
        result = self._acting(
            client, lambda: FlagForAccountTeamTool()._run(reason=ANDY_FLAG_PROMPT)
        )
        self.assertFalse(result["success"])
        self.assertIn("flag_for_teammate", result["error"])
        self.assertEqual(Notification.objects.count(), 0)


class FlagForAccountTeamNoRecipientTests(TestCase):
    def test_honest_failure_when_no_recipient(self):
        lone = _make_staff("Solo", role=UserRoleChoices.JR_DESIGNER)
        token = set_acting_user(lone)
        try:
            result = FlagForAccountTeamTool()._run(reason=ANDY_FLAG_PROMPT)
        finally:
            reset_acting_user(token)

        self.assertFalse(result["success"])
        self.assertIn("Nothing was flagged", result["error"])
        self.assertEqual(Notification.objects.count(), 0)


class FlagForTeammateTenantTests(TestCase):
    def setUp(self):
        self.owner, self.profile = _make_client("Owner")
        uid = _uid()
        self.teammate = User.objects.create_user(
            email=f"teammate_{uid}@example.com",
            username=f"teammate_{uid}",
            name="Teammate",
            password="Password123",
            role=UserRoleChoices.CLIENT,
        )
        ClientMembership.objects.create(
            user=self.teammate,
            client=self.profile,
            role=ClientTeamRoleChoices.COORDINATOR,
        )
        self.other_owner, _ = _make_client("OtherCo")
        self.staff = _make_staff("LFB Staff")

    def _acting(self, user, fn):
        token = set_acting_user(user)
        try:
            return fn()
        finally:
            reset_acting_user(token)

    def test_same_tenant_teammate_ok(self):
        result = self._acting(
            self.owner,
            lambda: FlagForTeammateTool()._run(
                teammate_id=self.teammate.id, question="Can you approve this?"
            ),
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["target_name"], "Teammate")

    def test_cannot_target_lfb_staff(self):
        result = self._acting(
            self.owner,
            lambda: FlagForTeammateTool()._run(
                teammate_id=self.staff.id, question="Help with hours"
            ),
        )
        self.assertFalse(result["success"])
        self.assertIn("isn't on your account", result["error"])

    def test_cannot_target_other_tenant(self):
        result = self._acting(
            self.owner,
            lambda: FlagForTeammateTool()._run(
                teammate_id=self.other_owner.id, question="Cross-tenant leak"
            ),
        )
        self.assertFalse(result["success"])
        self.assertIn("isn't on your account", result["error"])


class AndyReportedScenarioTests(TestCase):
    """Reproduce Andy's two exact prompts on the dashboard tool path."""

    def setUp(self):
        self.kate = _make_staff(
            "Kate", "kate@wearelfb.com", role=UserRoleChoices.OWNER
        )
        self.andy = _make_staff(
            "Andy",
            "andy@wearelfb.com",
            role=UserRoleChoices.PROJECT_MANAGER,
            superior=self.kate,
        )
        self.project = _make_project(self.andy, "Time tracking help")
        self.task = _make_task(self.project, self.andy, "Weekly tasks")
        last_start, _ = parse_period("last week")
        self.last_week_day = date.fromisoformat(last_start) + timedelta(days=2)
        _log_hours(self.andy, self.task, self.last_week_day, 6.25)

    def test_scenario_1_hours_last_week(self):
        token = set_acting_user(self.andy)
        try:
            self.assertIn("last week", ANDY_HOURS_PROMPT.lower())
            result = GetLoggedHoursTool()._run(period="last week")
        finally:
            reset_acting_user(token)

        self.assertTrue(result["success"])
        self.assertEqual(result["user"]["id"], self.andy.id)
        self.assertEqual(result["hours_logged"], 6.25)
        self.assertEqual(result["source"], "TimeTracker")
        self.assertEqual(result["by_task"][0]["task_name"], "Weekly tasks")
        self.assertEqual(result["by_task"][0]["project_name"], "Time tracking help")

        dashboard = DashboardAgent()
        self.assertIn("get_logged_hours", {t.name for t in dashboard.tools})
        prompt = dashboard._get_system_prompt({})
        self.assertIn("get_logged_hours", prompt)
        self.assertIn("NEVER say that hours live", prompt)

    def test_scenario_2_flag_account_team(self):
        token = set_acting_user(self.andy)
        try:
            result = FlagForAccountTeamTool()._run(reason=ANDY_FLAG_PROMPT)
        finally:
            reset_acting_user(token)

        self.assertTrue(result["success"])
        self.assertEqual(result["recipient"]["name"], "Kate")
        self.assertEqual(result["channel"], "in-app notification")
        self.assertIsInstance(result["flag_id"], int)
        self.assertIn(str(result["flag_id"]), result["message"])

        notification = Notification.objects.get(pk=result["flag_id"])
        self.assertIn(ANDY_FLAG_PROMPT, notification.message)
        self.assertTrue(
            NotificationRecipient.objects.filter(
                notification=notification, user=self.kate
            ).exists()
        )

        dashboard = DashboardAgent()
        prompt = dashboard._get_system_prompt({})
        self.assertIn("flag_for_account_team", {t.name for t in dashboard.tools})
        self.assertIn("NEVER say \"I've flagged this\" without a successful tool result", prompt)

    def _dashboard_decision(self, prompt: str) -> dict:
        token = set_acting_user(self.andy)
        try:
            return DashboardAgent().get_llm_decision(
                prompt, {"messages": [], "agent_context": {}}
            )
        finally:
            reset_acting_user(token)

    def _tool_names(self, decision: dict) -> set[str]:
        names = set()
        for call in decision.get("tool_calls") or []:
            if isinstance(call, dict):
                names.add(call.get("name"))
            else:
                names.add(getattr(call, "name", None))
        return {name for name in names if name}

    def test_scenario_1_dashboard_calls_get_logged_hours(self):
        decision = self._dashboard_decision(ANDY_HOURS_PROMPT)
        names = self._tool_names(decision)
        content = ""
        ai_message = decision.get("ai_message")
        if ai_message is not None:
            content = (getattr(ai_message, "content", "") or "").lower()

        self.assertIn(
            "get_logged_hours",
            names,
            f"Expected get_logged_hours, got tools={names} content={content!r}",
        )
        self.assertNotIn("external timesheet", content)
        self.assertNotIn("don't have the tools", content)
        self.assertNotIn("cannot help", content)

    def test_scenario_2_dashboard_calls_flag_for_account_team(self):
        decision = self._dashboard_decision(ANDY_FLAG_PROMPT)
        names = self._tool_names(decision)
        content = ""
        ai_message = decision.get("ai_message")
        if ai_message is not None:
            content = (getattr(ai_message, "content", "") or "").lower()

        self.assertIn(
            "flag_for_account_team",
            names,
            f"Expected flag_for_account_team, got tools={names} content={content!r}",
        )
        self.assertNotIn("i've flagged", content)
        self.assertNotIn("i have flagged", content)
