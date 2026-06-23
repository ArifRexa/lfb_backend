"""
Tests for RoutingLearningService — learning loop feedback.

Run:
    MEILI_MASTER_KEY=test uv run python manage.py test integration.tests.test_learning -v2
"""
import os
os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.test import TestCase
from django.utils import timezone
from django.contrib.auth.hashers import make_password
from django.contrib.contenttypes.models import ContentType

from ai_agents.models import ActionItemBadge
from integration.models import GmailEmail, GmailAccount, SenderProjectMapping
from integration.models.extraction_feedback import ExtractionFeedback
from integration.models.gmail import MappingConfidence
from integration.services.learning import RoutingLearningService
from unittest.mock import MagicMock
from integration.tasks import _create_email_action_badges
from project.models import Project
from user.models import User
from user.constants import UserRoleChoices
from client.models import ClientProfile


class LearningServiceTestMixin:
    """Shared setup for learning tests."""

    def _create_base_objects(self):
        self.owner = User.objects.create(
            email="owner@wearelfb.com",
            name="Owner",
            username="owner",
            role=UserRoleChoices.OWNER,
            password=make_password("test"),
        )
        self.client_user = User.objects.create(
            email="client@acme.com",
            name="Client",
            username="client",
            role=UserRoleChoices.CLIENT,
            password=make_password("test"),
        )
        self.project = Project.objects.create(
            name="Test Project",
            code="PRJ-001",
            client=self.client_user,
        )
        self.gmail_account = GmailAccount.objects.create(
            email_address="inbox@wearelfb.com",
            user=self.owner,
            access_token="test",
            refresh_token="test",
            token_expiry=timezone.now() + timezone.timedelta(hours=1),
        )
        self.email = GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id="test-msg-001",
            thread_id="thread-001",
            sender_email="sender@acme.com",
            subject="Test email",
            body_text="Test body",
            received_at=timezone.now(),
            project=self.project,
            client=self.client_user,
        )
        self.email_ct = ContentType.objects.get_for_model(GmailEmail)

    def _create_email_badge(self, confidence=0.85):
        return ActionItemBadge.objects.create(
            badge_type="warning",
            description="Test action item",
            rule_key="email_action_item",
            content_type=self.email_ct,
            object_id=self.email.pk,
            owner=self.owner,
            source="email",
            source_email=self.email,
            title="Test Action",
            confidence=confidence,
            action_status="pending",
            expires_at=timezone.now() + timezone.timedelta(days=5),
        )


class RecordBadgeFeedbackTests(LearningServiceTestMixin, TestCase):
    """Tests for RoutingLearningService.record_badge_feedback()."""

    def setUp(self):
        self._create_base_objects()
        self.mapping = SenderProjectMapping.objects.create(
            sender_email="sender@acme.com",
            sender_domain="acme.com",
            project=self.project,
            client=self.client_user,
            confidence=MappingConfidence.AUTO,
            times_used=3,
        )

    def test_accept_increments_times_accepted(self):
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=True)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.times_accepted, 1)
        self.assertEqual(self.mapping.times_rejected, 0)

    def test_reject_increments_times_rejected(self):
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=False)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.times_rejected, 1)
        self.assertEqual(self.mapping.times_accepted, 0)

    def test_multiple_accepts_accumulate(self):
        for _ in range(3):
            badge = self._create_email_badge()
            RoutingLearningService.record_badge_feedback(badge, accepted=True)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.times_accepted, 3)

    def test_noop_for_fireflies_badge(self):
        badge = self._create_email_badge()
        badge.source = "fireflies"
        badge.source_email = None
        badge.save()
        RoutingLearningService.record_badge_feedback(badge, accepted=True)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.times_accepted, 0)

    def test_noop_when_no_source_email(self):
        badge = self._create_email_badge()
        badge.source_email = None
        badge.save()
        RoutingLearningService.record_badge_feedback(badge, accepted=True)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.times_accepted, 0)

    def test_graceful_when_no_mapping_exists(self):
        self.mapping.delete()
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=True)

    def test_creates_extraction_feedback_on_accept(self):
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=True)
        fb = ExtractionFeedback.objects.get(email=self.email)
        self.assertEqual(fb.items_accepted, 1)
        self.assertEqual(fb.items_rejected, 0)
        self.assertEqual(fb.sender_email, "sender@acme.com")
        self.assertEqual(fb.sender_domain, "acme.com")

    def test_creates_extraction_feedback_on_reject(self):
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=False)
        fb = ExtractionFeedback.objects.get(email=self.email)
        self.assertEqual(fb.items_accepted, 0)
        self.assertEqual(fb.items_rejected, 1)

    def test_extraction_feedback_accumulates(self):
        b1 = self._create_email_badge()
        b2 = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(b1, accepted=True)
        RoutingLearningService.record_badge_feedback(b2, accepted=False)
        fb = ExtractionFeedback.objects.get(email=self.email)
        self.assertEqual(fb.items_accepted, 1)
        self.assertEqual(fb.items_rejected, 1)


class MappingDeactivationTests(LearningServiceTestMixin, TestCase):
    """Tests for auto-deactivation when rejection rate > 70%."""

    def setUp(self):
        self._create_base_objects()
        self.mapping = SenderProjectMapping.objects.create(
            sender_email="sender@acme.com",
            sender_domain="acme.com",
            project=self.project,
            client=self.client_user,
            confidence=MappingConfidence.AUTO,
            times_used=3,
            times_accepted=1,
            times_rejected=3,
        )

    def test_deactivates_at_70pct_rejection_with_5_samples(self):
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=False)
        self.mapping.refresh_from_db()
        self.assertFalse(self.mapping.is_active)

    def test_stays_active_below_threshold(self):
        self.mapping.times_accepted = 3
        self.mapping.times_rejected = 1
        self.mapping.save()
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=False)
        self.mapping.refresh_from_db()
        self.assertTrue(self.mapping.is_active)

    def test_stays_active_below_5_samples(self):
        self.mapping.times_accepted = 0
        self.mapping.times_rejected = 2
        self.mapping.save()
        badge = self._create_email_badge()
        RoutingLearningService.record_badge_feedback(badge, accepted=False)
        self.mapping.refresh_from_db()
        self.assertTrue(self.mapping.is_active)


class ConfidenceThresholdTests(TestCase):
    """Tests for RoutingLearningService.get_confidence_threshold()."""

    def test_default_threshold_with_no_data(self):
        threshold = RoutingLearningService.get_confidence_threshold("unknown.com")
        self.assertEqual(threshold, 0.7)

    def test_lowered_threshold_for_high_acceptance_domain(self):
        owner = User.objects.create(
            email="o@wearelfb.com", name="O", username="o", role=UserRoleChoices.OWNER,
            password=make_password("test"),
        )
        ga = GmailAccount.objects.create(email_address="inbox@wearelfb.com", user=owner, access_token="t", refresh_token="t", token_expiry=timezone.now() + timezone.timedelta(hours=1))
        for i in range(6):
            email = GmailEmail.objects.create(
                gmail_account=ga,
                message_id=f"hi-accept-{i}",
                thread_id=f"hi-thread-{i}",
                sender_email=f"sender{i}@trusted.com",
                received_at=timezone.now(),
            )
            ExtractionFeedback.objects.create(
                email=email,
                sender_email=f"sender{i}@trusted.com",
                sender_domain="trusted.com",
                total_items_extracted=3,
                items_accepted=3,
                items_rejected=0,
            )
        threshold = RoutingLearningService.get_confidence_threshold("trusted.com")
        self.assertEqual(threshold, 0.55)

    def test_raised_threshold_for_low_acceptance_domain(self):
        owner = User.objects.create(
            email="o2@wearelfb.com", name="O2", username="o2", role=UserRoleChoices.OWNER,
            password=make_password("test"),
        )
        ga = GmailAccount.objects.create(email_address="inbox2@wearelfb.com", user=owner, access_token="t", refresh_token="t", token_expiry=timezone.now() + timezone.timedelta(hours=1))
        for i in range(6):
            email = GmailEmail.objects.create(
                gmail_account=ga,
                message_id=f"lo-accept-{i}",
                thread_id=f"lo-thread-{i}",
                sender_email=f"sender{i}@spam.com",
                received_at=timezone.now(),
            )
            ExtractionFeedback.objects.create(
                email=email,
                sender_email=f"sender{i}@spam.com",
                sender_domain="spam.com",
                total_items_extracted=5,
                items_accepted=1,
                items_rejected=4,
            )
        threshold = RoutingLearningService.get_confidence_threshold("spam.com")
        self.assertEqual(threshold, 0.85)

    def test_default_threshold_with_insufficient_samples(self):
        owner = User.objects.create(
            email="o3@wearelfb.com", name="O3", username="o3", role=UserRoleChoices.OWNER,
            password=make_password("test"),
        )
        ga = GmailAccount.objects.create(email_address="inbox3@wearelfb.com", user=owner, access_token="t", refresh_token="t", token_expiry=timezone.now() + timezone.timedelta(hours=1))
        for i in range(3):
            email = GmailEmail.objects.create(
                gmail_account=ga,
                message_id=f"few-{i}",
                thread_id=f"few-thread-{i}",
                sender_email=f"s{i}@newdomain.com",
                received_at=timezone.now(),
            )
            ExtractionFeedback.objects.create(
                email=email,
                sender_email=f"s{i}@newdomain.com",
                sender_domain="newdomain.com",
                total_items_extracted=1,
                items_accepted=1,
                items_rejected=0,
            )
        threshold = RoutingLearningService.get_confidence_threshold("newdomain.com")
        self.assertEqual(threshold, 0.7)


class GetSenderStatsTests(LearningServiceTestMixin, TestCase):
    """Tests for RoutingLearningService.get_sender_stats()."""

    def setUp(self):
        self._create_base_objects()

    def test_returns_empty_stats_for_unknown_sender(self):
        stats = RoutingLearningService.get_sender_stats("nobody@nowhere.com")
        self.assertEqual(stats["routing_mappings"], 0)
        self.assertEqual(stats["extraction_accepted"], 0)
        self.assertEqual(stats["extraction_rejected"], 0)

    def test_returns_populated_stats(self):
        SenderProjectMapping.objects.create(
            sender_email="sender@acme.com",
            sender_domain="acme.com",
            project=self.project,
            times_used=10,
            times_accepted=7,
            times_rejected=2,
        )
        ExtractionFeedback.objects.create(
            email=self.email,
            sender_email="sender@acme.com",
            sender_domain="acme.com",
            total_items_extracted=5,
            items_accepted=4,
            items_rejected=1,
        )
        stats = RoutingLearningService.get_sender_stats("sender@acme.com")
        self.assertEqual(stats["routing_mappings"], 1)
        self.assertEqual(stats["routing_times_accepted"], 7)
        self.assertEqual(stats["routing_times_rejected"], 2)
        self.assertEqual(stats["extraction_accepted"], 4)
        self.assertEqual(stats["extraction_rejected"], 1)


class DynamicThresholdBadgeCreationTests(LearningServiceTestMixin, TestCase):
    """Tests that _create_email_action_badges uses dynamic confidence threshold."""

    def setUp(self):
        self._create_base_objects()

    def test_uses_lowered_threshold_for_trusted_domain(self):
        for i in range(6):
            e = GmailEmail.objects.create(
                gmail_account=self.gmail_account,
                message_id=f"trusted-{i}",
                thread_id=f"thread-trusted-{i}",
                sender_email=f"user{i}@acme.com",
                received_at=timezone.now(),
            )
            ExtractionFeedback.objects.create(
                email=e,
                sender_email=f"user{i}@acme.com",
                sender_domain="acme.com",
                total_items_extracted=3,
                items_accepted=3,
                items_rejected=0,
            )

        digest = MagicMock()
        digest.action_items = [
            {
                "title": "Follow up on order",
                "description": "Check order status",
                "confidence": 0.6,
                "priority": "medium",
            }
        ]

        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 1)
        self.assertEqual(result["clarification_badges_created"], 0)

    def test_uses_raised_threshold_for_noisy_domain(self):
        for i in range(6):
            e = GmailEmail.objects.create(
                gmail_account=self.gmail_account,
                message_id=f"noisy-{i}",
                thread_id=f"thread-noisy-{i}",
                sender_email=f"bot{i}@spam.org",
                received_at=timezone.now(),
            )
            ExtractionFeedback.objects.create(
                email=e,
                sender_email=f"bot{i}@spam.org",
                sender_domain="spam.org",
                total_items_extracted=5,
                items_accepted=1,
                items_rejected=4,
            )

        noisy_email = GmailEmail.objects.create(
            gmail_account=self.gmail_account,
            message_id="noisy-new",
            thread_id="thread-noisy-new",
            sender_email="bot7@spam.org",
            received_at=timezone.now(),
            project=self.project,
            client=self.client_user,
        )

        digest = MagicMock()
        digest.action_items = [
            {
                "title": "Subscribe now",
                "description": "Click here",
                "confidence": 0.75,
                "priority": "low",
            }
        ]

        result = _create_email_action_badges(noisy_email, digest)

        self.assertEqual(result["action_badges_created"], 0)
        self.assertEqual(result["clarification_badges_created"], 1)

    def test_default_threshold_without_feedback_data(self):
        digest = MagicMock()
        digest.action_items = [
            {
                "title": "Review docs",
                "description": "Check the docs",
                "confidence": 0.72,
                "priority": "medium",
            }
        ]

        result = _create_email_action_badges(self.email, digest)

        self.assertEqual(result["action_badges_created"], 1)


class EndToEndLearningTests(LearningServiceTestMixin, TestCase):
    """E2E: badge resolution feeds back into future badge creation thresholds."""

    def setUp(self):
        self._create_base_objects()
        SenderProjectMapping.objects.create(
            sender_email="sender@acme.com",
            sender_domain="acme.com",
            project=self.project,
            client=self.client_user,
            confidence=MappingConfidence.AUTO,
            times_used=5,
        )

    def test_accepted_badges_lower_future_threshold(self):
        for i in range(6):
            email = GmailEmail.objects.create(
                gmail_account=self.gmail_account,
                message_id=f"e2e-accept-{i}",
                thread_id=f"thread-e2e-accept-{i}",
                sender_email="sender@acme.com",
                received_at=timezone.now(),
                project=self.project,
                client=self.client_user,
            )
            badge = ActionItemBadge.objects.create(
                badge_type="warning",
                description=f"Action {i}",
                rule_key="email_action_item",
                content_type=self.email_ct,
                object_id=email.pk,
                owner=self.owner,
                source="email",
                source_email=email,
                title=f"Action {i}",
                confidence=0.85,
                action_status="pending",
                expires_at=timezone.now() + timezone.timedelta(days=5),
            )
            badge.accept(creator=self.owner)

        threshold = RoutingLearningService.get_confidence_threshold("acme.com")
        self.assertEqual(threshold, 0.55)

    def test_rejected_badges_raise_future_threshold(self):
        for i in range(6):
            email = GmailEmail.objects.create(
                gmail_account=self.gmail_account,
                message_id=f"e2e-reject-{i}",
                thread_id=f"thread-e2e-reject-{i}",
                sender_email="noisy@spammer.net",
                received_at=timezone.now(),
                project=self.project,
                client=self.client_user,
            )
            badge = ActionItemBadge.objects.create(
                badge_type="warning",
                description=f"Noise {i}",
                rule_key="email_action_item",
                content_type=self.email_ct,
                object_id=email.pk,
                owner=self.owner,
                source="email",
                source_email=email,
                title=f"Noise {i}",
                confidence=0.85,
                action_status="pending",
                expires_at=timezone.now() + timezone.timedelta(days=5),
            )
            badge.reject(reason="Not relevant")

        threshold = RoutingLearningService.get_confidence_threshold("spammer.net")
        self.assertEqual(threshold, 0.85)

    def test_rejections_deactivate_mapping(self):
        mapping = SenderProjectMapping.objects.get(
            sender_email="sender@acme.com", project=self.project,
        )
        SenderProjectMapping.objects.filter(pk=mapping.pk).update(times_accepted=1, times_rejected=3)

        badge = self._create_email_badge()
        badge.reject(reason="Bad routing")

        mapping.refresh_from_db()
        self.assertFalse(mapping.is_active)
