"""
Tests for Fireflies context attach-link and dismiss APIs (Phase 1 Day 4).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_attach_link -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from client.models import ClientProfile
from ai_agents.services.fireflies_context_attach import FirefliesContextAttachService
from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInitiationSource,
    FirefliesMeeting,
    FirefliesMeetingParticipantIndex,
    MatchedEntityType,
    ParticipantMatchMethod,
)
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User

ATTACH_URL = reverse("ai_agents:fireflies-context-attach-link")
DISMISS_URL = reverse("ai_agents:fireflies-context-dismiss")
SUGGESTIONS_URL = reverse("ai_agents:fireflies-context-suggestions")

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_staff():
    uid = _uid()
    return User.objects.create_user(
        email=f"staff_{uid}@example.com",
        username=f"staff_{uid}",
        name=f"Staff {uid}",
        password="Password123",
        role=UserRoleChoices.ADMIN,
        is_active=True,
    )


def _make_client_user(name="Acme Client"):
    uid = _uid()
    user = User.objects.create_user(
        email=f"client_{uid}@acme.com",
        username=f"client_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )
    ClientProfile.objects.create(
        user=user,
        company_name="Acme Corp",
        email=user.email,
    )
    return user


def _make_meeting(*, fireflies_id, title="Attach Test Meeting", **overrides):
    defaults = {
        "fireflies_id": fireflies_id,
        "title": title,
        "meeting_date": timezone.now() - timedelta(hours=12),
        "status": "intake_pending",
        "ingestion_source": "webhook",
    }
    defaults.update(overrides)
    return FirefliesMeeting.objects.create(**defaults)


def _index_client_participant(meeting, client_user):
    FirefliesMeetingParticipantIndex.objects.create(
        meeting=meeting,
        participant_name=client_user.name,
        participant_email=client_user.email,
        participant_key=client_user.email.lower(),
        matched_entity_type=MatchedEntityType.CLIENT_USER,
        matched_entity_id=client_user.id,
        match_method=ParticipantMatchMethod.EMAIL_EXACT,
        confidence=1.0,
        meeting_date=meeting.meeting_date,
    )


class FirefliesContextAttachLinkTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Attach Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.api = APIClient()
        self.api.force_authenticate(user=self.staff)
        self.target_payload = {
            "app_label": "project",
            "content_type": "project",
            "object_id": self.project.id,
        }

    def _attach(self, **extra):
        with patch("integration.tasks.index_fireflies_participants_task.delay") as mock_index:
            with patch(
                "integration.tasks.extract_fireflies_context_injection_task.delay",
            ) as mock_extract:
                response = self.api.post(
                    ATTACH_URL,
                    {**self.target_payload, **extra},
                    format="json",
                )
        return response, mock_index, mock_extract

    def test_attach_with_existing_meeting_db_id(self):
        meeting = _make_meeting(fireflies_id="ff-attach-db-001")

        response, mock_index, _ = self._attach(meeting_db_id=meeting.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        self.assertEqual(response.data["fireflies_id"], meeting.fireflies_id)
        injection = FirefliesContextInjection.objects.get(pk=response.data["injection_id"])
        self.assertEqual(injection.meeting_id, meeting.id)
        self.assertEqual(injection.initiation_source, FirefliesContextInitiationSource.LINK)
        self.assertEqual(injection.initiated_by_id, self.staff.id)
        mock_index.assert_called_once_with(meeting.id)

    def test_attach_with_existing_fireflies_id(self):
        meeting = _make_meeting(fireflies_id="ff-attach-ff-001")

        response, mock_index, _ = self._attach(fireflies_id=meeting.fireflies_id)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        mock_index.assert_called_once_with(meeting.id)

    @patch("integration.services.FirefliesService.fetch_transcript")
    def test_attach_fetches_when_fireflies_id_missing(self, mock_fetch):
        mock_fetch.return_value = {
            "id": "ff-attach-fetch-001",
            "title": "Fetched Meeting",
            "date": None,
            "meeting_link": "https://app.fireflies.ai/view/abc",
            "duration": 20,
            "transcript_url": None,
            "host_email": None,
            "organizer_email": self.staff.email,
            "participants": [],
            "speakers": [],
            "sentences": [],
            "summary": {
                "action_items": [],
                "overview": "fetched",
                "short_summary": "fetched",
                "topics_discussed": [],
                "keywords": [],
            },
        }

        response, mock_index, _ = self._attach(fireflies_id="ff-attach-fetch-001")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        meeting = FirefliesMeeting.objects.get(fireflies_id="ff-attach-fetch-001")
        self.assertEqual(meeting.ingestion_source, "link_attach")
        self.assertEqual(meeting.status, "processed")
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        mock_fetch.assert_called_once_with("ff-attach-fetch-001")
        mock_index.assert_called_once_with(meeting.id)

    def test_duplicate_attach_is_idempotent(self):
        meeting = _make_meeting(fireflies_id="ff-attach-dup-001")

        response1, _, _ = self._attach(meeting_db_id=meeting.id)
        response2, _, _ = self._attach(meeting_db_id=meeting.id)

        self.assertEqual(response1.status_code, status.HTTP_200_OK)
        self.assertEqual(response2.status_code, status.HTTP_200_OK)
        self.assertEqual(response1.data["injection_id"], response2.data["injection_id"])
        self.assertEqual(
            FirefliesContextInjection.objects.filter(
                meeting=meeting,
                object_id=self.project.id,
            ).count(),
            1,
        )

    @patch("integration.services.FirefliesService.fetch_transcript")
    def test_meeting_url_parses_and_attaches(self, mock_fetch):
        mock_fetch.return_value = {
            "id": "ff-url-parse-001",
            "title": "URL Meeting",
            "date": None,
            "meeting_link": "https://app.fireflies.ai/view/ff-url-parse-001",
            "duration": 10,
            "transcript_url": None,
            "host_email": None,
            "organizer_email": self.staff.email,
            "participants": [],
            "speakers": [],
            "sentences": [],
            "summary": {
                "action_items": [],
                "overview": "url",
                "short_summary": "url",
                "topics_discussed": [],
                "keywords": [],
            },
        }

        response, mock_index, mock_extract = self._attach(
            meeting_url="https://app.fireflies.ai/view/ff-url-parse-001",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_fetch.assert_called_once_with("ff-url-parse-001")
        mock_index.assert_called_once()
        mock_extract.assert_called_once()

    @patch("integration.services.FirefliesService.fetch_transcript")
    def test_meeting_url_parses_slug_with_ulid_suffix(self, mock_fetch):
        fireflies_id = "01M150Z4CCS2HDT9Q1P2GC501A"
        mock_fetch.return_value = {
            "id": fireflies_id,
            "title": "Website feedback review",
            "date": None,
            "meeting_link": (
                "https://app.fireflies.ai/view/"
                f"Website-feedback-review::{fireflies_id}"
            ),
            "duration": 10,
            "transcript_url": None,
            "host_email": None,
            "organizer_email": self.staff.email,
            "participants": [],
            "speakers": [],
            "sentences": [],
            "summary": {
                "action_items": [],
                "overview": "url",
                "short_summary": "url",
                "topics_discussed": [],
                "keywords": [],
            },
        }

        response, mock_index, mock_extract = self._attach(
            meeting_url=(
                "https://app.fireflies.ai/view/"
                f"Website-feedback-review::{fireflies_id}"
            ),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_fetch.assert_called_once_with(fireflies_id)
        mock_index.assert_called_once()
        mock_extract.assert_called_once()

    def test_parse_fireflies_id_from_url_slug_with_ulid_suffix(self):
        parsed = FirefliesContextAttachService.parse_fireflies_id_from_url(
            "https://app.fireflies.ai/view/Website-feedback-review::01M150Z4CCS2HDT9Q1P2GC501A"
        )
        self.assertEqual(parsed, "01M150Z4CCS2HDT9Q1P2GC501A")

    def test_from_proactive_sets_initiation_source(self):
        meeting = _make_meeting(fireflies_id="ff-attach-proactive-001")

        response, mock_index, mock_extract = self._attach(
            meeting_db_id=meeting.id,
            from_proactive=True,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        injection = FirefliesContextInjection.objects.get(pk=response.data["injection_id"])
        self.assertEqual(
            injection.initiation_source,
            FirefliesContextInitiationSource.PROACTIVE,
        )
        mock_extract.assert_called_once()

    def test_attach_does_not_trigger_legacy_intake_or_extraction(self):
        meeting = _make_meeting(fireflies_id="ff-attach-no-intake-001")

        with patch("integration.tasks.index_fireflies_participants_task.delay"):
            with patch("integration.tasks.extract_fireflies_context_injection_task.delay"):
                with patch("integration.tasks.extract_meeting_action_items_task.delay") as mock_extract:
                    with patch(
                        "integration.tasks._create_intake_badges_for_meeting"
                    ) as mock_intake:
                        response = self.api.post(
                            ATTACH_URL,
                            {**self.target_payload, "meeting_db_id": meeting.id},
                            format="json",
                        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_extract.assert_not_called()
        mock_intake.assert_not_called()
        meeting.refresh_from_db()
        self.assertEqual(meeting.status, "intake_pending")


class FirefliesContextDismissTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.other_staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Dismiss Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.meeting = _make_meeting(
            fireflies_id="ff-dismiss-001",
            meeting_date=timezone.now() - timedelta(hours=6),
        )
        _index_client_participant(self.meeting, self.client_user)
        self.api = APIClient()
        self.target_payload = {
            "app_label": "project",
            "content_type": "project",
            "object_id": self.project.id,
            "meeting_db_id": self.meeting.id,
        }

    def test_dismiss_hides_suggestion_for_user(self):
        self.api.force_authenticate(user=self.staff)
        dismiss_response = self.api.post(DISMISS_URL, self.target_payload, format="json")
        self.assertEqual(dismiss_response.status_code, status.HTTP_200_OK)

        suggestion_response = self.api.get(
            SUGGESTIONS_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": self.project.id,
            },
        )
        self.assertEqual(suggestion_response.status_code, status.HTTP_200_OK)
        self.assertFalse(suggestion_response.data["has_suggestion"])

    def test_dismiss_does_not_affect_other_users(self):
        self.api.force_authenticate(user=self.staff)
        self.api.post(DISMISS_URL, self.target_payload, format="json")

        self.api.force_authenticate(user=self.other_staff)
        suggestion_response = self.api.get(
            SUGGESTIONS_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": self.project.id,
            },
        )
        self.assertEqual(suggestion_response.status_code, status.HTTP_200_OK)
        self.assertTrue(suggestion_response.data["has_suggestion"])
