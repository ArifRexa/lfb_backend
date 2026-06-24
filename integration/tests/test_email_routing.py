"""
Tests for EmailRoutingService — the 4-strategy cascading router.

Run:
    docker compose -f docker-compose.dev.yml exec api python manage.py test integration.tests.test_email_routing -v2
"""
import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.utils import timezone

from integration.models.gmail import (
    GmailAccount,
    GmailEmail,
    EmailThread,
    SenderClientMapping,
    SenderProjectMapping,
    RoutingStatus,
    RoutingStrategy,
    MappingConfidence,
)
from integration.services.email_router import EmailRoutingService
from project.constants import ProjectStatusChoices
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_user(email, name, role=UserRoleChoices.ADMIN):
    user = User(email=email, username=email, name=name, role=role)
    user.set_unusable_password()
    user.save()
    return user


def _make_gmail_account(user):
    return GmailAccount.objects.create(
        user=user,
        email_address=user.email,
        access_token="tok",
        refresh_token="ref",
        token_expiry=timezone.now() + timezone.timedelta(hours=1),
    )


def _make_email(gmail_account, sender_email="client@acme.com", **kw):
    defaults = dict(
        gmail_account=gmail_account,
        sender_email=sender_email,
        message_id=f"msg-{GmailEmail.objects.count() + 1}",
        thread_id=f"thread-{GmailEmail.objects.count() + 1}",
        received_at=timezone.now(),
        subject="Test email",
        body_text="Hello.",
    )
    defaults.update(kw)
    return GmailEmail.objects.create(**defaults)


def _create_sender_client_mapping(sender_email, client):
    """Create SenderClientMapping bypassing full_clean (limit_choices_to uppercase bug)."""
    from django.db import models
    obj = SenderClientMapping(sender_email=sender_email, client=client)
    models.Model.save(obj)
    return obj


def _create_email_thread(gmail_thread_id, **kw):
    """Create EmailThread bypassing full_clean (limit_choices_to uppercase bug)."""
    from django.db import models
    obj = EmailThread(gmail_thread_id=gmail_thread_id, **kw)
    models.Model.save(obj)
    return obj


_AUTO_LINK_PATH = "integration.services.gmail_message_fetcher.GmailMessageFetcherService.auto_link_client"


class RoutingTestMixin:
    """Shared setUp for routing tests.

    Patches auto_link_client to avoid SenderClientMapping.limit_choices_to
    uppercase bug (known issue). The patch returns client_user when sender
    matches a known mapping, None otherwise.
    """

    def setUp(self):
        self.owner = _make_user("pm@wearelfb.com", "PM", role=UserRoleChoices.OWNER)
        self.ga = _make_gmail_account(self.owner)
        self.client_user = _make_user(
            "client@acme.com", "Acme Client", role=UserRoleChoices.CLIENT,
        )
        self.project = Project.objects.create(
            name="Acme Merch",
            created_by=self.owner,
            client=self.client_user,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        # Map of sender emails → client user for auto_link_client mock
        self._sender_client_map = {}
        patcher = patch(_AUTO_LINK_PATH, side_effect=self._mock_auto_link_client)
        self._alc_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def _mock_auto_link_client(self, sender_email):
        return self._sender_client_map.get(sender_email.lower())

    def _register_sender(self, sender_email, client_user):
        """Register a sender→client link AND create the DB mapping."""
        self._sender_client_map[sender_email.lower()] = client_user
        _create_sender_client_mapping(sender_email, client_user)


# ===========================================================================
# Skip detection
# ===========================================================================

class SkipDetectionTests(RoutingTestMixin, TestCase):

    def test_auto_reply_subject_skipped(self):
        email = _make_email(self.ga, subject="Automatic Reply: OOO")
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.SKIPPED)

    def test_out_of_office_subject_skipped(self):
        email = _make_email(self.ga, subject="Out of Office: vacation")
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_undeliverable_skipped(self):
        email = _make_email(self.ga, subject="Undeliverable: bounced")
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_auto_submitted_header_skipped(self):
        email = _make_email(
            self.ga,
            subject="Meeting accepted",
            raw_headers={"Auto-Submitted": "auto-generated"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_list_unsubscribe_non_client_skipped(self):
        email = _make_email(
            self.ga,
            sender_email="newsletter@randomco.com",
            subject="Weekly digest",
            raw_headers={"List-Unsubscribe": "<mailto:unsub@randomco.com>"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_list_unsubscribe_from_client_not_skipped(self):
        from client.models import ClientProfile
        ClientProfile.objects.create(user=self.client_user, email="client@acme.com")
        self._register_sender("client@acme.com", self.client_user)
        email = _make_email(
            self.ga,
            sender_email="client@acme.com",
            raw_headers={"List-Unsubscribe": "<mailto:unsub@acme.com>"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.skipped)

    def test_normal_email_not_skipped(self):
        email = _make_email(self.ga, subject="Project update")
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.skipped)


# ===========================================================================
# Outbound detection
# ===========================================================================

class OutboundDetectionTests(RoutingTestMixin, TestCase):

    def test_sent_label_marks_outbound(self):
        email = _make_email(self.ga, gmail_labels=["SENT"])
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.is_outbound)
        email.refresh_from_db()
        self.assertTrue(email.is_outbound)

    def test_inbox_label_not_outbound(self):
        email = _make_email(self.ga, gmail_labels=["INBOX"])
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.is_outbound)


# ===========================================================================
# Pre-linked email (store_email_with_linking already set project)
# ===========================================================================

class PreLinkedEmailTests(RoutingTestMixin, TestCase):

    def test_already_linked_project_honored(self):
        email = _make_email(
            self.ga,
            project=self.project,
            client=self.client_user,
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.SENDER_MATCH)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.AUTO_ROUTED)


# ===========================================================================
# Strategy A: Sender → Client → Project
# ===========================================================================

class StrategySenderClientProjectTests(RoutingTestMixin, TestCase):

    def test_single_active_project_routes(self):
        self._register_sender("client@acme.com", self.client_user)
        email = _make_email(self.ga)
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.SENDER_MATCH)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.AUTO_ROUTED)
        self.assertEqual(email.project_id, self.project.id)

    def test_multiple_projects_narrowed_by_content(self):
        self._register_sender("client@acme.com", self.client_user)
        p2 = Project.objects.create(
            name="Acme Holiday Campaign",
            created_by=self.owner,
            client=self.client_user,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        email = _make_email(
            self.ga,
            subject="Holiday Campaign - logo feedback",
            body_text="We love the holiday campaign designs.",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, p2)

    def test_multiple_projects_ambiguous_stays_unrouted(self):
        self._register_sender("client@acme.com", self.client_user)
        Project.objects.create(
            name="Acme Phase Two",
            created_by=self.owner,
            client=self.client_user,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        email = _make_email(self.ga, subject="Quick question", body_text="Just wanted to check in.")
        result = EmailRoutingService.route_email(email)
        self.assertIsNone(result.project)
        self.assertEqual(len(result.possible_projects), 2)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.UNROUTED)

    def test_no_active_projects_client_only(self):
        self._register_sender("client@acme.com", self.client_user)
        self.project.status = ProjectStatusChoices.CANCELLED
        self.project.save(update_fields=["status"])

        email = _make_email(self.ga)
        result = EmailRoutingService.route_email(email)
        self.assertIsNone(result.project)
        self.assertEqual(result.client, self.client_user)

    def test_unknown_sender_no_client_match(self):
        email = _make_email(self.ga, sender_email="unknown@random.org")
        result = EmailRoutingService.route_email(email)
        self.assertIsNone(result.client)


# ===========================================================================
# Strategy B: Thread continuation
# ===========================================================================

class StrategyThreadTests(RoutingTestMixin, TestCase):

    def test_email_thread_with_project_routes(self):
        thread = _create_email_thread(
            "thread-linked",
            project=self.project,
            client=self.client_user,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            thread_id="thread-linked",
            email_thread=thread,
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.THREAD_MATCH)

    def test_in_reply_to_parent_with_project(self):
        parent = _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="parent-msg-001",
            project=self.project,
            client=self.client_user,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            raw_headers=[{"name": "In-Reply-To", "value": "<parent-msg-001>"}],
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.THREAD_MATCH)

    def test_same_thread_id_sibling_routes(self):
        _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="sib-msg-001",
            thread_id="shared-thread",
            project=self.project,
            client=self.client_user,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            thread_id="shared-thread",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.THREAD_MATCH)

    def test_no_thread_context_falls_through(self):
        email = _make_email(self.ga, sender_email="unknown@newco.com")
        result = EmailRoutingService.route_email(email)
        self.assertNotEqual(result.strategy, RoutingStrategy.THREAD_MATCH)


# ===========================================================================
# Strategy C: Code match
# ===========================================================================

class StrategyCodeMatchTests(RoutingTestMixin, TestCase):

    def test_quote_code_in_subject_routes(self):
        from quoting.models import Quote
        quote = Quote.objects.create(
            code="QT-12345",
            project=self.project,
            client=self.client_user,
            created_by=self.owner,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject="Re: QT-12345 pricing",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.CODE_MATCH)

    def test_quote_code_in_body_routes(self):
        from quoting.models import Quote
        Quote.objects.create(
            code="QT-99999",
            project=self.project,
            client=self.client_user,
            created_by=self.owner,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject="Follow up",
            body_text="Regarding quote QT-99999 we discussed...",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.CODE_MATCH)

    def test_project_code_in_subject_routes(self):
        self.project.code = "PRJ-555"
        self.project.save(update_fields=["code"])

        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject="Files for PRJ-555",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.CODE_MATCH)

    def test_no_code_match_falls_through(self):
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject="No codes here",
            body_text="Just a regular email.",
        )
        result = EmailRoutingService.route_email(email)
        self.assertNotEqual(result.strategy, RoutingStrategy.CODE_MATCH)


# ===========================================================================
# Strategy D: Domain match
# ===========================================================================

class StrategyDomainMatchTests(RoutingTestMixin, TestCase):

    def test_domain_match_via_sender_client_mapping(self):
        self._register_sender("other@acme.com", self.client_user)
        email = _make_email(self.ga, sender_email="new-person@acme.com")
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.client, self.client_user)
        self.assertEqual(result.strategy, RoutingStrategy.DOMAIN_MATCH)
        self.assertIsNone(result.project)

    def test_domain_match_via_client_profile(self):
        from client.models import ClientProfile
        ClientProfile.objects.create(user=self.client_user, email="billing@acme.com")

        email = _make_email(self.ga, sender_email="support@acme.com")
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.client, self.client_user)
        self.assertEqual(result.strategy, RoutingStrategy.DOMAIN_MATCH)

    def test_lfb_domain_not_matched(self):
        email = _make_email(self.ga, sender_email="someone@wearelfb.com")
        result = EmailRoutingService.route_email(email)
        self.assertNotEqual(result.strategy, RoutingStrategy.DOMAIN_MATCH)

    def test_unknown_domain_stays_unrouted(self):
        email = _make_email(self.ga, sender_email="nobody@totally-new.org")
        result = EmailRoutingService.route_email(email)
        self.assertIsNone(result.client)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.UNROUTED)


# ===========================================================================
# Forwarded email sender extraction
# ===========================================================================

class ForwardedEmailTests(RoutingTestMixin, TestCase):

    def test_forwarded_email_uses_original_sender(self):
        self._register_sender("real-sender@acme.com", self.client_user)
        email = _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            subject="Fwd: Quote request",
            body_text="---------- Forwarded message ----------\nFrom: Real Sender <real-sender@acme.com>\nDate: Mon, 1 Jan 2026\nSubject: Quote request\n\nPlease send a quote for 500 t-shirts.",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)

    def test_non_forwarded_uses_sender_email(self):
        self._register_sender("client@acme.com", self.client_user)
        email = _make_email(
            self.ga,
            sender_email="client@acme.com",
            subject="Regular email",
            body_text="From: mentioned@somewhere.com in body but not forwarded",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.client, self.client_user)


# ===========================================================================
# Mapping recording (learning)
# ===========================================================================

class MappingRecordingTests(RoutingTestMixin, TestCase):

    def test_successful_route_creates_sender_project_mapping(self):
        self._register_sender("client@acme.com", self.client_user)
        email = _make_email(self.ga)
        EmailRoutingService.route_email(email)
        mapping = SenderProjectMapping.objects.filter(
            sender_email="client@acme.com", project=self.project,
        )
        self.assertTrue(mapping.exists())
        self.assertEqual(mapping.first().confidence, MappingConfidence.AUTO)

    def test_repeated_routes_increment_times_used(self):
        self._register_sender("client@acme.com", self.client_user)
        e1 = _make_email(self.ga)
        EmailRoutingService.route_email(e1)
        e2 = _make_email(self.ga, message_id="msg-002", thread_id="thread-002")
        EmailRoutingService.route_email(e2)
        mapping = SenderProjectMapping.objects.get(
            sender_email="client@acme.com", project=self.project,
        )
        self.assertEqual(mapping.times_used, 2)

    def test_domain_match_does_not_create_mapping(self):
        self._register_sender("other@acme.com", self.client_user)
        email = _make_email(self.ga, sender_email="new@acme.com")
        EmailRoutingService.route_email(email)
        self.assertFalse(
            SenderProjectMapping.objects.filter(sender_email="new@acme.com").exists()
        )


# ===========================================================================
# Finalize — DB persistence
# ===========================================================================

class FinalizeTests(RoutingTestMixin, TestCase):

    def test_routed_email_gets_auto_routed_status(self):
        self._register_sender("client@acme.com", self.client_user)
        email = _make_email(self.ga)
        EmailRoutingService.route_email(email)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.AUTO_ROUTED)
        self.assertEqual(email.routing_strategy, RoutingStrategy.SENDER_MATCH)
        self.assertEqual(email.project_id, self.project.id)
        self.assertEqual(email.client_id, self.client_user.id)

    def test_unrouted_email_gets_unrouted_status(self):
        email = _make_email(self.ga, sender_email="nobody@nowhere.org")
        EmailRoutingService.route_email(email)
        email.refresh_from_db()
        self.assertEqual(email.routing_status, RoutingStatus.UNROUTED)
        self.assertEqual(email.routing_strategy, RoutingStrategy.NONE)

    def test_possible_projects_saved_for_ambiguous(self):
        self._register_sender("client@acme.com", self.client_user)
        p2 = Project.objects.create(
            name="Acme Other",
            created_by=self.owner,
            client=self.client_user,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        email = _make_email(self.ga, subject="Hi", body_text="General message")
        EmailRoutingService.route_email(email)
        email.refresh_from_db()
        self.assertEqual(len(email.possible_projects), 2)
        self.assertIn(self.project.id, email.possible_projects)
        self.assertIn(p2.id, email.possible_projects)


# ===========================================================================
# Strategy cascade order
# ===========================================================================

class CascadeOrderTests(RoutingTestMixin, TestCase):

    def test_sender_match_beats_thread_match(self):
        """When both Strategy A and B would match, A wins (runs first)."""
        self._register_sender("client@acme.com", self.client_user)
        p2 = Project.objects.create(
            name="Thread Project",
            created_by=self.owner,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="thread-parent",
            thread_id="cascade-thread",
            project=p2,
        )
        email = _make_email(
            self.ga,
            sender_email="client@acme.com",
            thread_id="cascade-thread",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.SENDER_MATCH)

    def test_thread_match_beats_code_match(self):
        """When Strategy B matches, C is not tried."""
        from quoting.models import Quote
        p_code = Project.objects.create(
            name="Code Project",
            created_by=self.owner,
            status=ProjectStatusChoices.IN_PROGRESS,
        )
        Quote.objects.create(
            code="QT-77777",
            project=p_code,
            client=self.client_user,
            created_by=self.owner,
        )
        _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="thread-parent-2",
            thread_id="cascade-thread-2",
            project=self.project,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            thread_id="cascade-thread-2",
            subject="Re: QT-77777",
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)
        self.assertEqual(result.strategy, RoutingStrategy.THREAD_MATCH)


# ===========================================================================
# Raw headers format handling (list vs dict)
# ===========================================================================

class RawHeadersFormatTests(RoutingTestMixin, TestCase):

    def test_headers_as_list_format(self):
        email = _make_email(
            self.ga,
            subject="Calendar invite",
            raw_headers=[
                {"name": "Auto-Submitted", "value": "auto-generated"},
            ],
        )
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_headers_as_dict_format(self):
        email = _make_email(
            self.ga,
            subject="Calendar invite",
            raw_headers={"Auto-Submitted": "auto-generated"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_in_reply_to_from_list_headers(self):
        parent = _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="list-hdr-parent",
            project=self.project,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            raw_headers=[{"name": "In-Reply-To", "value": "list-hdr-parent"}],
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)

    def test_in_reply_to_from_dict_headers(self):
        parent = _make_email(
            self.ga,
            sender_email="pm@wearelfb.com",
            message_id="dict-hdr-parent",
            project=self.project,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            raw_headers={"In-Reply-To": "dict-hdr-parent"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertEqual(result.project, self.project)


# ===========================================================================
# Edge cases
# ===========================================================================

class EdgeCaseTests(RoutingTestMixin, TestCase):

    def test_empty_subject_and_body(self):
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject="",
            body_text="",
        )
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.skipped)

    def test_none_subject_and_body(self):
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            subject=None,
            body_text=None,
        )
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.skipped)

    def test_very_long_body_truncated_for_code_scan(self):
        long_body = "x" * 3000 + " QT-11111 " + "y" * 3000
        from quoting.models import Quote
        Quote.objects.create(
            code="QT-11111",
            project=self.project,
            client=self.client_user,
            created_by=self.owner,
        )
        email = _make_email(
            self.ga,
            sender_email="unknown@newco.com",
            body_text=long_body,
        )
        result = EmailRoutingService.route_email(email)
        # Code appears after 2000 char truncation point so should NOT match
        self.assertNotEqual(result.strategy, RoutingStrategy.CODE_MATCH)

    def test_case_insensitive_skip_subject(self):
        email = _make_email(self.ga, subject="AUTOMATIC REPLY: Out")
        result = EmailRoutingService.route_email(email)
        self.assertTrue(result.skipped)

    def test_auto_submitted_no_value_not_skipped(self):
        email = _make_email(
            self.ga,
            raw_headers={"Auto-Submitted": "no"},
        )
        result = EmailRoutingService.route_email(email)
        self.assertFalse(result.skipped)
