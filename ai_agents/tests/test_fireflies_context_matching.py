"""
Tests for Fireflies context matching engine (Phase 2).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_matching -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_matching import (
    FirefliesContextMatchingService,
    entity_type_label_for,
)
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


class FirefliesContextMatchingTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_match_{uid}@example.com",
            username=f"staff_match_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="HBs Restock Q4",
            code=f"P{uid}",
            created_by=self.staff,
        )
        self.charcoal_hoodie = Task.objects.create(
            project=self.project,
            name="Charcoal Hoodie",
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        self.charcoal_tee = Task.objects.create(
            project=self.project,
            name="Charcoal Nashville Tee",
            status=TaskStatusChoices.IN_PROGRESS,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-match-{uid}",
            title="Restock review",
            transcript_text="discussion about charcoal",
            ingestion_source="webhook",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "item-1",
                    "statement": "Pull the charcoal from the lineup",
                    "speaker": "Nicky",
                    "timestamp": "14:22",
                    "action_type": "scope_change",
                    "reference_text": "charcoal hoodie",
                    "extraction_confidence": 0.85,
                },
            ],
        )

    def test_matching_enriches_candidates_and_routing(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        item = self.injection.extracted_items[0]
        self.assertIn("match_candidates", item)
        self.assertTrue(len(item["match_candidates"]) >= 1)
        self.assertIn(item["routing_group"], ("current_target", "sibling", "unmatched"))
        top = item.get("matched_object")
        if top:
            self.assertGreaterEqual(top["confidence"], 0.0)

    def test_match_candidates_include_entity_type_label(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        item = self.injection.extracted_items[0]
        for candidate in item["match_candidates"]:
            self.assertEqual(
                candidate["entity_type_label"],
                entity_type_label_for(
                    candidate["app_label"],
                    candidate["content_type"],
                ),
            )
        matched = item.get("matched_object")
        if matched:
            self.assertIn("entity_type_label", matched)
            self.assertEqual(
                matched["entity_type_label"],
                entity_type_label_for(matched["app_label"], matched["content_type"]),
            )

    def test_action_proposals_include_skip(self):
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()
        actions = self.injection.extracted_items[0]["proposed_actions"]
        keys = {a["action_key"] for a in actions}
        self.assertIn("skip", keys)
        self.assertGreaterEqual(len(actions), 2)
