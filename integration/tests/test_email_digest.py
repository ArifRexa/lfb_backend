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

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from ai_agents.models import ActionItemBadge
from integration.models import GmailEmail, ProcessingStatus
from integration.models.gmail import GmailAccount
from integration.tasks import process_email_with_ai_task, _post_process_agent_results
from integration.services.email_digest import (
    EmailDigestService,
    EmailDigestOutput,
    ActionItemOutput,
    DigestResult,
    ACTION_TYPE_CHOICES,
)
from project.models import Project, Task, TaskComment
from user.constants import UserRoleChoices
from user.models import User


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

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_extracts_action_items(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Client requests logo update and brand review.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[
                ActionItemOutput(
                    title="Update logo colors",
                    description="Update logo colors to match new brand guidelines",
                    suggested_assignee_email="designer@wearelfb.com",
                    priority="high",
                    confidence=0.9,
                ),
                ActionItemOutput(
                    title="Review brand guidelines doc",
                    description="Review the brand guidelines document sent by client",
                    suggested_assignee_email=None,
                    priority="medium",
                    confidence=0.75,
                ),
            ],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(len(result.action_items), 2)
        self.assertEqual(result.action_items[0]["title"], "Update logo colors")
        self.assertEqual(result.action_items[0]["confidence"], 0.9)
        self.assertEqual(result.action_items[1]["suggested_assignee_email"], None)

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_returns_empty_action_items_for_informational(self, mock_get_llm):
        mock_structured = MagicMock()
        mock_structured.invoke.return_value = EmailDigestOutput(
            ai_summary="Status update from vendor.",
            action_type="informational",
            related_task_ids=[],
            action_items=[],
        )
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.action_items, [])
        self.assertEqual(result.action_type, "informational")

    @patch("ai_agents.agents.base.get_llm")
    def test_digest_llm_failure_returns_empty_action_items(self, mock_get_llm):
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = MagicMock(
            invoke=MagicMock(side_effect=Exception("LLM timeout"))
        )
        mock_get_llm.return_value = mock_llm

        result = EmailDigestService.digest(**self.base_kwargs)

        self.assertEqual(result.action_items, [])
        self.assertEqual(result.action_type, "no_action")


# ============================================================================
# Integration test helpers & classes (require database)
# ============================================================================


def _make_user(email, name, role=UserRoleChoices.ADMIN):
    user = User(email=email, username=email, name=name, role=role)
    user.set_unusable_password()
    user.save()
    return user


def _make_gmail_account(user):
    """Create a minimal GmailAccount for FK satisfaction."""
    return GmailAccount.objects.create(
        user=user,
        email_address=user.email,
        access_token="test-token",
        refresh_token="test-refresh",
        token_expiry=timezone.now() + timezone.timedelta(hours=1),
    )


class PostProcessAgentResultsTests(TestCase):
    """Tests for _post_process_agent_results helper."""

    def setUp(self):
        self.user = _make_user("pm@test.com", "PM User")
        self.gmail_account = _make_gmail_account(self.user)
        self.project = Project.objects.create(name="Test Project", created_by=self.user)
        self.task1 = Task.objects.create(
            name="Existing task", project=self.project, created_by=self.user,
        )
        self.email = GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id="msg-001",
            thread_id="thread-001",
            received_at=timezone.now(),
            subject="Update on logo",
            sender_email="client@test.com",
            body_text="Please update the colors.",
        )
        self.digest = DigestResult(
            ai_summary="Client requests logo color update.",
            action_type="task_updated",
            related_task_ids=[self.task1.id],
        )

    def test_creates_comment_on_updated_task(self):
        agent_result = {
            "success": True,
            "metrics": {
                "tasks_created_ids": [],
                "tasks_updated_ids": [self.task1.id],
            },
        }
        _post_process_agent_results(
            email=self.email, digest=self.digest, task_agent_result=agent_result,
        )

        comments = TaskComment.objects.filter(task=self.task1)
        self.assertEqual(comments.count(), 1)
        self.assertIn("Email update:", comments.first().comment)
        self.assertIn("logo color update", comments.first().comment)

    def test_creates_comment_on_created_task(self):
        new_task = Task.objects.create(
            name="New deliverable", project=self.project, created_by=self.user,
        )
        agent_result = {
            "success": True,
            "metrics": {
                "tasks_created_ids": [new_task.id],
                "tasks_updated_ids": [],
            },
        }
        digest = DigestResult(
            ai_summary="Client wants business cards.",
            action_type="task_created",
            related_task_ids=[],
        )
        _post_process_agent_results(
            email=self.email, digest=digest, task_agent_result=agent_result,
        )

        comments = TaskComment.objects.filter(task=new_task)
        self.assertEqual(comments.count(), 1)
        self.assertIn("Created from email:", comments.first().comment)

    def test_sets_task_created_fk(self):
        new_task = Task.objects.create(
            name="New task", project=self.project, created_by=self.user,
        )
        agent_result = {
            "success": True,
            "metrics": {"tasks_created_ids": [new_task.id], "tasks_updated_ids": []},
        }
        digest = DigestResult(ai_summary="S", action_type="task_created", related_task_ids=[])
        _post_process_agent_results(
            email=self.email, digest=digest, task_agent_result=agent_result,
        )

        # _post_process_agent_results sets FK in memory; caller saves.
        self.assertEqual(self.email.task_created_id, new_task.id)

    def test_sets_task_comment_added_to_fk(self):
        agent_result = {
            "success": True,
            "metrics": {"tasks_created_ids": [], "tasks_updated_ids": [self.task1.id]},
        }
        _post_process_agent_results(
            email=self.email, digest=self.digest, task_agent_result=agent_result,
        )

        # _post_process_agent_results sets FK in memory; caller saves.
        self.assertEqual(self.email.task_comment_added_to_id, self.task1.id)

    def test_handles_missing_task_gracefully(self):
        agent_result = {
            "success": True,
            "metrics": {"tasks_created_ids": [99999], "tasks_updated_ids": [99998]},
        }
        _post_process_agent_results(
            email=self.email, digest=self.digest, task_agent_result=agent_result,
        )
        self.assertEqual(TaskComment.objects.count(), 0)

    def test_handles_empty_metrics(self):
        agent_result = {"success": True, "metrics": {}}
        _post_process_agent_results(
            email=self.email, digest=self.digest, task_agent_result=agent_result,
        )
        self.assertEqual(TaskComment.objects.count(), 0)


class ProcessEmailWithAiTaskTests(TestCase):
    """Integration tests for the full process_email_with_ai_task pipeline."""

    def setUp(self):
        self.user = _make_user("pm2@test.com", "PM User 2")
        self.gmail_account = _make_gmail_account(self.user)
        self.project = Project.objects.create(name="Test Project 2", created_by=self.user)
        self.project.assignees.add(self.user)

    def _create_email(self, **overrides):
        defaults = {
            "gmail_account": self.gmail_account,
            "message_id": "msg-test-001",
            "thread_id": "thread-test-001",
            "received_at": timezone.now(),
            "subject": "Test email",
            "sender_email": "client@test.com",
            "sender_name": "Test Client",
            "body_text": "Please do the thing.",
            "project": self.project,
            "routing_status": "auto_routed",
        }
        defaults.update(overrides)
        return GmailEmail.objects.create(**defaults)

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_informational_email_skips_agents(
        self, mock_digest, mock_sales_agent,
    ):
        email = self._create_email()
        mock_digest.return_value = DigestResult(
            ai_summary="Client says thanks.",
            action_type="informational",
            related_task_ids=[],
        )

        result = process_email_with_ai_task(email.id)

        self.assertEqual(result["action_type"], "informational")
        self.assertTrue(result["agents_skipped"])
        mock_sales_agent.assert_not_called()

        email.refresh_from_db()
        self.assertTrue(email.task_processed)
        self.assertIsNotNone(email.processed_at)
        self.assertEqual(email.ai_summary, "Client says thanks.")
        self.assertEqual(email.action_type, "informational")
        self.assertEqual(email.processing_status, ProcessingStatus.COMPLETED)

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_actionable_email_creates_badges(
        self, mock_digest, mock_sales_agent,
    ):
        email = self._create_email()

        mock_digest.return_value = DigestResult(
            ai_summary="Client requests update to existing task.",
            action_type="task_updated",
            related_task_ids=[],
            action_items=[{
                "title": "Update the thing",
                "description": "Client wants the thing updated",
                "suggested_assignee_email": None,
                "priority": "high",
                "confidence": 0.9,
            }],
        )
        mock_sales_agent.return_value = {"success": False, "skipped": True}

        result = process_email_with_ai_task(email.id)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["action_type"], "task_updated")
        self.assertEqual(result["badges_created"], 1)
        self.assertNotIn("task_agent_success", result)

        email.refresh_from_db()
        self.assertTrue(email.task_processed)

        badges = ActionItemBadge.objects.filter(source="email", source_email=email)
        self.assertEqual(badges.count(), 1)

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_no_project_returns_skipped(
        self, mock_digest, mock_sales_agent,
    ):
        email = self._create_email(project=None)

        result = process_email_with_ai_task(email.id)

        self.assertEqual(result["status"], "skipped")
        mock_digest.assert_not_called()

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_email_not_found_returns_error(
        self, mock_digest, mock_sales_agent,
    ):
        result = process_email_with_ai_task(99999)

        self.assertEqual(result["status"], "error")


class ActionItemBadgeEmailSourceTests(TestCase):
    """Tests for ActionItemBadge accept/delegate with email source."""

    def setUp(self):
        from django.contrib.contenttypes.models import ContentType

        self.user = _make_user("pm@wearelfb.com", "Project Manager", role=UserRoleChoices.OWNER)
        self.project = Project.objects.create(
            name="Test Project",
            created_by=self.user,
        )
        self.gmail_account = _make_gmail_account(self.user)
        self.email = GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id="test-msg-001",
            thread_id="test-thread-001",
            subject="Action needed",
            sender_email="client@example.com",
            received_at=timezone.now(),
            project=self.project,
        )
        email_ct = ContentType.objects.get_for_model(GmailEmail)
        self.badge = ActionItemBadge.objects.create(
            badge_type="warning",
            description="Review client feedback",
            rule_key="email_action_item",
            content_type=email_ct,
            object_id=self.email.pk,
            owner=self.user,
            source="email",
            source_email=self.email,
            title="Review client feedback",
            priority="high",
            confidence=0.85,
            action_status="pending",
        )

    def test_accept_creates_task_with_email_project(self):
        task = self.badge.accept(creator=self.user)
        self.assertEqual(task.project, self.project)
        self.assertEqual(task.assignee, self.user)
        self.assertEqual(task.priority, 1)  # high → 1
        self.assertTrue(task.is_ai_generated)
        self.badge.refresh_from_db()
        self.assertEqual(self.badge.action_status, "accepted")
        self.assertTrue(self.badge.is_resolved)

    def test_delegate_creates_task_with_email_project(self):
        delegate_user = _make_user("delegate@wearelfb.com", "Delegate User", role=UserRoleChoices.OWNER)
        task = self.badge.delegate(delegate_user)
        self.assertEqual(task.project, self.project)
        self.assertEqual(task.assignee, delegate_user)
        self.badge.refresh_from_db()
        self.assertEqual(self.badge.action_status, "delegated")
        self.assertEqual(self.badge.delegated_to, delegate_user)


class CreateEmailActionBadgesTests(TestCase):
    """Tests for _create_email_action_badges helper."""

    def setUp(self):
        self.user = _make_user("badges_pm@wearelfb.com", "Badge PM", role=UserRoleChoices.OWNER)
        self.project = Project.objects.create(
            name="Badge Test Project",
        )
        self.project.assignees.add(self.user)
        self.gmail_account = _make_gmail_account(self.user)
        self.email = GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id="test-msg-badges-001",
            thread_id="test-thread-badges-001",
            subject="Please handle these items",
            sender_email="client@example.com",
            received_at=timezone.now(),
            project=self.project,
        )

    def test_high_confidence_creates_pending_badge(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="Client requests two things.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[{
                "title": "Update logo",
                "description": "Update logo colors per brand guide",
                "suggested_assignee_email": None,
                "priority": "high",
                "confidence": 0.85,
            }],
        )
        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 1)
        badge = ActionItemBadge.objects.get(source="email", source_email=self.email)
        self.assertEqual(badge.title, "Update logo")
        self.assertEqual(badge.action_status, "pending")
        self.assertEqual(badge.badge_type, "warning")
        self.assertEqual(badge.priority, "high")
        self.assertAlmostEqual(badge.confidence, 0.85)
        self.assertEqual(badge.owner, self.user)
        self.assertEqual(badge.rule_key, "email_action_item")

    def test_medium_confidence_creates_clarification_badge(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="Vague request from client.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[{
                "title": "Maybe review something",
                "description": "Client mentioned reviewing something unclear",
                "suggested_assignee_email": None,
                "priority": "low",
                "confidence": 0.6,
            }],
        )
        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 0)
        self.assertEqual(result["clarification_badges_created"], 1)
        badge = ActionItemBadge.objects.get(source="bravo", source_email=self.email)
        self.assertEqual(badge.badge_type, "bravo")
        self.assertIn("Bravo needs help:", badge.title)

    def test_low_confidence_dropped(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="Mostly noise.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[{
                "title": "Unclear item",
                "description": "Something vague",
                "suggested_assignee_email": None,
                "priority": "low",
                "confidence": 0.4,
            }],
        )
        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 0)
        self.assertEqual(result["clarification_badges_created"], 0)
        self.assertEqual(result["items_dropped"], 1)
        self.assertEqual(ActionItemBadge.objects.count(), 0)

    def test_empty_action_items_returns_zero_counts(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="FYI email.",
            action_type="informational",
            related_task_ids=[],
            action_items=[],
        )
        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 0)
        self.assertEqual(result["clarification_badges_created"], 0)
        self.assertEqual(result["items_dropped"], 0)

    def test_multiple_items_creates_multiple_badges(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="Client wants three things.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[
                {"title": "Item 1", "description": "Desc 1", "suggested_assignee_email": None, "priority": "high", "confidence": 0.9},
                {"title": "Item 2", "description": "Desc 2", "suggested_assignee_email": None, "priority": "medium", "confidence": 0.8},
                {"title": "Item 3", "description": "Desc 3", "suggested_assignee_email": None, "priority": "low", "confidence": 0.55},
            ],
        )
        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 2)
        self.assertEqual(result["clarification_badges_created"], 1)

    def test_badge_expires_in_5_days(self):
        from integration.tasks import _create_email_action_badges

        digest = DigestResult(
            ai_summary="Action needed.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[{
                "title": "Do thing",
                "description": "Do the thing",
                "suggested_assignee_email": None,
                "priority": "medium",
                "confidence": 0.85,
            }],
        )
        _create_email_action_badges(self.email, digest)

        badge = ActionItemBadge.objects.first()
        self.assertIsNotNone(badge.expires_at)
        delta = badge.expires_at - timezone.now()
        self.assertAlmostEqual(delta.days, 5, delta=1)


class ProcessEmailWithBadgesTests(TestCase):
    """Tests for the rewired process_email_with_ai_task using badges."""

    def setUp(self):
        self.user = _make_user("pipeline_pm@wearelfb.com", "Pipeline PM", role=UserRoleChoices.OWNER)
        self.project = Project.objects.create(name="Pipeline Test Project")
        self.project.assignees.add(self.user)
        self.gmail_account = _make_gmail_account(self.user)

    def _create_email(self, subject="Test email", body="Do something please"):
        return GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id=f"test-pipeline-{GmailEmail.objects.count()}",
            thread_id=f"test-pipeline-thread-{GmailEmail.objects.count()}",
            subject=subject,
            sender_email="client@example.com",
            body_text=body,
            received_at=timezone.now(),
            project=self.project,
        )

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_actionable_email_creates_badges_not_tasks(self, mock_digest, mock_sales):
        mock_digest.return_value = DigestResult(
            ai_summary="Client needs logo update.",
            action_type="task_created",
            related_task_ids=[],
            action_items=[{
                "title": "Update logo",
                "description": "Update logo per brand guide",
                "suggested_assignee_email": None,
                "priority": "high",
                "confidence": 0.9,
            }],
        )
        mock_sales.return_value = {"success": False, "skipped": True}

        email = self._create_email()
        result = process_email_with_ai_task(email.id)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["action_type"], "task_created")
        self.assertEqual(result["badges_created"], 1)
        self.assertNotIn("task_agent_success", result)

        badges = ActionItemBadge.objects.filter(source="email", source_email=email)
        self.assertEqual(badges.count(), 1)
        self.assertEqual(badges.first().title, "Update logo")

        email.refresh_from_db()
        self.assertTrue(email.task_processed)
        self.assertIsNotNone(email.processed_at)

    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_informational_email_skips_badges_and_agents(self, mock_digest):
        mock_digest.return_value = DigestResult(
            ai_summary="Status update.",
            action_type="informational",
            related_task_ids=[],
            action_items=[],
        )

        email = self._create_email(subject="FYI", body="Just an update")
        result = process_email_with_ai_task(email.id)

        self.assertTrue(result["agents_skipped"])
        self.assertEqual(ActionItemBadge.objects.count(), 0)

    @patch("ai_agents.agents.gmail_sales_order_agent.run_gmail_sales_order_agent")
    @patch("integration.services.email_digest.EmailDigestService.digest")
    def test_sales_order_agent_still_runs_when_client_linked(self, mock_digest, mock_sales):
        mock_digest.return_value = DigestResult(
            ai_summary="Order request.",
            action_type="order_created",
            related_task_ids=[],
            action_items=[],
        )
        mock_sales.return_value = {"success": True}

        email = self._create_email(subject="PO#1234", body="Order 500 shirts")
        # Link a client to the email
        client_user = _make_user("testclient@example.com", "Test Client", role=UserRoleChoices.CLIENT)
        email.client = client_user
        email.save(update_fields=["client"])

        result = process_email_with_ai_task(email.id)

        mock_sales.assert_called_once()
        self.assertTrue(result["sales_order_agent_success"])
