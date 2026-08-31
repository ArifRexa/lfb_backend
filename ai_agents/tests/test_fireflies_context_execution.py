"""
Tests for Fireflies context execution service (Phase 2).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_execution -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.models import Badge, BadgeType
from ai_agents.services.fireflies_context_execution import FirefliesContextExecutionService
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from project.constants import TaskStatusChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextExecutionTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_exec_{uid}@example.com",
            username=f"staff_exec_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="Exec Project",
            code=f"P{uid}",
            created_by=self.staff,
        )
        self.task = Task.objects.create(
            project=self.project,
            name="Signage Design",
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        task_ct = ContentType.objects.get_for_model(Task)
        self.badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            description="PO follow-up",
            rule_key="test_exec_badge",
            content_type=task_ct,
            object_id=self.task.id,
            owner=self.staff,
        )
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-exec-{uid}",
            title="Exec Meeting",
            transcript_text="signage is good to go",
            ingestion_source="link_attach",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "item-exec-1",
                    "statement": "Signage is good to go",
                    "speaker": "Client",
                    "timestamp": "5:00",
                    "action_type": "status_change",
                    "routing_group": "sibling",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "task",
                        "object_id": self.task.id,
                        "display_name": "Signage Design",
                        "confidence": 0.8,
                        "confidence_tier": "high",
                    },
                    "match_candidates": [
                        {
                            "app_label": "project",
                            "content_type": "task",
                            "object_id": self.task.id,
                            "display_name": "Signage Design",
                            "confidence": 0.8,
                            "confidence_tier": "high",
                        },
                    ],
                    "proposed_actions": [
                        {
                            "action_key": "mark_task_completed",
                            "label": "Mark completed",
                            "is_default": True,
                        },
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
            ],
        )

    def test_apply_marks_task_completed(self):
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-exec-1",
                    "action_key": "mark_task_completed",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "task",
                        "object_id": self.task.id,
                    },
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatusChoices.COMPLETED)
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.CONFIRMED)

    def test_skip_all_sets_skipped_status(self):
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {"item_id": "item-exec-1", "action_key": "skip"},
            ],
        )
        self.assertEqual(result["skipped_count"], 1)
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.SKIPPED)
