"""
Throttle Iteration 1 — A3 recurring task estimation inheritance.

Run:
    python manage.py test ai_agents.tests.test_task_recurrence_estimation --keepdb -v2
"""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from project.constants import (
    TaskComplexityChoices,
    TaskRecurrenceFrequencyChoices,
    TaskRecurrenceStatusChoices,
    TaskTypeChoices,
)
from project.models import Project, Task
from project.models.task import TaskRecurrence
from project.services.task_recurrence import create_instance
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class RecurrenceEstimationInheritanceTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.user = User.objects.create_user(
            email=f"recur_{uid}@wearelfb.com",
            username=f"recur_{uid}",
            name=f"Recur {uid}",
            password="Password123",
            role=UserRoleChoices.PROJECT_MANAGER,
            is_active=True,
        )
        self.project = Project.objects.create(name=f"Recur Project {uid}")

    def test_instance_inherits_estimation_fields(self):
        template = Task.objects.create(
            project=self.project,
            name="Weekly design check-in",
            assignee=self.user,
            created_by=self.user,
            task_type=TaskTypeChoices.DESIGN,
            complexity=TaskComplexityChoices.SIMPLE,
            estimated_hours=Decimal("3.00"),
        )
        starts = timezone.now()
        recurrence = TaskRecurrence.objects.create(
            template_task=template,
            frequency=TaskRecurrenceFrequencyChoices.WEEKLY,
            status=TaskRecurrenceStatusChoices.ACTIVE,
            starts_at=starts,
            next_occurrence_at=starts + timedelta(days=7),
        )

        occurrence = starts + timedelta(days=7)
        instance = create_instance(recurrence, occurrence)
        instance.refresh_from_db()

        self.assertEqual(instance.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(instance.complexity, TaskComplexityChoices.SIMPLE)
        self.assertEqual(instance.estimated_hours, Decimal("3.00"))
        self.assertEqual(instance.recurrence_source_id, recurrence.pk)
        self.assertNotEqual(instance.pk, template.pk)

    def test_instance_with_null_template_gets_a2_defaults(self):
        # Template created with explicit values then cleared via update so
        # create_instance copies nulls and Task.save() A2 fills them.
        template = Task.objects.create(
            project=self.project,
            name="Design logo mockup",
            assignee=self.user,
            created_by=self.user,
        )
        # Ensure template itself was auto-populated; then wipe for inheritance test.
        Task.objects.filter(pk=template.pk).update(
            task_type=None,
            complexity=None,
            estimated_hours=None,
        )
        template.refresh_from_db()

        starts = timezone.now()
        recurrence = TaskRecurrence.objects.create(
            template_task=template,
            frequency=TaskRecurrenceFrequencyChoices.WEEKLY,
            status=TaskRecurrenceStatusChoices.ACTIVE,
            starts_at=starts,
            next_occurrence_at=starts + timedelta(days=7),
        )
        instance = create_instance(recurrence, starts + timedelta(days=7))
        instance.refresh_from_db()

        self.assertEqual(instance.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(instance.complexity, TaskComplexityChoices.MEDIUM)
        self.assertEqual(float(instance.estimated_hours), 8.0)
