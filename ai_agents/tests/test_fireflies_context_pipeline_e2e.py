"""
Full pipeline E2E — realistic transcript data through match → apply.

LLM extraction is mocked with fixture-quality structured output; matching,
action proposals, and execution run without mocks.
"""

import json
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.services.fireflies_context_actions import FirefliesContextActionProposalService
from ai_agents.services.fireflies_context_execution import FirefliesContextExecutionService
from ai_agents.services.fireflies_context_extraction import FirefliesContextExtractionService
from ai_agents.services.fireflies_context_matching import FirefliesContextMatchingService
from ai_agents.services.fireflies_context_pipeline import FirefliesContextPipelineService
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

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "fireflies_context"

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextPipelineE2ETests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_pipe_{uid}@example.com",
            username=f"staff_pipe_{uid}",
            name="Caroline",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="Event Project",
            code=f"E{uid}",
            created_by=self.staff,
        )
        self.signage_task = Task.objects.create(
            project=self.project,
            name="Signage Design",
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        Task.objects.create(
            project=self.project,
            name="Charcoal Hoodie",
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-pipe-{uid}",
            title="Status call",
            transcript_text="Signage is good to go",
            ingestion_source="link_attach",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.PENDING,
            initiation_source=FirefliesContextInitiationSource.LINK,
        )

    def test_full_pipeline_extract_match_propose(self):
        with open(FIXTURES_DIR / "hbs_restock.json", encoding="utf-8") as fh:
            fixture = json.load(fh)
        with patch.object(
            FirefliesContextExtractionService,
            "_call_llm",
            return_value=fixture["extraction_items"],
        ):
            result = FirefliesContextPipelineService.process_injection(self.injection.id)
        self.assertEqual(result["status"], "success")
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.EXTRACTED)
        self.assertGreater(len(self.injection.extracted_items), 0)
        item = self.injection.extracted_items[0]
        self.assertIn("proposed_actions", item)
        self.assertIn("match_candidates", item)

    @patch.object(
        FirefliesContextExtractionService,
        "_call_llm",
        return_value=[
            {
                "statement": "Signage is good to go",
                "speaker": "Client",
                "timestamp": "5:00",
                "action_type": "status_change",
                "reference_text": "Signage Design",
                "extraction_confidence": 0.9,
            },
        ],
    )
    def test_pipeline_through_apply_updates_task(self, _mock_llm):
        extract_result = FirefliesContextExtractionService.extract_for_injection(
            self.injection.id,
        )
        self.assertEqual(extract_result["status"], "success")
        self.injection.refresh_from_db()
        FirefliesContextMatchingService.enrich_injection_items(self.injection)
        self.injection.refresh_from_db()
        FirefliesContextActionProposalService.enrich_proposed_actions(self.injection)
        self.injection.refresh_from_db()

        item = self.injection.extracted_items[0]
        matched = item.get("matched_object")
        self.assertIsNotNone(matched)

        apply_result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "mark_task_completed",
                    "matched_object": matched,
                },
            ],
            retain_for_context=True,
        )
        self.assertEqual(apply_result["applied_count"], 1)
        self.signage_task.refresh_from_db()
        self.assertEqual(self.signage_task.status, TaskStatusChoices.COMPLETED)
        self.injection.refresh_from_db()
        self.assertTrue(self.injection.metadata.get("retain_for_context"))
        self.assertTrue(self.injection.metadata.get("library_search_text"))
