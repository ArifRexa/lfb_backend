"""Week 2 Wednesday — Badge-4 and Badge-2 verification tests."""

from datetime import date, timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from ai_agents.models import Badge, BadgeType
from ai_agents.services.badge_actions import batch_resolve_vertical_badges
from ai_agents.services.badge_rules import (
    BadgeRulesEngine,
    get_options_for_rule,
    _task_unassigned_vertical,
)
from ai_agents.services.time_review import (
    RULE_KEY,
    TIME_REVIEW_DESCRIPTION,
    ZERO_TIME_DESCRIPTION,
    auto_resolve_friday_time_review_badges,
    auto_resolve_time_review_for_user,
    create_thursday_time_review_badges,
    user_has_time_this_week,
)
from project.constants import TaskStatusChoices
from project.filters import TaskFilterSet
from project.models.project import Project
from project.models.task import Task, TimeTracker
from project.task_vertical import (
    get_confirmed_vertical_for_task,
    get_task_vertical_keys,
    role_derived_vertical_keys,
)
from user.constants import UserRoleChoices
from user.models import User


def _uid():
    import uuid

    return uuid.uuid4().hex[:8]


def _make_user(name, role=UserRoleChoices.OTHER, **kwargs):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}{uid}@example.com",
        username=f"{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
        **kwargs,
    )


def _make_project(owner=None):
    if owner is None:
        owner = _make_user("Owner", role=UserRoleChoices.OWNER)
    return Project.objects.create(
        name="Wednesday Project",
        status="pending",
        created_by=owner,
        start_date=date.today() - timedelta(days=10),
        est_end_date=date.today() + timedelta(days=30),
    )


def _make_task(project, assignee=None, **kwargs):
    return Task.objects.create(
        project=project,
        assignee=assignee,
        name=kwargs.pop("name", "Wednesday Task"),
        status=kwargs.pop("status", TaskStatusChoices.PENDING),
        **kwargs,
    )


@override_settings(BADGE_EVALUATION_MODE="sync")
class Badge4OperationalVerticalTests(TestCase):
    def setUp(self):
        self.pm = _make_user("Jana", role=UserRoleChoices.PRODUCTION_LEAD)
        self.project = _make_project(owner=self.pm)

    def test_check_flags_unassigned_task(self):
        task = _make_task(self.project, assignee=None)
        self.assertTrue(_task_unassigned_vertical(task))

    def _evaluate_task_badges(self, task):
        engine = BadgeRulesEngine()
        return engine.evaluate_object(task, timing="real-time")

    def test_realtime_rule_creates_badge_on_save(self):
        task = _make_task(self.project, assignee=None)
        self._evaluate_task_badges(task)
        badge = Badge.objects.filter(
            rule_key="task_unassigned_vertical",
            object_id=task.pk,
            resolved_at__isnull=True,
        ).first()
        self.assertIsNotNone(badge)
        self.assertEqual(badge.badge_type, BadgeType.WARNING)

    def test_vertical_chips_match_client_spec(self):
        task = _make_task(self.project, assignee=None)
        self._evaluate_task_badges(task)
        badge = Badge.objects.get(
            rule_key="task_unassigned_vertical",
            object_id=task.pk,
            resolved_at__isnull=True,
        )
        options = get_options_for_rule("task_unassigned_vertical", badge=badge)
        vertical_options = [o for o in options if o["key"] == "set_vertical"]
        labels = {o["label"] for o in vertical_options}
        self.assertEqual(
            labels,
            {"Design", "Production", "Social", "Architecture", "Photography"},
        )

    def test_vertical_resolution_clears_badge_and_condition(self):
        from ai_agents.services.audit_actions import resolve_set_vertical

        task = _make_task(self.project, assignee=None)
        self._evaluate_task_badges(task)
        badge = Badge.objects.get(
            rule_key="task_unassigned_vertical",
            object_id=task.pk,
            resolved_at__isnull=True,
        )
        resolve_set_vertical(badge, {"vertical": "design"})
        badge.resolve(method="human", note="vertical selected")
        task.refresh_from_db()
        self.assertFalse(_task_unassigned_vertical(task))

        engine = BadgeRulesEngine()
        created, resolved = engine.evaluate_object(task, timing="real-time")
        self.assertEqual(created, [])
        self.assertEqual(resolved, [])

    def test_batch_resolve_applies_same_vertical(self):
        task_a = _make_task(self.project, assignee=None, name="Task A")
        task_b = _make_task(self.project, assignee=None, name="Task B")
        self._evaluate_task_badges(task_a)
        self._evaluate_task_badges(task_b)
        badges = list(
            Badge.objects.filter(
                rule_key="task_unassigned_vertical",
                object_id__in=[task_a.pk, task_b.pk],
                resolved_at__isnull=True,
            ).order_by("id")
        )
        self.assertEqual(len(badges), 2)
        owner = badges[0].owner
        result = batch_resolve_vertical_badges(
            owner,
            [b.id for b in badges],
            "production",
        )
        self.assertEqual(result["resolved_count"], 2)
        for badge in badges:
            badge.refresh_from_db()
            self.assertIsNotNone(badge.resolved_at)
            self.assertEqual(badge.resolution_data["vertical"], "production")

    def test_design_chip_sets_effective_vertical(self):
        from ai_agents.services.audit_actions import resolve_set_vertical

        task = _make_task(self.project, assignee=None)
        self._evaluate_task_badges(task)
        badge = Badge.objects.get(
            rule_key="task_unassigned_vertical",
            object_id=task.pk,
            resolved_at__isnull=True,
        )
        resolve_set_vertical(badge, {"vertical": "design"})
        badge.resolve(method="human", note="vertical selected")

        self.assertEqual(get_confirmed_vertical_for_task(task), "design")
        self.assertEqual(get_task_vertical_keys(task), frozenset({"design"}))

    def test_filter_by_design_returns_chip_assigned_unassigned_task(self):
        from ai_agents.services.audit_actions import resolve_set_vertical

        task = _make_task(self.project, assignee=None, name="Chip Design Task")
        self._evaluate_task_badges(task)
        badge = Badge.objects.get(
            rule_key="task_unassigned_vertical",
            object_id=task.pk,
            resolved_at__isnull=True,
        )
        resolve_set_vertical(badge, {"vertical": "design"})
        badge.resolve(method="human", note="vertical selected")

        filtered = TaskFilterSet(
            data={"vertical": ["design"]},
            queryset=Task.objects.filter(project=self.project),
        ).qs
        self.assertIn(task, filtered)

        unassigned = TaskFilterSet(
            data={"vertical": ["unassigned"]},
            queryset=Task.objects.filter(project=self.project),
        ).qs
        self.assertNotIn(task, unassigned)

    def test_role_derived_vertical_unchanged_without_badge_override(self):
        designer = _make_user("Designer", role=UserRoleChoices.JR_DESIGNER)
        task = _make_task(self.project, assignee=designer)
        self.assertIsNone(get_confirmed_vertical_for_task(task))
        self.assertEqual(role_derived_vertical_keys(task), frozenset({"design"}))
        self.assertEqual(get_task_vertical_keys(task), frozenset({"design"}))
        self.assertFalse(_task_unassigned_vertical(task))

        filtered = TaskFilterSet(
            data={"vertical": ["design"]},
            queryset=Task.objects.filter(project=self.project),
        ).qs
        self.assertIn(task, filtered)


class Badge2ThursdayTimeReviewTests(TestCase):
    def setUp(self):
        self.user = _make_user("Worker", role=UserRoleChoices.JR_DESIGNER)
        self.client_user = _make_user("ClientUser", role=UserRoleChoices.CLIENT)
        self.ooo_user = _make_user(
            "OOO",
            role=UserRoleChoices.JR_PRODUCTION,
            access_halt_reason="application_pending",
        )
        self.project = _make_project()
        self.task = _make_task(self.project, assignee=self.user)

    def test_celery_schedule_entries_exist(self):
        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertIn("create-thursday-time-review-badges", schedule)
        self.assertIn("auto-resolve-friday-time-review-badges", schedule)
        thursday = schedule["create-thursday-time-review-badges"]["schedule"]
        friday = schedule["auto-resolve-friday-time-review-badges"]["schedule"]
        self.assertEqual(thursday.hour, {15})
        self.assertEqual(thursday.day_of_week, {4})
        self.assertEqual(friday.hour, {17})
        self.assertEqual(friday.day_of_week, {5})

    def test_create_badges_for_active_team_members_only(self):
        monday = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
        TimeTracker.objects.create(
            user=self.user,
            task=self.task,
            date=monday,
            total_duration=timedelta(hours=2),
        )

        result = create_thursday_time_review_badges()
        self.assertGreaterEqual(result["created"], 1)

        user_ct = ContentType.objects.get_for_model(User)
        badge = Badge.objects.get(
            rule_key=RULE_KEY,
            content_type=user_ct,
            object_id=self.user.pk,
            resolved_at__isnull=True,
        )
        self.assertIn("Weekly time review", badge.description)
        self.assertTrue(user_has_time_this_week(self.user))
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                object_id=self.client_user.pk,
                resolved_at__isnull=True,
            ).exists()
        )
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                object_id=self.ooo_user.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_zero_time_message(self):
        zero_user = _make_user("Zero", role=UserRoleChoices.JR_PHOTOGRAPHER)
        create_thursday_time_review_badges()
        user_ct = ContentType.objects.get_for_model(User)
        badge = Badge.objects.get(
            rule_key=RULE_KEY,
            content_type=user_ct,
            object_id=zero_user.pk,
            resolved_at__isnull=True,
        )
        self.assertEqual(badge.description, ZERO_TIME_DESCRIPTION)
        self.assertFalse(badge.resolution_data.get("has_time"))

    def test_auto_resolve_on_time_page_visit(self):
        create_thursday_time_review_badges()
        resolved = auto_resolve_time_review_for_user(self.user)
        self.assertEqual(resolved, 1)
        user_ct = ContentType.objects.get_for_model(User)
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                content_type=user_ct,
                object_id=self.user.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_friday_auto_resolve(self):
        create_thursday_time_review_badges()
        user_ct = ContentType.objects.get_for_model(User)
        open_before = Badge.objects.filter(
            rule_key=RULE_KEY,
            content_type=user_ct,
            object_id=self.user.pk,
            resolved_at__isnull=True,
        ).count()
        self.assertEqual(open_before, 1)
        result = auto_resolve_friday_time_review_badges()
        self.assertGreaterEqual(result["resolved"], 1)
        self.assertFalse(
            Badge.objects.filter(
                rule_key=RULE_KEY,
                content_type=user_ct,
                object_id=self.user.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_time_review_view_auto_resolves(self):
        create_thursday_time_review_badges()
        api = APIClient()
        api.force_authenticate(user=self.user)
        response = api.get("/api/v1/ai-agents/time-review/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["badges_resolved"], 1)

    def test_weekly_time_review_options_include_review_chip(self):
        options = get_options_for_rule(RULE_KEY)
        keys = {option["key"] for option in options}
        self.assertIn("review_my_time", keys)
        self.assertIn("defer_for_review", keys)

    def test_duplicate_thursday_run_skips_existing_open_badge(self):
        first = create_thursday_time_review_badges()
        user_ct = ContentType.objects.get_for_model(User)
        open_for_user = Badge.objects.filter(
            rule_key=RULE_KEY,
            content_type=user_ct,
            object_id=self.user.pk,
            resolved_at__isnull=True,
        ).exists()
        self.assertTrue(open_for_user)
        second = create_thursday_time_review_badges()
        self.assertGreaterEqual(first["created"], 1)
        self.assertGreaterEqual(second["skipped"], 1)
        self.assertEqual(second["created"], 0)
