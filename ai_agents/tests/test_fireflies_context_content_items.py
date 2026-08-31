"""
Story 4 — content item approve/reject flow tests.
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_execution import FirefliesContextExecutionService
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
)
from project.models import Project
from social.constants import (
    ConceptStatusChoices,
    ContentStatusChoices,
    FormatChoices,
    PlatformChoices,
)
from social.models import Concept, ContentItem
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextContentItemTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_content_{uid}@example.com",
            username=f"staff_content_{uid}",
            name="Will",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"hbs_social_{uid}@corp.com",
            username=f"hbs_social_{uid}",
            name="HBs Social",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="HBs Social",
            code=f"S{uid}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.approve_concept = Concept.objects.create(
            client=self.client_user,
            title="Hot Chicken Reel",
            description="Reel content",
            direction="hot chicken",
            format=FormatChoices.REEL,
            platforms=[PlatformChoices.IG_REEL],
            status=ConceptStatusChoices.SENT,
            proposed_by=self.staff,
        )
        self.reject_concept = Concept.objects.create(
            client=self.client_user,
            title="Parking Lot Vibes",
            description="Parking lot post",
            direction="parking lot",
            format=FormatChoices.REEL,
            platforms=[PlatformChoices.IG_REEL],
            status=ConceptStatusChoices.SENT,
            proposed_by=self.staff,
        )
        self.approve_item = ContentItem.objects.create(
            client=self.client_user,
            concept=self.approve_concept,
            title="Hot Chicken Reel",
            platform=PlatformChoices.IG_REEL,
            scheduled_at=timezone.now(),
            owner=self.staff,
            status=ContentStatusChoices.IN_PRODUCTION,
        )
        self.reject_item = ContentItem.objects.create(
            client=self.client_user,
            concept=self.reject_concept,
            title="Parking Lot Vibes",
            platform=PlatformChoices.IG_REEL,
            scheduled_at=timezone.now(),
            owner=self.staff,
            status=ContentStatusChoices.IN_PRODUCTION,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-social-{uid}",
            title="HBs creative review",
            transcript_text="hot chicken reel approved, parking lot killed",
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
                    "item_id": "ci-approve",
                    "statement": "Hot chicken reel is perfect",
                    "speaker": "Jared",
                    "timestamp": "3:15",
                    "action_type": "approval",
                    "reference_text": "Hot Chicken Reel",
                },
                {
                    "item_id": "ci-reject",
                    "statement": "Kill the parking lot one",
                    "speaker": "Jared",
                    "timestamp": "12:30",
                    "action_type": "rejection",
                    "reference_text": "Parking Lot Vibes",
                },
            ],
        )

    def test_matching_finds_social_content_items(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        by_ref = {
            item["reference_text"]: item.get("matched_object")
            for item in self.injection.extracted_items
        }
        self.assertEqual(by_ref["Hot Chicken Reel"]["app_label"], "social")
        self.assertEqual(by_ref["Parking Lot Vibes"]["app_label"], "social")

    def test_approve_content_item_flow(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        item = next(
            i for i in self.injection.extracted_items if i["item_id"] == "ci-approve"
        )
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "approve_content_item",
                    "matched_object": item["matched_object"],
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.approve_item.refresh_from_db()
        self.assertEqual(
            self.approve_item.status,
            ContentStatusChoices.READY_TO_DEPLOY,
        )

    def test_reject_content_item_flow(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        item = next(
            i for i in self.injection.extracted_items if i["item_id"] == "ci-reject"
        )
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "reject_content_item",
                    "matched_object": item["matched_object"],
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.reject_concept.refresh_from_db()
        self.assertEqual(self.reject_concept.status, ConceptStatusChoices.REJECTED)
