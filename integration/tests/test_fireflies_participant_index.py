"""
Tests for Fireflies participant indexing (Phase 1 Day 2).

Run:
    uv run python manage.py test integration.tests.test_fireflies_participant_index -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.utils import timezone

from client.models import ClientMembership, ClientProfile
from integration.models import (
    FirefliesMeeting,
    FirefliesMeetingParticipantIndex,
    MatchedEntityType,
    ParticipantMatchMethod,
)
from integration.services.fireflies_participant_index import FirefliesParticipantIndexService
from integration.tasks import (
    index_fireflies_participants_task,
    process_fireflies_webhook_task,
)
from purchase_order.models import Vendor
from user.constants import UserRoleChoices
from user.models import User


def _make_user(email, name, role=UserRoleChoices.ADMIN, **overrides):
    defaults = {
        "email": email,
        "username": email,
        "name": name,
        "role": role,
    }
    defaults.update(overrides)
    user = User(**defaults)
    user.set_unusable_password()
    user.save()
    return user


def _make_meeting(fireflies_id="ff-idx-001", **overrides):
    defaults = {
        "fireflies_id": fireflies_id,
        "title": "Participant Index Test",
        "meeting_date": timezone.now(),
        "status": "intake_pending",
    }
    defaults.update(overrides)
    return FirefliesMeeting.objects.create(**defaults)


class FirefliesParticipantIndexServiceTests(TestCase):
    def setUp(self):
        self.staff = _make_user("staff@example.com", "Staff Member")
        self.client_owner = _make_user(
            "owner@acme.com",
            "Acme Owner",
            role=UserRoleChoices.CLIENT,
        )
        self.client_profile = ClientProfile.objects.create(
            user=self.client_owner,
            company_name="Acme Corp",
            email="billing@acme.com",
        )
        self.teammate = _make_user(
            "teammate@acme.com",
            "Acme Teammate",
            role=UserRoleChoices.CLIENT,
        )
        ClientMembership.objects.create(
            user=self.teammate,
            client=self.client_profile,
            role="manager",
        )
        self.vendor = Vendor.objects.create(
            name="Print Vendor",
            primary_contact_email="vendor-contact@print.com",
        )

    def test_staff_email_match_creates_index_row(self):
        meeting = _make_meeting(
            participants=[{"name": "Staff Member", "email": "staff@example.com"}],
        )

        indexed = FirefliesParticipantIndexService.index_meeting(meeting.id)

        self.assertEqual(indexed, 1)
        row = FirefliesMeetingParticipantIndex.objects.get(meeting=meeting)
        self.assertEqual(row.matched_entity_type, MatchedEntityType.USER)
        self.assertEqual(row.matched_entity_id, self.staff.id)
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)
        self.assertEqual(row.confidence, 1.0)

    def test_client_profile_email_match(self):
        meeting = _make_meeting(
            participants=[{"name": "Billing", "email": "billing@acme.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.CLIENT_PROFILE,
        )
        self.assertEqual(row.matched_entity_id, self.client_profile.id)
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_client_membership_email_match(self):
        meeting = _make_meeting(
            participants=[{"name": "Teammate", "email": "teammate@acme.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=self.teammate.id,
        )
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_vendor_primary_contact_email_match(self):
        meeting = _make_meeting(
            participants=[
                {"name": "Vendor Rep", "email": "vendor-contact@print.com"},
            ],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.VENDOR,
        )
        self.assertEqual(row.matched_entity_id, self.vendor.id)
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_client_user_email_via_profile_user(self):
        meeting = _make_meeting(
            participants=[{"name": "Owner", "email": "owner@acme.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=self.client_owner.id,
        )
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_multiple_entity_matches_preserved(self):
        self.client_profile.email = self.client_owner.email
        self.client_profile.save(update_fields=["email"])

        meeting = _make_meeting(
            participants=[{"name": "Owner", "email": "owner@acme.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        rows = FirefliesMeetingParticipantIndex.objects.filter(meeting=meeting)
        self.assertEqual(rows.count(), 2)
        entity_types = set(rows.values_list("matched_entity_type", flat=True))
        self.assertEqual(
            entity_types,
            {MatchedEntityType.CLIENT_USER, MatchedEntityType.CLIENT_PROFILE},
        )
        for row in rows:
            self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)
            self.assertEqual(row.confidence, 1.0)

    def test_vendor_email_field_match(self):
        vendor = Vendor.objects.create(
            name="Email Vendor",
            email="orders@vendor.com",
        )
        meeting = _make_meeting(
            participants=[{"name": "Vendor", "email": "orders@vendor.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.VENDOR,
            matched_entity_id=vendor.id,
        )
        self.assertEqual(row.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_unique_first_name_match_creates_staff_row(self):
        meeting = _make_meeting(
            participants=[{"name": "Staff", "email": ""}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        row = FirefliesMeetingParticipantIndex.objects.get(
            meeting=meeting,
            matched_entity_type=MatchedEntityType.USER,
            matched_entity_id=self.staff.id,
        )
        self.assertEqual(row.match_method, ParticipantMatchMethod.FIRST_NAME)

    def test_ambiguous_first_name_skips_first_name_match(self):
        _make_user("john1@example.com", "John Smith")
        _make_user("john2@example.com", "John Doe")

        meeting = _make_meeting(
            participants=[{"name": "John", "email": ""}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        self.assertFalse(
            FirefliesMeetingParticipantIndex.objects.filter(
                meeting=meeting,
                matched_entity_type=MatchedEntityType.USER,
                match_method=ParticipantMatchMethod.FIRST_NAME,
            ).exists()
        )

    def test_fuzzy_tie_creates_no_staff_match(self):
        _make_user("twin1@example.com", "Yeamin Mahmud")
        _make_user("twin2@example.com", "Yeamin Mahmud")

        meeting = _make_meeting(
            participants=[{"name": "Yeamin Mahud", "email": ""}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)

        self.assertFalse(
            FirefliesMeetingParticipantIndex.objects.filter(
                meeting=meeting,
                matched_entity_type=MatchedEntityType.USER,
                match_method=ParticipantMatchMethod.FUZZY,
            ).exists()
        )

    def test_reindex_is_idempotent(self):
        meeting = _make_meeting(
            participants=[{"name": "Staff Member", "email": "staff@example.com"}],
        )

        FirefliesParticipantIndexService.index_meeting(meeting.id)
        FirefliesParticipantIndexService.index_meeting(meeting.id)

        self.assertEqual(
            FirefliesMeetingParticipantIndex.objects.filter(meeting=meeting).count(),
            1,
        )

    def test_empty_participants_creates_no_rows(self):
        meeting = _make_meeting(participants=[], organizer_email="")

        indexed = FirefliesParticipantIndexService.index_meeting(meeting.id)

        self.assertEqual(indexed, 0)
        self.assertEqual(
            FirefliesMeetingParticipantIndex.objects.filter(meeting=meeting).count(),
            0,
        )

    def test_index_task_wraps_service(self):
        meeting = _make_meeting(
            participants=[{"name": "Staff Member", "email": "staff@example.com"}],
        )

        result = index_fireflies_participants_task(meeting.id)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["indexed"], 1)


class FirefliesWebhookParticipantIndexHookTests(TestCase):
    def setUp(self):
        self.staff = _make_user("andy@example.com", "Andy Admin")

    def test_webhook_enqueues_participant_indexing(self):
        with patch(
            "integration.tasks.index_fireflies_participants_task.delay"
        ) as mock_index:
            with patch(
                "integration.tasks.extract_meeting_action_items_task.delay"
            ):
                with patch(
                    "integration.tasks._create_intake_badges_for_meeting"
                ) as mock_intake:
                    mock_intake.return_value = MagicMock(id=1)
                    with patch(
                        "integration.services.FirefliesService.fetch_transcript"
                    ) as mock_fetch:
                        mock_fetch.return_value = {
                            "id": "ff-hook-001",
                            "title": "Hook Test Meeting",
                            "date": None,
                            "meeting_link": None,
                            "duration": 30,
                            "transcript_url": None,
                            "host_email": None,
                            "organizer_email": self.staff.email,
                            "participants": [
                                {
                                    "name": "Andy Admin",
                                    "email": self.staff.email,
                                }
                            ],
                            "speakers": [],
                            "sentences": [],
                            "summary": {
                                "action_items": [],
                                "overview": "test",
                                "short_summary": "test",
                                "topics_discussed": [],
                                "keywords": [],
                            },
                        }
                        result = process_fireflies_webhook_task(
                            meeting_id="ff-hook-001"
                        )

        self.assertEqual(result["status"], "success")
        meeting = FirefliesMeeting.objects.get(fireflies_id="ff-hook-001")
        mock_index.assert_called_once_with(meeting.id)

    def test_webhook_intake_routing_unchanged_when_indexing_hooked(self):
        from integration.models import FirefliesUserConfig
        from project.models import Project

        project = Project.objects.create(
            name="Webhook Project",
            created_by=self.staff,
            code="WH-001",
        )
        FirefliesUserConfig.objects.create(
            user=self.staff,
            needs_intake=False,
            default_project=project,
        )

        with patch(
            "integration.tasks.index_fireflies_participants_task.delay"
        ) as mock_index:
            with patch(
                "integration.tasks.extract_meeting_action_items_task.delay"
            ) as mock_extract:
                with patch(
                    "integration.services.FirefliesService.fetch_transcript"
                ) as mock_fetch:
                    mock_fetch.return_value = {
                        "id": "ff-route-001",
                        "title": "Routing Test",
                        "date": None,
                        "meeting_link": None,
                        "duration": 15,
                        "transcript_url": None,
                        "host_email": None,
                        "organizer_email": self.staff.email,
                        "participants": [],
                        "speakers": [],
                        "sentences": [],
                        "summary": {
                            "action_items": [],
                            "overview": "test",
                            "short_summary": "test",
                            "topics_discussed": [],
                            "keywords": [],
                        },
                    }
                    result = process_fireflies_webhook_task(meeting_id="ff-route-001")

        self.assertEqual(result["status"], "success")
        meeting = FirefliesMeeting.objects.get(fireflies_id="ff-route-001")
        self.assertEqual(meeting.project_id, project.id)
        self.assertEqual(meeting.status, "processing")
        self.assertEqual(meeting.recorded_by_id, self.staff.id)
        mock_index.assert_called_once_with(meeting.id)
        mock_extract.assert_called_once_with(meeting.id)
