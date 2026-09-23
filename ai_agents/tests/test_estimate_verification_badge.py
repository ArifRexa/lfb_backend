"""B22 — task_estimate_verification badge rule."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.utils import timezone

from ai_agents.models import Badge
from ai_agents.services.badge_actions import apply_option
from ai_agents.services.badge_rules import BadgeRulesEngine
from ai_agents.services.estimate_verification import (
    logged_hours_for_task,
    should_fire_estimate_verification,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.models.task import TimeTracker
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"ev_{_counter}@example.com",
        "username": f"ev_{_counter}",
        "name": f"EV User {_counter}",
        "password": "Password123!",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def _make_project():
    return Project.objects.create(name="EV Project", code="EV-1")


def _track_hours(task, user, hours: Decimal):
    TimeTracker.objects.create(
        task=task,
        user=user,
        date=date.today(),
        total_duration=timedelta(seconds=float(hours) * 3600),
    )


@override_settings(BADGE_EVALUATION_MODE="sync")
class EstimateVerificationBadgeTests(TestCase):
    def setUp(self):
        self.assignee = _make_user()
        self.project = _make_project()
        self.engine = BadgeRulesEngine()
        self.task_ct = ContentType.objects.get_for_model(Task)

    def _parent_task(self, **kwargs):
        defaults = {
            "project": self.project,
            "assignee": self.assignee,
            "name": "Parent task",
            "status": TaskStatusChoices.IN_PROGRESS,
            "estimated_hours": Decimal("10"),
        }
        defaults.update(kwargs)
        return Task.objects.create(**defaults)

    def _evaluate(self, task):
        with self.captureOnCommitCallbacks(execute=True):
            self.engine.evaluate_object(task, timing="real-time")

    def test_parent_fires_when_logged_over_half_and_subtasks_low_progress(self):
        parent = self._parent_task()
        Task.objects.create(
            project=self.project,
            parent=parent,
            name="Sub A",
            status=TaskStatusChoices.PENDING,
        )
        Task.objects.create(
            project=self.project,
            parent=parent,
            name="Sub B",
            status=TaskStatusChoices.PENDING,
        )
        Task.objects.create(
            project=self.project,
            parent=parent,
            name="Sub C",
            status=TaskStatusChoices.COMPLETED,
        )
        _track_hours(parent, self.assignee, Decimal("6"))

        self.assertTrue(should_fire_estimate_verification(parent))
        self._evaluate(parent)

        badge = Badge.objects.get(
            rule_key="task_estimate_verification",
            content_type=self.task_ct,
            object_id=parent.pk,
            resolved_at__isnull=True,
        )
        self.assertEqual(badge.owner_id, self.assignee.pk)

    def test_parent_no_badge_when_subtask_progress_at_least_half(self):
        parent = self._parent_task()
        for i in range(2):
            Task.objects.create(
                project=self.project,
                parent=parent,
                name=f"Done {i}",
                status=TaskStatusChoices.COMPLETED,
            )
        _track_hours(parent, self.assignee, Decimal("6"))
        self.assertFalse(should_fire_estimate_verification(parent))

    def test_leaf_fires_when_logged_over_half(self):
        leaf = self._parent_task(name="Leaf")
        _track_hours(leaf, self.assignee, Decimal("6"))
        self.assertTrue(should_fire_estimate_verification(leaf))
        self._evaluate(leaf)
        self.assertTrue(
            Badge.objects.filter(
                rule_key="task_estimate_verification",
                object_id=leaf.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_no_badge_at_or_below_half_logged(self):
        task = self._parent_task()
        _track_hours(task, self.assignee, Decimal("5"))
        self.assertFalse(should_fire_estimate_verification(task))

    def test_auto_resolve_when_logged_drops_to_half(self):
        task = self._parent_task()
        _track_hours(task, self.assignee, Decimal("6"))
        self._evaluate(task)
        TimeTracker.objects.filter(task=task).update(
            total_duration=timedelta(hours=5)
        )
        self._evaluate(task)
        self.assertFalse(
            Badge.objects.filter(
                rule_key="task_estimate_verification",
                object_id=task.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_refire_after_auto_resolve(self):
        task = self._parent_task()
        _track_hours(task, self.assignee, Decimal("6"))
        self._evaluate(task)
        TimeTracker.objects.filter(task=task).update(
            total_duration=timedelta(hours=5)
        )
        self._evaluate(task)
        TimeTracker.objects.filter(task=task).update(
            total_duration=timedelta(hours=6)
        )
        self._evaluate(task)
        self.assertEqual(
            Badge.objects.filter(
                rule_key="task_estimate_verification",
                object_id=task.pk,
                resolved_at__isnull=True,
            ).count(),
            1,
        )

    def test_terminal_status_auto_resolves(self):
        task = self._parent_task()
        _track_hours(task, self.assignee, Decimal("6"))
        self._evaluate(task)
        task.status = TaskStatusChoices.COMPLETED
        task.save()
        self._evaluate(task)
        self.assertFalse(
            Badge.objects.filter(
                rule_key="task_estimate_verification",
                object_id=task.pk,
                resolved_at__isnull=True,
            ).exists()
        )

    def test_revise_hours_handler_updates_estimate(self):
        task = self._parent_task()
        _track_hours(task, self.assignee, Decimal("6"))
        self._evaluate(task)
        badge = Badge.objects.get(
            rule_key="task_estimate_verification",
            object_id=task.pk,
            resolved_at__isnull=True,
        )
        ok, result, err = apply_option(
            badge, "revise_hours", {"estimated_hours": 20}
        )
        self.assertTrue(ok, err)
        task.refresh_from_db()
        self.assertEqual(task.estimated_hours, Decimal("20"))
        self.assertIn("estimated_hours", result)

    def test_logged_hours_uses_assignee_tracker_sum(self):
        task = self._parent_task()
        other = _make_user()
        _track_hours(task, other, Decimal("8"))
        _track_hours(task, self.assignee, Decimal("3"))
        self.assertEqual(logged_hours_for_task(task), Decimal("3.00"))
