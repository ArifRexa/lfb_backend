"""
Tuesday backend fixes — remaining Thursday scorecard gaps.

Covers:
  - search_orders status_filter='open' → non-terminal statuses
  - get_weekly_risk / search_tasks due_this_week → calendar Mon–Sun
  - search_clients empty query → list active clients
  - search_tasks assigned_to_me → my tasks list

Run:
    python manage.py test ai_agents.tests.test_tuesday_tool_fixes --keepdb -v2
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.tools.client_tools import SearchClientsTool
from ai_agents.tools.dashboard_tools import GetWeeklyRiskTool
from ai_agents.tools.order_tools import SearchOrdersTool, _ORDER_OPEN_STATUSES
from ai_agents.tools.task_tools import SearchTasksTool
from client.models import Order
from project.constants import TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_staff():
    uid = _uid()
    return User.objects.create_user(
        email=f"pm_{uid}@example.com",
        username=f"pm_{uid}",
        name=f"PM {uid}",
        password="Password123",
        role=UserRoleChoices.PROJECT_MANAGER,
    )


def _make_client():
    uid = _uid()
    return User.objects.create_user(
        email=f"client_{uid}@example.com",
        username=f"client_{uid}",
        name=f"Client {uid}",
        password="Password123",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )


class OpenOrdersFilterTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client()
        self.open_order = Order.objects.create(
            client=self.client_user, status="pending"
        )
        self.confirmed = Order.objects.create(
            client=self.client_user, status="confirmed"
        )
        self.closed = Order.objects.create(
            client=self.client_user, status="delivered"
        )
        self.cancelled = Order.objects.create(
            client=self.client_user, status="cancelled"
        )

    def test_open_alias_returns_non_terminal_only(self):
        token = set_acting_user(self.staff)
        try:
            result = SearchOrdersTool()._run(status_filter="open", limit=20)
        finally:
            reset_acting_user(token)

        statuses = {o["status"] for o in result.get("orders", [])}
        self.assertTrue(statuses)
        self.assertTrue(statuses.issubset(_ORDER_OPEN_STATUSES))
        self.assertIn(self.open_order.status, statuses)
        self.assertNotIn("delivered", statuses)
        self.assertNotIn("cancelled", statuses)


class CalendarWeekRiskTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        today = timezone.now().date()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)
        mid_week = week_start + timedelta(days=2)
        outside = week_end + timedelta(days=3)

        self.project = Project.objects.create(name=f"Proj {_uid()}", created_by=self.staff)
        self.in_week = Task.objects.create(
            name=f"In week {_uid()}",
            project=self.project,
            status=TaskStatusChoices.PENDING,
            due_at=timezone.make_aware(
                timezone.datetime.combine(mid_week, timezone.datetime.min.time())
            ),
            assignee=self.staff,
        )
        self.outside = Task.objects.create(
            name=f"Outside {_uid()}",
            project=self.project,
            status=TaskStatusChoices.PENDING,
            due_at=timezone.make_aware(
                timezone.datetime.combine(outside, timezone.datetime.min.time())
            ),
            assignee=self.staff,
        )
        self.week_start = week_start
        self.week_end = week_end

    def test_get_weekly_risk_uses_calendar_week(self):
        token = set_acting_user(self.staff)
        try:
            result = GetWeeklyRiskTool()._run()
        finally:
            reset_acting_user(token)

        self.assertEqual(result["week_start"], str(self.week_start))
        self.assertEqual(result["week_end"], str(self.week_end))
        ids = {t["id"] for t in result["tasks_due_not_started"]["items"]}
        self.assertIn(self.in_week.id, ids)
        self.assertNotIn(self.outside.id, ids)

    def test_search_tasks_due_this_week(self):
        token = set_acting_user(self.staff)
        try:
            result = SearchTasksTool()._run(query="", due_this_week=True, limit=50)
        finally:
            reset_acting_user(token)

        ids = {t["id"] for t in result.get("tasks", [])}
        self.assertIn(self.in_week.id, ids)
        self.assertNotIn(self.outside.id, ids)


class ActiveClientsListTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.active = _make_client()
        self.inactive = _make_client()
        self.inactive.is_active = False
        self.inactive.save(update_fields=["is_active"])

    def test_empty_query_lists_active_clients(self):
        token = set_acting_user(self.staff)
        try:
            result = SearchClientsTool()._run(query="", limit=50, active_only=True)
        finally:
            reset_acting_user(token)

        ids = {c["id"] for c in result.get("clients", [])}
        self.assertIn(self.active.id, ids)
        self.assertNotIn(self.inactive.id, ids)
        self.assertGreaterEqual(result["total_matches"], 1)


class MyTasksListTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.other = _make_staff()
        self.project = Project.objects.create(name=f"Proj {_uid()}", created_by=self.staff)
        self.mine = Task.objects.create(
            name=f"Mine {_uid()}",
            project=self.project,
            status=TaskStatusChoices.PENDING,
            assignee=self.staff,
        )
        self.theirs = Task.objects.create(
            name=f"Theirs {_uid()}",
            project=self.project,
            status=TaskStatusChoices.PENDING,
            assignee=self.other,
        )

    def test_assigned_to_me_returns_only_own_tasks(self):
        token = set_acting_user(self.staff)
        try:
            result = SearchTasksTool()._run(query="", assigned_to_me=True, limit=50)
        finally:
            reset_acting_user(token)

        ids = {t["id"] for t in result.get("tasks", [])}
        self.assertIn(self.mine.id, ids)
        self.assertNotIn(self.theirs.id, ids)
