# integration/tests/test_email_digest.py
"""
Tests for EmailDigestService and the updated process_email_with_ai_task pipeline.

Run:
    MEILI_MASTER_KEY=test uv run python manage.py test integration.tests.test_email_digest -v2
"""
import os
os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from integration.services.email_digest import (
    EmailDigestService,
    EmailDigestOutput,
    DigestResult,
    ACTION_TYPE_CHOICES,
)


class EmailDigestServiceTests(SimpleTestCase):
    """Unit tests for EmailDigestService.digest()."""

    def setUp(self):
        self.base_kwargs = {
            "subject": "Logo update needed",
            "body": "Hi team, we need to update the logo colors to match our new brand guidelines.",
            "sender": "john@client.com",
            "project_name": "Brand Refresh",
            "project_type": "design",
            "existing_tasks": [
                {"id": 10, "name": "Design new logo", "status": "in_progress"},
                {"id": 11, "name": "Update website header", "status": "pending"},
            ],
        }

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_returns_correct_result_for_task_update(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Client requests logo color update to match new brand guidelines.",
            action_type="task_updated",
            related_task_ids=[10],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertIsInstance(result, DigestResult)
        self.assertEqual(result.action_type, "task_updated")
        self.assertEqual(result.related_task_ids, [10])
        self.assertIn("logo", result.ai_summary.lower())

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_returns_correct_result_for_new_task(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Client requests business card design — new deliverable.",
            action_type="task_created",
            related_task_ids=[],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        kwargs = {**self.base_kwargs, "subject": "Need business cards", "body": "Can you design business cards too?"}
        result = EmailDigestService.digest(**kwargs)

        self.assertEqual(result.action_type, "task_created")
        self.assertEqual(result.related_task_ids, [])

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_returns_informational_for_fyi(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Client confirms receipt of latest proofs.",
            action_type="informational",
            related_task_ids=[10],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.action_type, "informational")

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_filters_invalid_task_ids(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Summary.",
            action_type="task_updated",
            related_task_ids=[10, 999, 9999],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.related_task_ids, [10])

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_sanitizes_invalid_action_type(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Summary.",
            action_type="garbage_value",
            related_task_ids=[],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.action_type, "no_action")

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_truncates_long_body(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Summary.", action_type="informational", related_task_ids=[],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        long_body = "x" * 10000
        EmailDigestService.digest(**{**self.base_kwargs, "body": long_body})

        call_args = mock_structured.invoke.call_args[0][0]
        human_msg_content = call_args[1].content
        self.assertLessEqual(len(human_msg_content), 4000)

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_handles_llm_failure_gracefully(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.side_effect = Exception("LLM timeout")
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.ai_summary, "")
        self.assertEqual(result.action_type, "no_action")
        self.assertEqual(result.related_task_ids, [])

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_handles_empty_existing_tasks(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="New request from client.", action_type="task_created", related_task_ids=[],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**{**self.base_kwargs, "existing_tasks": []})

        self.assertEqual(result.action_type, "task_created")
