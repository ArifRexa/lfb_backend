# ai_agents/tests/test_search_project_emails.py
"""
Tests for SearchProjectEmailsTool.

Run:
    MEILI_MASTER_KEY=test python manage.py test ai_agents.tests.test_search_project_emails -v2
"""
import os
os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import MagicMock, patch
from django.test import TestCase
from django.utils import timezone

from integration.models import GmailEmail
from integration.models.gmail import GmailAccount
from project.models import Project
from user.models import User
from user.constants import UserRoleChoices

from ai_agents.tools.email_tools import SearchProjectEmailsTool


_counter = [0]


def _unique(prefix=""):
    _counter[0] += 1
    return f"{prefix}{_counter[0]}"


def _make_owner(name="Owner"):
    return User.objects.create_user(
        email=f"owner_{_unique()}@example.com",
        username=f"owner_{_unique()}",
        name=name,
        password="Password123",
        role=UserRoleChoices.OWNER,
    )


def _make_gmail_account(owner=None):
    if owner is None:
        owner = _make_owner()
    return GmailAccount.objects.create(
        user=owner,
        email_address=f"sync_{_unique()}@example.com",
        access_token="dummy-access-token",
        refresh_token="dummy-refresh-token",
        token_expiry=timezone.now() + timezone.timedelta(hours=1),
        is_active=True,
    )


def _make_project(name="Test Project", owner=None):
    if owner is None:
        owner = _make_owner()
    return Project.objects.create(name=name, created_by=owner)


def _make_email(project, subject="Test Email", body_text="email body content",
                sender_email="sender@example.com", sender_name="Sender Name",
                is_outbound=False, action_type="informational",
                routing_status="auto_routed", ai_summary="Summary text",
                gmail_account=None):
    if gmail_account is None:
        gmail_account = _make_gmail_account()
    uid = _unique("msg")
    return GmailEmail.objects.create(
        project=project,
        subject=subject,
        body_text=body_text,
        sender_email=sender_email,
        sender_name=sender_name,
        is_outbound=is_outbound,
        action_type=action_type,
        routing_status=routing_status,
        ai_summary=ai_summary,
        received_at=timezone.now(),
        gmail_account=gmail_account,
        message_id=f"msg-{uid}",
        thread_id=f"thread-{uid}",
        is_active=True,
    )


class SearchProjectEmailsToolBasicTest(TestCase):
    """Test 1: basic search with query and project_id returns enriched results."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()
        self.project = _make_project("Alpha Project")
        self.email = _make_email(
            project=self.project,
            subject="Logo revision needed",
            body_text="Please review the new logo design and provide feedback.",
            sender_email="client@example.com",
            sender_name="Jane Client",
            action_type="actionable",
            routing_status="auto_routed",
            ai_summary="Client needs logo revision feedback.",
        )

    @patch("integration.search.search_emails")
    def test_basic_search_with_query_and_project(self, mock_search_emails):
        """Searching with text query + project_id returns enriched result list."""
        mock_search_emails.return_value = {
            "hits": [
                {
                    "id": self.email.id,
                    "subject": self.email.subject,
                    "sender_email": self.email.sender_email,
                    "sender_name": self.email.sender_name,
                    "received_at": self.email.received_at.isoformat(),
                    "has_attachments": False,
                    "body_text": self.email.body_text,
                }
            ],
            "estimatedTotalHits": 1,
        }

        result = self.tool._run(project_id=self.project.id, query="logo revision")

        # Meilisearch was called
        mock_search_emails.assert_called_once()
        call_kwargs = mock_search_emails.call_args
        self.assertIn(str(self.project.id), str(call_kwargs))

        # Result structure
        self.assertNotIn("error", result)
        self.assertIn("emails", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(result["emails"]), 1)

        email_obj = result["emails"][0]
        self.assertEqual(email_obj["email_id"], self.email.id)
        self.assertEqual(email_obj["subject"], self.email.subject)
        self.assertEqual(email_obj["sender_email"], self.email.sender_email)
        self.assertIn("ai_summary", email_obj)
        self.assertIn("action_type", email_obj)
        self.assertIn("routing_status", email_obj)
        self.assertIn("direction", email_obj)
        self.assertIn("badges", email_obj)
        self.assertIn("linked_task_ids", email_obj)
        self.assertEqual(email_obj["direction"], "inbound")
        self.assertEqual(email_obj["ai_summary"], self.email.ai_summary)
        self.assertEqual(email_obj["action_type"], self.email.action_type)


class SearchProjectEmailsToolNotFoundTest(TestCase):
    """Test 2: non-existent project returns error without calling Meilisearch."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()

    @patch("integration.search.search_emails")
    def test_project_not_found_returns_error(self, mock_search_emails):
        """Non-existent project returns an error dict; Meilisearch is never called."""
        result = self.tool._run(project_id=999999, query="anything")

        self.assertIn("error", result)
        self.assertIn("999999", str(result["error"]))
        mock_search_emails.assert_not_called()


class SearchProjectEmailsToolEmptyResultsTest(TestCase):
    """Test 3: empty search returns zero-hit response."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()
        self.project = _make_project("Empty Project")

    @patch("integration.search.search_emails")
    def test_empty_results(self, mock_search_emails):
        """Empty Meilisearch results return a well-formed zero-hit response."""
        mock_search_emails.return_value = {
            "hits": [],
            "estimatedTotalHits": 0,
        }

        result = self.tool._run(project_id=self.project.id, query="nonexistent term")

        self.assertNotIn("error", result)
        self.assertIn("emails", result)
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["emails"], [])
