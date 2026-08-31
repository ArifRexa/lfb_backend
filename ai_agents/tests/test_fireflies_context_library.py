"""
Context Library list/search/retain tests.
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from ai_agents.services.fireflies_context_library import FirefliesContextLibraryService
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


class FirefliesContextLibraryTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_lib_{uid}@example.com",
            username=f"staff_lib_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_api = APIClient()
        self.client_api.force_authenticate(user=self.staff)
        self.project = Project.objects.create(
            name="HBs Restock Q4",
            code=f"L{uid}",
            created_by=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-lib-{uid}",
            title="Hattie B's Q3 planning",
            transcript_text="Nicky prefers muted colourways for Nashville stores",
            ingestion_source="markdown_upload",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.CONFIRMED,
            initiation_source=FirefliesContextInitiationSource.MARKDOWN,
            metadata={
                "retain_for_context": True,
                "library_search_text": "Nicky muted colourways Nashville stores",
                "scope": {"project_id": self.project.id},
            },
            extracted_items=[
                {
                    "item_id": "lib-1",
                    "statement": "Nicky prefers muted colourways",
                },
            ],
        )

    def test_list_retained_entries(self):
        payload = FirefliesContextLibraryService.list_retained(limit=10, offset=0)
        self.assertGreaterEqual(payload["total"], 1)
        self.assertTrue(
            any(e["injection_id"] == self.injection.id for e in payload["entries"]),
        )

    def test_search_retained_by_keyword(self):
        payload = FirefliesContextLibraryService.search(
            query="colourways",
            limit=10,
            offset=0,
        )
        self.assertGreaterEqual(payload["total"], 1)
        self.assertIn("colourways", payload["entries"][0]["summary_snippet"].lower())

    def test_retain_api(self):
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-lib-off-{_uid()}",
            title="Temporary meeting",
            transcript_text="temporary",
            ingestion_source="link_attach",
        )
        project_ct = ContentType.objects.get_for_model(Project)
        injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            metadata={},
        )
        url = reverse(
            "ai_agents:fireflies-context-injection-retain",
            kwargs={"injection_id": injection.id},
        )
        resp = self.client_api.patch(url, {"retain_for_context": True}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data["retain_for_context"])
        injection.refresh_from_db()
        self.assertTrue(injection.metadata.get("retain_for_context"))
        self.assertTrue(injection.metadata.get("library_search_text"))

    def test_library_search_api(self):
        url = reverse("ai_agents:fireflies-context-library-search")
        resp = self.client_api.get(url, {"q": "Nashville"})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(resp.data["total"], 1)
