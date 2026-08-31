"""
API tests for Fireflies context Phase 2 endpoints.

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_api_phase2 -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextPhase2APITests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_api2_{uid}@example.com",
            username=f"staff_api2_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="API Project",
            code=f"P{uid}",
            created_by=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        self.meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-api2-{uid}",
            title="API Meeting",
            transcript_text="test transcript",
            ingestion_source="markdown_upload",
            participants=[],
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.MARKDOWN,
            extracted_items=[
                {
                    "item_id": "api-item-1",
                    "statement": "Test item",
                    "action_type": "information",
                    "routing_group": "current_target",
                    "proposed_actions": [
                        {"action_key": "add_to_project_notes", "label": "Add note", "is_default": True},
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
            ],
        )
        self.api = APIClient()
        self.api.force_authenticate(user=self.staff)

    def test_list_injections(self):
        url = reverse("ai_agents:fireflies-context-injections-list")
        response = self.api.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(response.data["total"], 1)
        self.assertIn("status_counts", response.data)

    def test_injection_detail(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-detail",
            kwargs={"injection_id": self.injection.id},
        )
        response = self.api.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["injection_id"], self.injection.id)
        self.assertIn("grouped_items", response.data)
        self.assertIn("client_groups", response.data)
        self.assertTrue(response.data["scope"]["needs_scope"])

    def test_update_scope(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-scope",
            kwargs={"injection_id": self.injection.id},
        )
        response = self.api.patch(
            url,
            {
                "project_id": self.project.id,
                "attendee_names": ["Nicky Hobson", "Jana Misener"],
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["scope"]["needs_scope"])

    @patch("integration.tasks.extract_fireflies_context_injection_task.delay")
    def test_extract_endpoint_queues_task(self, mock_task):
        url = reverse(
            "ai_agents:fireflies-context-injection-extract",
            kwargs={"injection_id": self.injection.id},
        )
        response = self.api.post(url)
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        mock_task.assert_called_once_with(self.injection.id)

    def test_apply_endpoint(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-apply",
            kwargs={"injection_id": self.injection.id},
        )
        response = self.api.post(
            url,
            {
                "items": [{"item_id": "api-item-1", "action_key": "skip"}],
                "retain_for_context": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["apply_result"]["skipped_count"], 1)
        self.injection.refresh_from_db()
        self.assertTrue(self.injection.metadata.get("retain_for_context"))

    def test_rematch_endpoint(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-rematch",
            kwargs={"injection_id": self.injection.id},
        )
        response = self.api.post(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("grouped_items", response.data)
        self.assertIn("client_groups", response.data)
