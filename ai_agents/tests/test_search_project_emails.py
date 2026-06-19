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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_hit(email_obj):
    """Build a minimal Meilisearch-style hit dict from a GmailEmail instance."""
    return {
        "id": email_obj.id,
        "subject": email_obj.subject,
        "sender_email": email_obj.sender_email,
        "sender_name": email_obj.sender_name,
        "received_at": email_obj.received_at.isoformat(),
        "has_attachments": False,
        "body_text": email_obj.body_text,
    }


def _make_badge(email_obj, owner, action_status="pending", created_task=None):
    """Create an ActionItemBadge linked to the given email."""
    from ai_agents.models import ActionItemBadge, BadgeType
    from django.contrib.contenttypes.models import ContentType

    ct = ContentType.objects.get_for_model(owner.__class__)
    return ActionItemBadge.objects.create(
        source="email",
        source_email=email_obj,
        title="Review action",
        action_status=action_status,
        content_type=ct,
        object_id=owner.id,
        badge_type=BadgeType.INFO,
        description="Test badge description",
        rule_key="test_rule",
        owner=owner,
        created_task=created_task,
    )


# ---------------------------------------------------------------------------
# Task 3: Post-filter tests
# ---------------------------------------------------------------------------

class SearchProjectEmailsToolFilterTest(TestCase):
    """Tests for post-filter logic: direction, action_type, date range."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()
        self.owner = _make_owner("Filter Owner")
        self.project = _make_project("Filter Project", owner=self.owner)
        self.gmail_account = _make_gmail_account(owner=self.owner)

    @patch("integration.search.search_emails")
    def test_direction_filter_inbound(self, mock_search_emails):
        """Only inbound emails returned when direction='inbound'."""
        inbound = _make_email(
            self.project, subject="Inbound Email",
            is_outbound=False, gmail_account=self.gmail_account,
        )
        outbound = _make_email(
            self.project, subject="Outbound Email",
            is_outbound=True, gmail_account=self.gmail_account,
        )
        mock_search_emails.return_value = {
            "hits": [_make_hit(inbound), _make_hit(outbound)],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=self.project.id, query="email", direction="inbound")

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], inbound.id)
        self.assertEqual(result["emails"][0]["direction"], "inbound")

    @patch("integration.search.search_emails")
    def test_direction_filter_outbound(self, mock_search_emails):
        """Only outbound emails returned when direction='outbound'."""
        inbound = _make_email(
            self.project, subject="Inbound Email",
            is_outbound=False, gmail_account=self.gmail_account,
        )
        outbound = _make_email(
            self.project, subject="Outbound Email",
            is_outbound=True, gmail_account=self.gmail_account,
        )
        mock_search_emails.return_value = {
            "hits": [_make_hit(inbound), _make_hit(outbound)],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(project_id=self.project.id, query="email", direction="outbound")

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], outbound.id)
        self.assertEqual(result["emails"][0]["direction"], "outbound")

    @patch("integration.search.search_emails")
    def test_action_type_filter(self, mock_search_emails):
        """Only actionable emails returned when action_type='actionable'."""
        actionable = _make_email(
            self.project, subject="Actionable Email",
            action_type="actionable", gmail_account=self.gmail_account,
        )
        informational = _make_email(
            self.project, subject="Informational Email",
            action_type="informational", gmail_account=self.gmail_account,
        )
        mock_search_emails.return_value = {
            "hits": [_make_hit(actionable), _make_hit(informational)],
            "estimatedTotalHits": 2,
        }

        result = self.tool._run(
            project_id=self.project.id, query="email", action_type="actionable"
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], actionable.id)
        self.assertEqual(result["emails"][0]["action_type"], "actionable")

    @patch("integration.search.search_emails")
    def test_date_from_filter(self, mock_search_emails):
        """Emails older than date_from are excluded."""
        old_email = _make_email(
            self.project, subject="Old Email", gmail_account=self.gmail_account,
        )
        # Manually set received_at to the past
        old_email.received_at = timezone.now() - timezone.timedelta(days=30)
        old_email.save(update_fields=["received_at"])

        new_email = _make_email(
            self.project, subject="New Email", gmail_account=self.gmail_account,
        )
        new_email.received_at = timezone.now()
        new_email.save(update_fields=["received_at"])

        mock_search_emails.return_value = {
            "hits": [_make_hit(old_email), _make_hit(new_email)],
            "estimatedTotalHits": 2,
        }

        date_from = (timezone.now() - timezone.timedelta(days=7)).strftime("%Y-%m-%d")
        result = self.tool._run(
            project_id=self.project.id, query="email", date_from=date_from
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], new_email.id)

    @patch("integration.search.search_emails")
    def test_date_to_filter(self, mock_search_emails):
        """Emails newer than date_to are excluded."""
        old_email = _make_email(
            self.project, subject="Old Email", gmail_account=self.gmail_account,
        )
        old_email.received_at = timezone.now() - timezone.timedelta(days=30)
        old_email.save(update_fields=["received_at"])

        new_email = _make_email(
            self.project, subject="New Email", gmail_account=self.gmail_account,
        )
        new_email.received_at = timezone.now()
        new_email.save(update_fields=["received_at"])

        mock_search_emails.return_value = {
            "hits": [_make_hit(old_email), _make_hit(new_email)],
            "estimatedTotalHits": 2,
        }

        date_to = (timezone.now() - timezone.timedelta(days=7)).strftime("%Y-%m-%d")
        result = self.tool._run(
            project_id=self.project.id, query="email", date_to=date_to
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], old_email.id)

    @patch("integration.search.search_emails")
    def test_combined_filters(self, mock_search_emails):
        """Combined direction + action_type + date filter returns only matching email."""
        # Email that matches all filters: inbound, actionable, recent
        match_email = _make_email(
            self.project, subject="Match Email",
            is_outbound=False, action_type="actionable",
            gmail_account=self.gmail_account,
        )
        match_email.received_at = timezone.now()
        match_email.save(update_fields=["received_at"])

        # Wrong direction
        wrong_dir = _make_email(
            self.project, subject="Wrong Direction",
            is_outbound=True, action_type="actionable",
            gmail_account=self.gmail_account,
        )
        wrong_dir.received_at = timezone.now()
        wrong_dir.save(update_fields=["received_at"])

        # Wrong action type
        wrong_type = _make_email(
            self.project, subject="Wrong Type",
            is_outbound=False, action_type="informational",
            gmail_account=self.gmail_account,
        )
        wrong_type.received_at = timezone.now()
        wrong_type.save(update_fields=["received_at"])

        # Too old
        old_email = _make_email(
            self.project, subject="Too Old",
            is_outbound=False, action_type="actionable",
            gmail_account=self.gmail_account,
        )
        old_email.received_at = timezone.now() - timezone.timedelta(days=60)
        old_email.save(update_fields=["received_at"])

        mock_search_emails.return_value = {
            "hits": [
                _make_hit(match_email),
                _make_hit(wrong_dir),
                _make_hit(wrong_type),
                _make_hit(old_email),
            ],
            "estimatedTotalHits": 4,
        }

        date_from = (timezone.now() - timezone.timedelta(days=7)).strftime("%Y-%m-%d")
        result = self.tool._run(
            project_id=self.project.id,
            query="email",
            direction="inbound",
            action_type="actionable",
            date_from=date_from,
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["emails"][0]["email_id"], match_email.id)


# ---------------------------------------------------------------------------
# Task 4: Enrichment and edge case tests
# ---------------------------------------------------------------------------

class SearchProjectEmailsToolEnrichmentTest(TestCase):
    """Tests for badge enrichment and linked task IDs."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()
        self.owner = _make_owner("Enrichment Owner")
        self.project = _make_project("Enrichment Project", owner=self.owner)
        self.gmail_account = _make_gmail_account(owner=self.owner)

    @patch("integration.search.search_emails")
    def test_badge_enrichment(self, mock_search_emails):
        """Badge counts are correctly aggregated by action_status."""
        email_obj = _make_email(
            self.project, subject="Badge Email",
            gmail_account=self.gmail_account,
        )
        _make_badge(email_obj, self.owner, action_status="pending")
        _make_badge(email_obj, self.owner, action_status="accepted")

        mock_search_emails.return_value = {
            "hits": [_make_hit(email_obj)],
            "estimatedTotalHits": 1,
        }

        result = self.tool._run(project_id=self.project.id, query="badge")

        self.assertNotIn("error", result)
        self.assertEqual(len(result["emails"]), 1)
        badges = result["emails"][0]["badges"]
        self.assertEqual(badges["total"], 2)
        self.assertEqual(badges.get("pending"), 1)
        self.assertEqual(badges.get("accepted"), 1)

    @patch("integration.search.search_emails")
    def test_linked_task_ids(self, mock_search_emails):
        """linked_task_ids contains the task ID when a badge has created_task set."""
        from project.models import Task

        email_obj = _make_email(
            self.project, subject="Task Email",
            gmail_account=self.gmail_account,
        )
        task = Task.objects.create(
            name="Test Task",
            project=self.project,
            created_by=self.owner,
        )
        _make_badge(email_obj, self.owner, action_status="accepted", created_task=task)

        mock_search_emails.return_value = {
            "hits": [_make_hit(email_obj)],
            "estimatedTotalHits": 1,
        }

        result = self.tool._run(project_id=self.project.id, query="task")

        self.assertNotIn("error", result)
        self.assertEqual(len(result["emails"]), 1)
        linked_ids = result["emails"][0]["linked_task_ids"]
        self.assertIn(task.id, linked_ids)


class SearchProjectEmailsToolEdgeCaseTest(TestCase):
    """Edge case tests: ORM fallback, truncation, and _in_date_range helper."""

    def setUp(self):
        self.tool = SearchProjectEmailsTool()
        self.owner = _make_owner("Edge Owner")
        self.project = _make_project("Edge Project", owner=self.owner)
        self.gmail_account = _make_gmail_account(owner=self.owner)

    @patch("integration.search.search_emails")
    def test_orm_fallback_when_meilisearch_down(self, mock_search_emails):
        """When Meilisearch raises, ORM fallback returns results."""
        mock_search_emails.side_effect = Exception("Meilisearch unavailable")

        email_obj = _make_email(
            self.project, subject="Fallback Email",
            body_text="fallback content",
            gmail_account=self.gmail_account,
        )

        result = self.tool._run(project_id=self.project.id, query="fallback")

        self.assertNotIn("error", result)
        self.assertIn("emails", result)
        self.assertGreaterEqual(result["total"], 1)
        email_ids = [e["email_id"] for e in result["emails"]]
        self.assertIn(email_obj.id, email_ids)

    def test_truncation_on_large_result(self):
        """_result_too_large detects oversized response; _truncate_response trims it."""
        import json

        # Build a response that exceeds 2000 chars.
        # Each email dict has 500-char snippet + 500-char ai_summary; use 3 emails
        # to comfortably exceed the 2000-char threshold.
        single_email = {
            "email_id": 1,
            "subject": "Subject",
            "sender_email": "a@b.com",
            "sender_name": "Sender",
            "received_at": "2024-01-01T00:00:00",
            "direction": "inbound",
            "snippet": "x" * 500,
            "ai_summary": "y" * 500,
            "action_type": "actionable",
            "routing_status": "auto_routed",
            "has_attachments": True,
            "attachments": [{"filename": "file.pdf", "asset_id": 1}],
            "badges": {"total": 0},
            "linked_task_ids": [],
        }
        large_response = {
            "project_id": 1,
            "project_name": "Big Project",
            "query": "test",
            "total": 3,
            "emails": [dict(single_email, email_id=i) for i in range(1, 4)],
        }

        self.assertTrue(self.tool._result_too_large(large_response))

        truncated = self.tool._truncate_response(large_response)

        self.assertTrue(truncated.get("truncated"))
        email = truncated["emails"][0]
        self.assertLessEqual(len(email["snippet"]), 80)
        self.assertEqual(email["ai_summary"], "")
        self.assertEqual(email["attachments"], [])
        self.assertTrue(email["has_attachments"])  # count preserved as bool

    def test_in_date_range_no_bounds(self):
        """No bounds → always True."""
        self.assertTrue(self.tool._in_date_range("2024-06-15T10:00:00", None, None))

    def test_in_date_range_within_bounds(self):
        """Date within [date_from, date_to] → True."""
        self.assertTrue(
            self.tool._in_date_range("2024-06-15T10:00:00", "2024-06-01", "2024-06-30")
        )

    def test_in_date_range_before_date_from(self):
        """Date before date_from → False."""
        self.assertFalse(
            self.tool._in_date_range("2024-05-31T23:59:59", "2024-06-01", None)
        )

    def test_in_date_range_after_date_to(self):
        """Date after date_to → False."""
        self.assertFalse(
            self.tool._in_date_range("2024-07-01T00:00:00", None, "2024-06-30")
        )

    def test_in_date_range_empty_string(self):
        """Empty received_at string → True (no date means include)."""
        self.assertTrue(self.tool._in_date_range("", "2024-06-01", "2024-06-30"))

    def test_in_date_range_invalid_format(self):
        """Invalid date format → True (fallback to include)."""
        self.assertTrue(
            self.tool._in_date_range("not-a-date", "2024-06-01", "2024-06-30")
        )
