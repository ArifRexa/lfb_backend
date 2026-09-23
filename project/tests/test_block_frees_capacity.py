"""
Throttle A7 — block_frees_capacity inference and swimlane utilisation.
"""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from project.constants import TaskStatusChoices
from project.models import Project, Task
from project.services.task_blocking import infer_block_frees_capacity
from project.services.workload import _hours_for_utilisation
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"block_{_counter}@example.com",
        "username": f"block_{_counter}",
        "name": f"Block User {_counter}",
        "password": "Password123",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


class InferBlockFreesCapacityTests(TestCase):
    def test_external_keywords_true(self):
        self.assertTrue(infer_block_frees_capacity("Waiting on client approval"))
        self.assertTrue(infer_block_frees_capacity("Vendor shipment delayed"))

    def test_internal_keywords_false(self):
        self.assertFalse(infer_block_frees_capacity("Waiting on teammate for file"))
        self.assertFalse(infer_block_frees_capacity("Blocked by dependency on API"))

    def test_empty_defaults_false(self):
        self.assertFalse(infer_block_frees_capacity(""))
        self.assertFalse(infer_block_frees_capacity("   "))


class TaskBlockedCapacityIntegrationTests(TestCase):
    def setUp(self):
        self.user = _make_user()
        self.project = Project.objects.create(name="Block P", code="BLK-1")

    def test_blocked_with_client_reason_sets_flag(self):
        task = Task.objects.create(
            project=self.project,
            name="Blocked task",
            assignee=self.user,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("10"),
        )
        task._blocking_reason = "Waiting on client approval"
        task.status = TaskStatusChoices.BLOCKED
        task.save()
        task.refresh_from_db()
        self.assertTrue(task.block_frees_capacity)

    def test_utilisation_excludes_capacity_free_blocked(self):
        task = Task.objects.create(
            project=self.project,
            name="Blocked external",
            assignee=self.user,
            status=TaskStatusChoices.IN_PROGRESS,
            estimated_hours=Decimal("10"),
            due_at=timezone.now() + timedelta(days=2),
        )
        task._blocking_reason = "Waiting on client approval"
        task.status = TaskStatusChoices.BLOCKED
        task.save()
        task.refresh_from_db()
        self.assertTrue(task.block_frees_capacity)
        self.assertEqual(_hours_for_utilisation(task), Decimal("0"))
