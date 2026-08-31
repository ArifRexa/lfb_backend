"""
API contract tests — verify FE-required endpoints and response shapes.
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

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


class FirefliesContextAPIContractTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_contract_{uid}@example.com",
            username=f"staff_contract_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"client_contract_{uid}@corp.com",
            username=f"client_contract_{uid}",
            name="Client",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.api = APIClient()
        self.api.force_authenticate(user=self.staff)
        self.project = Project.objects.create(
            name="Contract Project",
            code=f"C{uid}",
            created_by=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-contract-{uid}",
            title="Contract Meeting",
            transcript_text="test",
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
                    "item_id": "contract-1",
                    "statement": "Test",
                    "routing_group": "current_target",
                    "proposed_actions": [
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
            ],
            metadata={"retain_for_context": True, "library_search_text": "Test"},
        )

    def test_client_role_forbidden(self):
        client_api = APIClient()
        client_api.force_authenticate(user=self.client_user)
        url = reverse("ai_agents:fireflies-context-injections-list")
        resp = client_api.get(url)
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_injection_detail_contract(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-detail",
            kwargs={"injection_id": self.injection.id},
        )
        resp = self.api.get(url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("grouped_items", resp.data)
        self.assertIn("client_groups", resp.data)
        self.assertIn("scope", resp.data)
        self.assertIn("retain_for_context", resp.data)

    def test_library_list_contract(self):
        url = reverse("ai_agents:fireflies-context-library-list")
        resp = self.api.get(url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("entries", resp.data)
        self.assertIn("total", resp.data)

    def test_library_search_with_query(self):
        url = reverse("ai_agents:fireflies-context-library-search")
        resp = self.api.get(url, {"q": "Test"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn("query", resp.data)

    def test_library_search_requires_q(self):
        url = reverse("ai_agents:fireflies-context-library-search")
        resp = self.api.get(url)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_retain_patch_contract(self):
        url = reverse(
            "ai_agents:fireflies-context-injection-retain",
            kwargs={"injection_id": self.injection.id},
        )
        resp = self.api.patch(url, {"retain_for_context": False}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data["retain_for_context"])
