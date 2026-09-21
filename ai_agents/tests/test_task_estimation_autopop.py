"""
Throttle Iteration 1 — A2 Task.save() auto-population + bulk_create path.

Run:
    python manage.py test ai_agents.tests.test_task_estimation_autopop --keepdb -v2
"""

from decimal import Decimal

from django.test import TestCase

from project.constants import TaskComplexityChoices, TaskTypeChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_user(**kwargs):
    uid = _uid()
    defaults = {
        "email": f"staff_{uid}@wearelfb.com",
        "username": f"staff_{uid}",
        "name": f"Staff {uid}",
        "password": "Password123",
        "role": UserRoleChoices.PROJECT_MANAGER,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def _make_project():
    uid = _uid()
    return Project.objects.create(name=f"Project {uid}")


class TaskSaveAutoPopulationTests(TestCase):
    def setUp(self):
        self.project = _make_project()

    def test_new_task_empty_fields_are_populated(self):
        task = Task.objects.create(
            project=self.project,
            name="Design logo mockup",
            description="",
        )
        task.refresh_from_db()
        self.assertEqual(task.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(task.complexity, TaskComplexityChoices.MEDIUM)
        self.assertEqual(float(task.estimated_hours), 8.0)

    def test_human_override_not_overwritten(self):
        task = Task.objects.create(
            project=self.project,
            name="Design brand campaign",
            description="full identity suite",
            task_type=TaskTypeChoices.WAREHOUSE,
            complexity=TaskComplexityChoices.SIMPLE,
            estimated_hours=Decimal("0.75"),
        )
        task.refresh_from_db()
        self.assertEqual(task.task_type, TaskTypeChoices.WAREHOUSE)
        self.assertEqual(task.complexity, TaskComplexityChoices.SIMPLE)
        self.assertEqual(task.estimated_hours, Decimal("0.75"))

    def test_update_does_not_backfill_nulls(self):
        # Create with explicit nulls suppressed by setting values, then clear
        # via QuerySet.update (bypasses save) and save again.
        task = Task.objects.create(
            project=self.project,
            name="Unrelated title xyz",
            task_type=TaskTypeChoices.SYSTEM,
            complexity=TaskComplexityChoices.SIMPLE,
            estimated_hours=Decimal("1.0"),
        )
        Task.objects.filter(pk=task.pk).update(
            task_type=None,
            complexity=None,
            estimated_hours=None,
        )
        task.refresh_from_db()
        self.assertIsNone(task.task_type)
        self.assertIsNone(task.complexity)
        self.assertIsNone(task.estimated_hours)

        task.name = "Still no auto fill on update"
        task.save()
        task.refresh_from_db()
        self.assertIsNone(task.task_type)
        self.assertIsNone(task.complexity)
        self.assertIsNone(task.estimated_hours)

    def test_partial_fill_only_missing(self):
        task = Task.objects.create(
            project=self.project,
            name="Quick photo shoot tweak",
            task_type=TaskTypeChoices.PHOTOGRAPHY,
            # complexity + hours left null
        )
        task.refresh_from_db()
        self.assertEqual(task.task_type, TaskTypeChoices.PHOTOGRAPHY)
        self.assertEqual(task.complexity, TaskComplexityChoices.SIMPLE)
        self.assertEqual(float(task.estimated_hours), 2.0)

    def test_representative_type_hours(self):
        cases = [
            ("Production merch embroidery", TaskTypeChoices.PRODUCTION, "medium", 5.0),
            # "edit" is a SIMPLE_SIGNAL — complexity is simple (3.0h for video_edit)
            ("Video reel edit footage", TaskTypeChoices.VIDEO_EDIT, "simple", 3.0),
            ("Warehouse pack and ship", TaskTypeChoices.WAREHOUSE, "medium", 1.5),
            ("Instagram social caption", TaskTypeChoices.SOCIAL_POST, "medium", 2.5),
        ]
        for name, expected_type, expected_complexity, expected_hours in cases:
            with self.subTest(name=name):
                task = Task.objects.create(project=self.project, name=name)
                task.refresh_from_db()
                self.assertEqual(task.task_type, expected_type)
                self.assertEqual(task.complexity, expected_complexity)
                self.assertEqual(float(task.estimated_hours), expected_hours)

    def test_unknown_type_uses_absolute_fallback(self):
        task = Task.objects.create(
            project=self.project,
            name="Miscellaneous admin note",
        )
        task.refresh_from_db()
        self.assertIsNone(task.task_type)
        self.assertEqual(task.complexity, TaskComplexityChoices.MEDIUM)
        self.assertEqual(float(task.estimated_hours), 4.0)

    def test_complex_signal_hours(self):
        task = Task.objects.create(
            project=self.project,
            name="Design full brand identity campaign",
        )
        task.refresh_from_db()
        self.assertEqual(task.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(task.complexity, TaskComplexityChoices.COMPLEX)
        self.assertEqual(float(task.estimated_hours), 24.0)


class BulkCreateEstimationTests(TestCase):
    """A2 exception path: bulk_create bypasses save()."""

    def setUp(self):
        self.project = _make_project()

    def test_bulk_create_receives_estimation_fields(self):
        from ai_agents.services.estimation import apply_estimation_fields

        tasks = [
            Task(
                name="Design logo",
                description="",
                project=self.project,
                is_ai_generated=True,
            ),
            Task(
                name="Warehouse pack order",
                description="",
                project=self.project,
                is_ai_generated=True,
            ),
        ]
        for t in tasks:
            apply_estimation_fields(t)

        created = Task.objects.bulk_create(tasks)
        Task.objects.bulk_update(
            created, ["task_type", "complexity", "estimated_hours"]
        )

        by_name = {t.name: t for t in Task.objects.filter(pk__in=[c.pk for c in created])}
        design = by_name["Design logo"]
        warehouse = by_name["Warehouse pack order"]

        self.assertEqual(design.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(float(design.estimated_hours), 8.0)
        self.assertEqual(warehouse.task_type, TaskTypeChoices.WAREHOUSE)
        self.assertEqual(float(warehouse.estimated_hours), 1.5)
