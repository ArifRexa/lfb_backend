"""
Tests for WeeklyAgendaService — weekly/daily agenda system.

Run:
    MEILI_MASTER_KEY=test uv run python manage.py test integration.tests.test_agenda -v2
"""
import os
os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from django.contrib.auth.hashers import make_password
from django.contrib.contenttypes.models import ContentType

from ai_agents.models import ActionItemBadge
from integration.models import GmailEmail, GmailAccount, SenderProjectMapping
from integration.models.extraction_feedback import ExtractionFeedback
from integration.models.gmail import RoutingStatus
from project.models import Project, Task
from project.constants import TaskStatusChoices, ProjectStatusChoices
from user.models import User
from user.constants import UserRoleChoices


class AgendaTestMixin:
    """Shared setup for agenda tests."""

    def _create_base_objects(self):
        self.owner = User.objects.create(
            email="owner@wearelfb.com",
            name="Owner User",
            username="owner",
            role=UserRoleChoices.OWNER,
            password=make_password("test"),
            is_active=True,
        )
        self.other_user = User.objects.create(
            email="other@wearelfb.com",
            name="Other User",
            username="other",
            role=UserRoleChoices.OWNER,
            password=make_password("test"),
            is_active=True,
        )
        self.client_user = User.objects.create(
            email="client@acme.com",
            name="Client User",
            username="clientuser",
            role=UserRoleChoices.CLIENT,
            password=make_password("test"),
        )
        self.project = Project.objects.create(
            name="Test Project",
            code="PRJ-001",
            client=self.client_user,
        )
        self.gmail_account = GmailAccount.objects.create(
            email_address="inbox@wearelfb.com",
            user=self.owner,
            access_token="test",
            refresh_token="test",
            token_expiry=timezone.now() + timedelta(hours=1),
        )
        self.email_ct = ContentType.objects.get_for_model(GmailEmail)
        self.user_ct = ContentType.objects.get_for_model(User)

    def _create_email(self, subject="Test email", sender="sender@acme.com"):
        return GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id=f"msg-{timezone.now().timestamp()}",
            thread_id="thread-001",
            sender_email=sender,
            subject=subject,
            body_text="Test body",
            received_at=timezone.now(),
            project=self.project,
            client=self.client_user,
        )

    def _create_action_badge(self, owner, source="email", status="pending", priority="medium", confidence=0.85, title="Test action"):
        email = self._create_email() if source == "email" else None
        return ActionItemBadge.objects.create(
            badge_type="warning",
            description=f"Action: {title}",
            rule_key="email_action_item" if source == "email" else "fireflies_action_item",
            content_type=self.email_ct if email else self.user_ct,
            object_id=email.pk if email else owner.pk,
            owner=owner,
            source=source,
            source_email=email,
            title=title,
            action_status=status,
            priority=priority,
            confidence=confidence,
        )


class TestGetActionItemBadges(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_action_item_badges_grouped_by_source(self):
        """Email and fireflies badges separated in result."""
        self._create_action_badge(self.owner, source="email", title="Email task")
        self._create_action_badge(self.owner, source="email", title="Email task 2")
        self._create_action_badge(self.owner, source="fireflies", title="Meeting task")

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_action_item_badges(self.owner)

        self.assertEqual(result["email"]["count"], 2)
        self.assertEqual(result["fireflies"]["count"], 1)
        self.assertEqual(len(result["email"]["items"]), 2)
        self.assertEqual(len(result["fireflies"]["items"]), 1)

    def test_badges_filtered_by_owner(self):
        """Only badges owned by requested user are returned."""
        self._create_action_badge(self.owner, title="Mine")
        self._create_action_badge(self.other_user, title="Not mine")

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_action_item_badges(self.owner)

        total = result["email"]["count"] + result["fireflies"]["count"]
        self.assertEqual(total, 1)

    def test_resolved_badges_excluded(self):
        """Badges with action_status not in pending/snoozed are excluded."""
        self._create_action_badge(self.owner, status="pending")
        self._create_action_badge(self.owner, status="accepted")
        self._create_action_badge(self.owner, status="rejected")

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_action_item_badges(self.owner)

        total = result["email"]["count"] + result["fireflies"]["count"]
        self.assertEqual(total, 1)

    def test_since_filter_for_lite(self):
        """When since is provided, new_count only counts badges created after cutoff."""
        old_badge = self._create_action_badge(self.owner, title="Old")
        old_badge.created_at = timezone.now() - timedelta(days=3)
        old_badge.save(update_fields=["created_at"])

        self._create_action_badge(self.owner, title="New")

        from integration.services.agenda import WeeklyAgendaService
        yesterday = timezone.now() - timedelta(days=1)
        result = WeeklyAgendaService._get_action_item_badges(self.owner, since=yesterday)

        self.assertEqual(result["email"]["count"], 2)  # total pending
        self.assertEqual(result["email"]["new_count"], 1)  # only new one


class TestGetTasksSummary(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def _create_task(self, name, due_at, status=TaskStatusChoices.PENDING, assignee=None):
        return Task.objects.create(
            name=name,
            project=self.project,
            due_at=due_at,
            status=status,
            assignee=assignee or self.owner,
        )

    def test_week_range_returns_week_tasks(self):
        """week_range=True returns tasks due in next 7 days."""
        now = timezone.now()
        self._create_task("Due today", now)
        self._create_task("Due in 3 days", now + timedelta(days=3))
        self._create_task("Due in 10 days", now + timedelta(days=10))
        self._create_task("Overdue", now - timedelta(days=2))

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_tasks_summary(self.owner, week_range=True)

        self.assertEqual(result["due_this_week"]["count"], 2)
        self.assertEqual(result["overdue"]["count"], 1)

    def test_today_only_returns_today_tasks(self):
        """week_range=False returns only today's tasks."""
        now = timezone.now()
        self._create_task("Due today", now)
        self._create_task("Due tomorrow", now + timedelta(days=1))
        self._create_task("Overdue", now - timedelta(days=2))

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_tasks_summary(self.owner, week_range=False)

        self.assertEqual(result["due_today"]["count"], 1)
        self.assertEqual(result["overdue"]["count"], 1)

    def test_completed_tasks_excluded(self):
        """Completed/cancelled/archived tasks not counted."""
        now = timezone.now()
        self._create_task("Active", now, status=TaskStatusChoices.PENDING)
        self._create_task("Done", now, status=TaskStatusChoices.COMPLETED)
        self._create_task("Cancelled", now, status=TaskStatusChoices.CANCELLED)

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_tasks_summary(self.owner, week_range=False)

        self.assertEqual(result["due_today"]["count"], 1)


class TestGetEmailStatus(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_unrouted_email_count_and_samples(self):
        """Returns count and oldest 3 unrouted emails."""
        for i in range(5):
            email = self._create_email(subject=f"Unrouted {i}", sender=f"s{i}@test.com")
            email.routing_status = RoutingStatus.UNROUTED
            email.save(update_fields=["routing_status"])

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_email_status(self.owner)

        self.assertEqual(result["unrouted_count"], 5)
        self.assertEqual(len(result["unrouted_samples"]), 3)

    def test_no_unrouted_emails(self):
        """Empty result when no unrouted emails."""
        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_email_status(self.owner)

        self.assertEqual(result["unrouted_count"], 0)
        self.assertEqual(len(result["unrouted_samples"]), 0)


class TestGetLearningStats(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_deactivated_mappings_counted(self):
        """Counts mappings deactivated in last 7 days."""
        SenderProjectMapping.objects.create(
            sender_email="noisy@spam.com",
            sender_domain="spam.com",
            project=self.project,
            is_active=False,
        )
        SenderProjectMapping.objects.create(
            sender_email="good@acme.com",
            sender_domain="acme.com",
            project=self.project,
            is_active=True,
        )

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_learning_stats(days_back=7)

        self.assertEqual(result["deactivated_count"], 1)

    def test_domain_trust_levels(self):
        """Counts trusted vs noisy domains based on ExtractionFeedback."""
        email1 = self._create_email(sender="a@trusted.com")
        ExtractionFeedback.objects.create(
            email=email1, sender_email="a@trusted.com",
            sender_domain="trusted.com",
            total_items_extracted=10, items_accepted=9, items_rejected=1,
        )
        email2 = self._create_email(sender="b@noisy.com")
        ExtractionFeedback.objects.create(
            email=email2, sender_email="b@noisy.com",
            sender_domain="noisy.com",
            total_items_extracted=10, items_accepted=2, items_rejected=8,
        )

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_learning_stats(days_back=7)

        self.assertGreaterEqual(result["trusted_domains"], 1)
        self.assertGreaterEqual(result["noisy_domains"], 1)


class TestGetProjectHealth(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_at_risk_projects(self):
        """Projects with deadline within 7 days and incomplete tasks."""
        today = timezone.now().date()
        self.project.est_end_date = today + timedelta(days=5)
        self.project.status = ProjectStatusChoices.IN_PROGRESS
        self.project.save()
        Task.objects.create(
            name="Incomplete task", project=self.project,
            status=TaskStatusChoices.PENDING, assignee=self.owner,
        )
        Task.objects.create(
            name="Done task", project=self.project,
            status=TaskStatusChoices.COMPLETED, assignee=self.owner,
        )

        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_project_health(self.owner)

        self.assertEqual(result["at_risk_count"], 1)
        self.assertEqual(result["at_risk"][0]["incomplete_tasks"], 1)

    def test_no_at_risk_projects(self):
        """No at-risk projects when deadlines are far away."""
        from integration.services.agenda import WeeklyAgendaService
        result = WeeklyAgendaService._get_project_health(self.owner)

        self.assertEqual(result["at_risk_count"], 0)


class TestBuildAgenda(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_build_full_agenda_with_all_sections(self):
        """Full agenda includes all 5 sections."""
        today = timezone.now()
        self._create_action_badge(self.owner, source="email")
        Task.objects.create(
            name="Due soon", project=self.project,
            due_at=today + timedelta(days=2),
            status=TaskStatusChoices.PENDING, assignee=self.owner,
        )

        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_full_agenda(self.owner)

        self.assertIn("action_items", agenda)
        self.assertIn("tasks", agenda)
        self.assertIn("emails", agenda)
        self.assertIn("learning", agenda)
        self.assertIn("projects", agenda)

    def test_build_full_agenda_empty_user(self):
        """User with zero items returns empty sections but valid structure."""
        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_full_agenda(self.other_user)

        total = (
            agenda["action_items"]["email"]["count"]
            + agenda["action_items"]["fireflies"]["count"]
            + agenda["tasks"].get("due_this_week", {}).get("count", 0)
            + agenda["tasks"]["overdue"]["count"]
        )
        self.assertEqual(total, 0)

    def test_build_lite_agenda_no_learning_or_projects(self):
        """Lite agenda skips learning and projects sections."""
        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_lite_agenda(self.owner)

        self.assertIn("action_items", agenda)
        self.assertIn("tasks", agenda)
        self.assertNotIn("learning", agenda)
        self.assertNotIn("projects", agenda)

    def test_build_lite_agenda_today_tasks_only(self):
        """Lite tasks use due_today, not due_this_week."""
        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_lite_agenda(self.owner)

        self.assertIn("due_today", agenda["tasks"])
        self.assertNotIn("due_this_week", agenda["tasks"])


class TestFormatAgendaText(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_format_full_contains_all_sections(self):
        """Formatted full text has all section headers."""
        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_full_agenda(self.owner)
        text = WeeklyAgendaService.format_agenda_text(agenda, "full")

        self.assertIn("Weekly Agenda", text)
        self.assertIn("Action Items", text)
        self.assertIn("Tasks", text)

    def test_format_lite_shorter(self):
        """Lite format does not include Learning or Projects sections."""
        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_lite_agenda(self.owner)
        text = WeeklyAgendaService.format_agenda_text(agenda, "lite")

        self.assertIn("Daily Briefing", text)
        self.assertNotIn("Learning", text)
        self.assertNotIn("Projects", text)

    def test_format_truncation_under_2k(self):
        """Output stays under 2000 chars even with lots of data."""
        now = timezone.now()
        for i in range(20):
            self._create_action_badge(self.owner, source="email", title=f"Long action item number {i} with extra text padding")
            Task.objects.create(
                name=f"Task {i} with a fairly long name for testing truncation behavior",
                project=self.project, due_at=now + timedelta(days=i % 7),
                status=TaskStatusChoices.PENDING, assignee=self.owner,
            )

        from integration.services.agenda import WeeklyAgendaService
        agenda = WeeklyAgendaService.build_full_agenda(self.owner)
        text = WeeklyAgendaService.format_agenda_text(agenda, "full")

        self.assertLessEqual(len(text), 2000)


from unittest.mock import patch


class TestWeeklyAgendaTask(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_weekly_agenda_task_creates_badges(self):
        """Task creates one badge per active user with actionable items."""
        today = timezone.now()
        self._create_action_badge(self.owner, source="email")
        Task.objects.create(
            name="Due soon", project=self.project,
            due_at=today + timedelta(days=2),
            status=TaskStatusChoices.PENDING, assignee=self.other_user,
        )

        from integration.tasks import generate_weekly_agenda_task
        result = generate_weekly_agenda_task()

        self.assertEqual(result["agendas_created"], 2)

        owner_badge = ActionItemBadge.objects.filter(
            owner=self.owner, rule_key="weekly_agenda",
        ).first()
        self.assertIsNotNone(owner_badge)
        self.assertEqual(owner_badge.source, "bravo")
        self.assertIn("Weekly Agenda", owner_badge.title)

    def test_weekly_agenda_skips_empty_users(self):
        """No badge created for users with zero actionable items."""
        from integration.tasks import generate_weekly_agenda_task
        result = generate_weekly_agenda_task()

        self.assertEqual(result["agendas_created"], 0)
        self.assertEqual(
            ActionItemBadge.objects.filter(rule_key="weekly_agenda").count(), 0
        )

    def test_duplicate_prevention(self):
        """Running task twice same day does not create duplicate badges."""
        self._create_action_badge(self.owner, source="email")

        from integration.tasks import generate_weekly_agenda_task
        generate_weekly_agenda_task()
        generate_weekly_agenda_task()

        count = ActionItemBadge.objects.filter(
            owner=self.owner, rule_key="weekly_agenda",
            created_at__date=timezone.now().date(),
        ).count()
        self.assertEqual(count, 1)


class TestDailyAgendaTask(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_daily_agenda_creates_lite_badges(self):
        """Daily task creates lite badges."""
        self._create_action_badge(self.owner, source="email")

        from integration.tasks import generate_daily_agenda_task
        result = generate_daily_agenda_task()

        self.assertGreaterEqual(result["agendas_created"], 1)
        badge = ActionItemBadge.objects.filter(
            owner=self.owner, rule_key="daily_agenda",
        ).first()
        self.assertIsNotNone(badge)
        self.assertIn("Daily Briefing", badge.title)

    def test_no_active_users_returns_zero(self):
        """Deactivated users produce no badges."""
        self.owner.is_active = False
        self.owner.save()
        self.other_user.is_active = False
        self.other_user.save()

        from integration.tasks import generate_daily_agenda_task
        result = generate_daily_agenda_task()

        self.assertEqual(result["agendas_created"], 0)


class TestGetWeeklyAgendaTool(AgendaTestMixin, TestCase):

    def setUp(self):
        self._create_base_objects()

    def test_explicit_full_scope(self):
        """Explicit full scope returns full agenda."""
        self._create_action_badge(self.owner, source="email")

        from ai_agents.tools.dashboard_tools import GetWeeklyAgendaTool
        tool = GetWeeklyAgendaTool()
        result = tool._run(user_id=self.owner.id, scope="full")

        self.assertIn("Weekly Agenda", result["title"])

    def test_explicit_lite_scope(self):
        """Explicit lite scope returns lite regardless of day."""
        self._create_action_badge(self.owner, source="email")

        from ai_agents.tools.dashboard_tools import GetWeeklyAgendaTool
        tool = GetWeeklyAgendaTool()
        result = tool._run(user_id=self.owner.id, scope="lite")

        self.assertIn("Daily Briefing", result["title"])

    def test_empty_agenda(self):
        """User with no items gets appropriate message."""
        from ai_agents.tools.dashboard_tools import GetWeeklyAgendaTool
        tool = GetWeeklyAgendaTool()
        result = tool._run(user_id=self.owner.id, scope="lite")

        self.assertIn("no actionable items", result["summary"].lower())
