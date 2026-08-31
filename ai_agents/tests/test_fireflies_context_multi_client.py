"""
Multi-client meeting grouping tests (spec §6.2).
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.services.fireflies_context_injection_service import (
    FirefliesContextInjectionService,
)
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from client.models import ClientProfile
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


class FirefliesContextMultiClientTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_mc_{uid}@example.com",
            username=f"staff_mc_{uid}",
            name="Michael Barnes",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.hbs_client = User.objects.create_user(
            email=f"hbs_{uid}@corp.com",
            username=f"hbs_{uid}",
            name="Hattie B's Corporate",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.msb_client = User.objects.create_user(
            email=f"msb_{uid}@corp.com",
            username=f"msb_{uid}",
            name="MSB Corporate",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.hbs_profile = ClientProfile.objects.create(
            user=self.hbs_client,
            company_name="Hattie B's Corporate",
            email=self.hbs_client.email,
        )
        self.msb_profile = ClientProfile.objects.create(
            user=self.msb_client,
            company_name="MSB Wine Bar",
            email=self.msb_client.email,
        )
        self.hbs_project = Project.objects.create(
            name="HBs Restock Q4",
            code=f"H{uid}",
            client=self.hbs_client,
            created_by=self.staff,
        )
        self.msb_project = Project.objects.create(
            name="MSB Q4 Engagement",
            code=f"M{uid}",
            client=self.msb_client,
            created_by=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-multi-{uid}",
            title="Michael multi-client strategy call",
            transcript_text="Nashville stores and MSB wine bar",
            ingestion_source="webhook",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.hbs_project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "mc-1",
                    "statement": "Nashville store performance update",
                    "speaker": "Michael",
                    "action_type": "information",
                    "reference_text": "Nashville stores",
                    "client_name_hint": "Hattie B's",
                },
                {
                    "item_id": "mc-2",
                    "statement": "MSB wine bar inventory reserve decision",
                    "speaker": "Michael",
                    "action_type": "scope_change",
                    "reference_text": "wine bar inventory",
                    "client_name_hint": "MSB",
                },
            ],
        )

    def test_client_scope_assigned_per_item(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        scopes = {
            item["item_id"]: item.get("client_scope", {})
            for item in self.injection.extracted_items
        }
        self.assertIn("Hattie", scopes["mc-1"]["client_label"])
        self.assertIn("MSB", scopes["mc-2"]["client_label"])

    def test_detail_includes_client_groups(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        detail = FirefliesContextInjectionService.get_detail(self.injection.id)
        client_groups = detail.get("client_groups") or []
        self.assertGreaterEqual(len(client_groups), 2)
        labels = {g["client_label"] for g in client_groups}
        self.assertTrue(any("Hattie" in label for label in labels))
        self.assertTrue(any("MSB" in label for label in labels))

    def test_single_client_meeting_has_no_client_groups(self):
        single = FirefliesContextInjection.objects.create(
            meeting=self.injection.meeting,
            content_type=self.injection.content_type,
            object_id=self.msb_project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "single-1",
                    "statement": "MSB only item",
                    "action_type": "information",
                    "reference_text": "wine bar",
                    "client_name_hint": "MSB",
                },
            ],
        )
        FirefliesContextMatchingService.enrich_injection_items(single)
        detail = FirefliesContextInjectionService.get_detail(single.id)
        self.assertEqual(detail.get("client_groups"), [])
