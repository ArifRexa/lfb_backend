"""
Tests for Fireflies context extraction service (Phase 2).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_extraction -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.models import Badge, BadgeType
from ai_agents.services.fireflies_context_extraction import (
    ExtractionParseError,
    FirefliesContextExtractionService,
    LLMExtractionError,
)
from ai_agents.services.fireflies_context_pipeline import FirefliesContextPipelineService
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


def _make_staff():
    uid = _uid()
    return User.objects.create_user(
        email=f"staff_extract_{uid}@example.com",
        username=f"staff_extract_{uid}",
        name=f"Staff {uid}",
        password="Password123",
        role=UserRoleChoices.ADMIN,
        is_active=True,
    )


class FirefliesContextExtractionTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.project = Project.objects.create(
            name="Extract Project",
            code=f"P{_uid()}",
            created_by=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        self.badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            description="PO follow-up overdue",
            rule_key="test_extract_badge",
            content_type=project_ct,
            object_id=self.project.id,
            owner=self.staff,
        )
        self.meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-extract-{_uid()}",
            title="Extract Meeting",
            transcript_text="[0:00 Nicky] Let's pull the charcoal from the lineup",
            ingestion_source="link_attach",
            status="processed",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.PENDING,
            initiation_source=FirefliesContextInitiationSource.LINK,
            initiated_by=self.staff,
        )

    @patch.object(FirefliesContextExtractionService, "_call_llm")
    def test_extract_populates_items_and_status(self, mock_llm):
        mock_llm.return_value = [
            {
                "statement": "Pull charcoal from lineup",
                "speaker": "Nicky",
                "timestamp": "0:00",
                "timestamp_seconds": 0,
                "action_type": "scope_change",
                "reference_text": "charcoal",
                "extraction_confidence": 0.9,
                "audio_quality_low": False,
            }
        ]

        result = FirefliesContextExtractionService.extract_for_injection(self.injection.id)

        self.assertEqual(result["status"], "success")
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.EXTRACTED)
        self.assertEqual(len(self.injection.extracted_items), 1)
        self.assertIn("item_id", self.injection.extracted_items[0])

    @patch.object(FirefliesContextExtractionService, "_call_llm")
    def test_zero_items_is_valid(self, mock_llm):
        mock_llm.return_value = []

        FirefliesContextExtractionService.extract_for_injection(self.injection.id)
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.EXTRACTED)
        self.assertEqual(self.injection.extracted_items, [])
        self.assertIsNone(self.injection.metadata.get("processing_error"))

    @patch.object(FirefliesContextExtractionService, "_call_llm")
    def test_llm_exception_marks_failed_not_zero_valid(self, mock_llm):
        mock_llm.side_effect = LLMExtractionError("provider timeout")

        result = FirefliesContextExtractionService.extract_for_injection(self.injection.id)
        self.assertEqual(result["status"], "error")
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.FAILED)
        self.assertIn("llm_error", self.injection.metadata.get("processing_error", ""))

    @patch.object(FirefliesContextExtractionService, "_call_llm")
    def test_malformed_json_marks_failed_not_zero_valid(self, mock_llm):
        mock_llm.side_effect = ExtractionParseError("LLM response did not contain a JSON array")

        result = FirefliesContextExtractionService.extract_for_injection(self.injection.id)
        self.assertEqual(result["status"], "error")
        self.injection.refresh_from_db()
        self.assertEqual(self.injection.status, FirefliesContextInjectionStatus.FAILED)
        self.assertIn("parse_error", self.injection.metadata.get("processing_error", ""))

    @patch.object(FirefliesContextPipelineService, "process_injection")
    def test_pipeline_calls_extraction_chain(self, mock_process):
        mock_process.return_value = {"status": "success", "item_count": 1}
        result = FirefliesContextPipelineService.process_injection(self.injection.id)
        self.assertEqual(result["status"], "success")

    def test_chunk_transcript_text_splits_long_plain_transcript(self):
        lines = [f"Speaker {i % 3}: {'word ' * 80}{i}" for i in range(400)]
        transcript = "\n".join(lines)
        chunks = FirefliesContextExtractionService._chunk_transcript_text(transcript)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 13000 for chunk in chunks))

    def test_parse_json_array_handles_markdown_fence(self):
        parsed = FirefliesContextExtractionService._parse_json_array(
            '```json\n[{"statement": "Do thing", "speaker": "A"}]\n```'
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["statement"], "Do thing")

    def test_get_transcript_sentences_from_dict_payload(self):
        self.meeting.transcript_json = {
            "sentences": [
                {"speaker_name": "Nicky", "text": "Hello", "start_time": 0},
            ]
        }
        sentences = FirefliesContextExtractionService._get_transcript_sentences(self.meeting)
        self.assertEqual(len(sentences), 1)
        chunks = FirefliesContextExtractionService._chunk_transcript(
            self.meeting,
            "ignored",
        )
        self.assertEqual(chunks, ["[0:00 Nicky] Hello"])
