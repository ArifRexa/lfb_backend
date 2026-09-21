"""
Throttle A6 — ActionItemBadge accept/delegate field passthrough.
"""

from datetime import date
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.constants import ActionTypeChoices
from ai_agents.models import ActionItemBadge
from integration.models import FirefliesMeeting
from project.constants import TaskComplexityChoices, TaskTypeChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_user(**kwargs):
    global _counter
    _counter += 1
    defaults = {
        "email": f"badge_{_counter}@example.com",
        "username": f"badge_{_counter}",
        "name": f"Badge User {_counter}",
        "password": "Password123",
        "role": UserRoleChoices.ADMIN,
        "is_active": True,
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


class ActionItemBadgeAcceptTests(TestCase):
    def setUp(self):
        self.owner = _make_user()
        self.delegate = _make_user(name="Delegate")
        self.project = Project.objects.create(name="P", code="P-1")
        self.meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-accept-1",
            title="Standup",
            project=self.project,
            recorded_by=self.owner,
        )
        self.meeting_ct = ContentType.objects.get_for_model(self.meeting)

    def _badge(self, **overrides):
        defaults = {
            "badge_type": "warning",
            "description": "Do the thing",
            "rule_key": "fireflies_action_item",
            "content_type": self.meeting_ct,
            "object_id": self.meeting.pk,
            "owner": self.owner,
            "source": "fireflies",
            "source_meeting": self.meeting,
            "title": "Design logo",
            "action_status": "pending",
        }
        defaults.update(overrides)
        return ActionItemBadge.objects.create(**defaults)

    def test_accept_carries_extracted_fields(self):
        badge = self._badge(
            extracted_estimated_hours=Decimal("5.5"),
            extracted_task_type=TaskTypeChoices.DESIGN,
            extracted_deadline=date(2026, 10, 1),
            action_type=ActionTypeChoices.TASK_CREATION,
        )
        task = badge.accept(creator=self.owner)
        task.refresh_from_db()
        self.assertEqual(task.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(task.estimated_hours, Decimal("5.5"))
        self.assertIsNotNone(task.due_at)

    def test_revision_linked_task_creates_child(self):
        parent = Task.objects.create(
            project=self.project,
            name="Parent design",
            assignee=self.owner,
            task_type=TaskTypeChoices.DESIGN,
            estimated_hours=Decimal("8"),
        )
        badge = self._badge(
            action_type=ActionTypeChoices.REVISION_REQUEST,
            linked_task=parent,
            title="Revision: tweak logo",
        )
        child = badge.accept()
        child.refresh_from_db()
        self.assertEqual(child.parent_id, parent.pk)
        self.assertEqual(child.complexity, TaskComplexityChoices.SIMPLE)
        self.assertEqual(child.estimated_hours, Decimal("1.0"))

    def test_delegate_assigns_user_and_fields(self):
        badge = self._badge(
            extracted_task_type=TaskTypeChoices.PRODUCTION,
            extracted_estimated_hours=Decimal("3"),
        )
        task = badge.delegate(self.delegate)
        self.assertEqual(task.assignee_id, self.delegate.pk)
        self.assertEqual(task.task_type, TaskTypeChoices.PRODUCTION)
        self.assertEqual(task.estimated_hours, Decimal("3"))
