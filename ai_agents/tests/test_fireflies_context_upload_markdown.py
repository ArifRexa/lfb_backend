"""
Tests for Fireflies context markdown upload API (Phase 1 Day 5).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_upload_markdown -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from client.models import ClientProfile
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

UPLOAD_URL = reverse("ai_agents:fireflies-context-upload-markdown")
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


class FirefliesContextUploadMarkdownTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Markdown Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.api = APIClient()

    def _multipart(self, *, filename="call.md", content=b"# Discovery\nHello world\n", **extra):
        uploaded = SimpleUploadedFile(filename, content, content_type="text/markdown")
        data = {
            "app_label": "project",
            "content_type": "project",
            "object_id": self.project.id,
            "file": uploaded,
            **extra,
        }
        return data

    def test_unauthenticated_returns_401(self):
        response = self.api.post(UPLOAD_URL, self._multipart(), format="multipart")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_missing_file_returns_400(self):
        self.api.force_authenticate(user=self.staff)
        response = self.api.post(
            UPLOAD_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": self.project.id,
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_txt_extension_returns_400(self):
        self.api.force_authenticate(user=self.staff)
        response = self.api.post(
            UPLOAD_URL,
            self._multipart(filename="notes.txt", content=b"plain text"),
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_empty_file_returns_400(self):
        self.api.force_authenticate(user=self.staff)
        response = self.api.post(
            UPLOAD_URL,
            self._multipart(content=b"   \n"),
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("empty", response.data["detail"].lower())

    def test_happy_path_creates_meeting_and_injection(self):
        self.api.force_authenticate(user=self.staff)
        with patch(
            "integration.tasks.index_fireflies_participants_task.delay"
        ) as mock_index:
            response = self.api.post(
                UPLOAD_URL,
                self._multipart(),
                format="multipart",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("meeting_db_id", response.data)
        self.assertIn("fireflies_id", response.data)
        self.assertIn("injection_id", response.data)
        self.assertTrue(response.data["fireflies_id"].startswith("md-"))

        meeting = FirefliesMeeting.objects.get(pk=response.data["meeting_db_id"])
        self.assertEqual(meeting.ingestion_source, "markdown_upload")
        self.assertEqual(meeting.status, "processed")
        self.assertEqual(meeting.title, "Discovery")
        self.assertEqual(meeting.participants, [])
        self.assertEqual(meeting.recorded_by_id, self.staff.id)
        self.assertIn("Hello world", meeting.transcript_text)

        injection = FirefliesContextInjection.objects.get(
            pk=response.data["injection_id"]
        )
        self.assertEqual(injection.meeting_id, meeting.id)
        self.assertEqual(
            injection.initiation_source,
            FirefliesContextInitiationSource.MARKDOWN,
        )
        self.assertEqual(injection.initiated_by_id, self.staff.id)
        mock_index.assert_called_once_with(meeting.id)

    def test_explicit_title_overrides_heading(self):
        self.api.force_authenticate(user=self.staff)
        with patch("integration.tasks.index_fireflies_participants_task.delay"):
            response = self.api.post(
                UPLOAD_URL,
                self._multipart(title="Custom Title"),
                format="multipart",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        meeting = FirefliesMeeting.objects.get(pk=response.data["meeting_db_id"])
        self.assertEqual(meeting.title, "Custom Title")

    def test_suggestion_api_finds_uploaded_meeting_when_participant_matches(self):
        """
        Markdown upload creates an injection on the target project, so that
        pair is excluded from suggestions. A related project sharing the same
        client should still surface the uploaded meeting after indexing.
        """
        self.api.force_authenticate(user=self.staff)
        with patch("integration.tasks.index_fireflies_participants_task.delay"):
            upload_response = self.api.post(
                UPLOAD_URL,
                self._multipart(),
                format="multipart",
            )
        self.assertEqual(upload_response.status_code, status.HTTP_200_OK)

        meeting = FirefliesMeeting.objects.get(
            pk=upload_response.data["meeting_db_id"]
        )
        meeting.meeting_date = timezone.now() - timedelta(hours=6)
        meeting.save(update_fields=["meeting_date"])

        FirefliesMeetingParticipantIndex.objects.create(
            meeting=meeting,
            participant_name=self.client_user.name,
            participant_email=self.client_user.email,
            participant_key=self.client_user.email.lower(),
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=self.client_user.id,
            match_method=ParticipantMatchMethod.EMAIL_EXACT,
            confidence=1.0,
            meeting_date=meeting.meeting_date,
        )

        other_project = Project.objects.create(
            name="Related Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )

        suggestion = self.api.get(
            SUGGESTIONS_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": other_project.id,
            },
        )
        self.assertEqual(suggestion.status_code, status.HTTP_200_OK)
        self.assertTrue(suggestion.data["has_suggestion"])
        self.assertEqual(suggestion.data["meeting_db_id"], meeting.id)
        self.assertTrue(suggestion.data["fireflies_id"].startswith("md-"))
