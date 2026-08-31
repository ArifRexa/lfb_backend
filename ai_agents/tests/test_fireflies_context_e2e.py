"""
End-to-end Phase 1 Fireflies context injection flows (Day 7).

Covers:
  - Webhook (mocked) → participant index → proactive suggestion
  - Markdown upload → index → suggestion (related project)
  - Link attach → injection + index → suggestion on related project
  - Dismiss suppresses suggestion for requesting user

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_e2e -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import timedelta
from unittest.mock import MagicMock, patch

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
)
from integration.services.fireflies_participant_index import (
    FirefliesParticipantIndexService,
)
from integration.tasks import process_fireflies_webhook_task
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User

SUGGESTIONS_URL = reverse("ai_agents:fireflies-context-suggestions")
ATTACH_URL = reverse("ai_agents:fireflies-context-attach-link")
DISMISS_URL = reverse("ai_agents:fireflies-context-dismiss")
UPLOAD_URL = reverse("ai_agents:fireflies-context-upload-markdown")

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_staff():
    uid = _uid()
    return User.objects.create_user(
        email=f"staff_e2e_{uid}@example.com",
        username=f"staff_e2e_{uid}",
        name=f"Staff E2E {uid}",
        password="Password123",
        role=UserRoleChoices.ADMIN,
        is_active=True,
    )


def _make_client_user(name="E2E Client"):
    uid = _uid()
    user = User.objects.create_user(
        email=f"client_e2e_{uid}@acme.com",
        username=f"client_e2e_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
        is_active=True,
    )
    ClientProfile.objects.create(
        user=user,
        company_name="Acme E2E",
        email=user.email,
    )
    return user


def _transcript_payload(*, fireflies_id, organizer_email, participants):
    return {
        "id": fireflies_id,
        "title": "E2E Meeting",
        "date": None,
        "meeting_link": None,
        "duration": 30,
        "transcript_url": None,
        "host_email": None,
        "organizer_email": organizer_email,
        "participants": participants,
        "speakers": [],
        "sentences": [
            {
                "index": 0,
                "speaker_name": "Client",
                "text": "Let's confirm the restock.",
                "start_time": 0,
                "end_time": 1,
            }
        ],
        "summary": {
            "action_items": [],
            "overview": "e2e",
            "short_summary": "e2e",
            "topics_discussed": [],
            "keywords": [],
        },
    }


class FirefliesContextE2ETests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="E2E Project",
            code=f"E2E{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.related_project = Project.objects.create(
            name="E2E Related Project",
            code=f"E2ER{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.api = APIClient()
        self.api.force_authenticate(user=self.staff)

    def _get_suggestion(self, project):
        return self.api.get(
            SUGGESTIONS_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": project.id,
            },
        )

    def test_webhook_index_suggestion_flow(self):
        """Webhook ingest → participant index → suggestion on project."""
        fireflies_id = "ff-e2e-webhook-001"
        participants = [
            {"name": self.client_user.name, "email": self.client_user.email},
        ]

        def _run_index(meeting_id):
            return FirefliesParticipantIndexService.index_meeting(meeting_id)

        with patch(
            "integration.tasks.index_fireflies_participants_task.delay",
            side_effect=_run_index,
        ):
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
                        mock_fetch.return_value = _transcript_payload(
                            fireflies_id=fireflies_id,
                            organizer_email=self.staff.email,
                            participants=participants,
                        )
                        result = process_fireflies_webhook_task(
                            meeting_id=fireflies_id
                        )

        self.assertEqual(result["status"], "success")
        meeting = FirefliesMeeting.objects.get(fireflies_id=fireflies_id)
        meeting.meeting_date = timezone.now() - timedelta(hours=12)
        meeting.save(update_fields=["meeting_date"])
        FirefliesMeetingParticipantIndex.objects.filter(meeting=meeting).update(
            meeting_date=meeting.meeting_date
        )

        self.assertTrue(
            FirefliesMeetingParticipantIndex.objects.filter(
                meeting=meeting,
                matched_entity_type=MatchedEntityType.CLIENT_USER,
                matched_entity_id=self.client_user.id,
            ).exists()
        )

        response = self._get_suggestion(self.project)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["has_suggestion"])
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        self.assertEqual(response.data["fireflies_id"], fireflies_id)

    def test_markdown_upload_index_suggestion_flow(self):
        """
        Markdown upload creates injection on target project (excluded from
        suggestions there). After indexing a participant match, a related
        project with the same client still gets a proactive suggestion.
        """
        uploaded = SimpleUploadedFile(
            "e2e.md",
            b"# E2E Discovery\nDiscussed restock with client.\n",
            content_type="text/markdown",
        )

        def _run_index(meeting_id):
            meeting = FirefliesMeeting.objects.get(pk=meeting_id)
            meeting.participants = [
                {"name": self.client_user.name, "email": self.client_user.email},
            ]
            meeting.meeting_date = timezone.now() - timedelta(hours=4)
            meeting.save(update_fields=["participants", "meeting_date"])
            return FirefliesParticipantIndexService.index_meeting(meeting_id)

        with patch(
            "integration.tasks.index_fireflies_participants_task.delay",
            side_effect=_run_index,
        ):
            response = self.api.post(
                UPLOAD_URL,
                {
                    "app_label": "project",
                    "content_type": "project",
                    "object_id": self.project.id,
                    "file": uploaded,
                },
                format="multipart",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["fireflies_id"].startswith("md-"))
        meeting = FirefliesMeeting.objects.get(pk=response.data["meeting_db_id"])
        self.assertEqual(meeting.ingestion_source, "markdown_upload")
        self.assertTrue(
            FirefliesContextInjection.objects.filter(
                meeting=meeting,
                object_id=self.project.id,
                initiation_source=FirefliesContextInitiationSource.MARKDOWN,
            ).exists()
        )
        self.assertTrue(
            FirefliesMeetingParticipantIndex.objects.filter(
                meeting=meeting,
                matched_entity_id=self.client_user.id,
            ).exists()
        )

        # Target project has injection → no suggestion
        blocked = self._get_suggestion(self.project)
        self.assertFalse(blocked.data["has_suggestion"])

        # Related project with same client → suggestion
        suggested = self._get_suggestion(self.related_project)
        self.assertEqual(suggested.status_code, status.HTTP_200_OK)
        self.assertTrue(suggested.data["has_suggestion"])
        self.assertEqual(suggested.data["meeting_db_id"], meeting.id)

    def test_link_attach_index_suggestion_flow(self):
        """Link attach creates injection + indexes; related project gets suggestion."""
        meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-e2e-link-001",
            title="Link Attach Meeting",
            meeting_date=timezone.now() - timedelta(hours=8),
            status="intake_pending",
            ingestion_source="webhook",
            participants=[
                {"name": self.client_user.name, "email": self.client_user.email},
            ],
        )

        def _run_index(meeting_id):
            return FirefliesParticipantIndexService.index_meeting(meeting_id)

        with patch(
            "integration.tasks.index_fireflies_participants_task.delay",
            side_effect=_run_index,
        ):
            response = self.api.post(
                ATTACH_URL,
                {
                    "app_label": "project",
                    "content_type": "project",
                    "object_id": self.project.id,
                    "meeting_db_id": meeting.id,
                },
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        self.assertTrue(
            FirefliesContextInjection.objects.filter(
                meeting=meeting,
                object_id=self.project.id,
                initiation_source=FirefliesContextInitiationSource.LINK,
            ).exists()
        )
        self.assertTrue(
            FirefliesMeetingParticipantIndex.objects.filter(
                meeting=meeting,
                matched_entity_id=self.client_user.id,
            ).exists()
        )

        blocked = self._get_suggestion(self.project)
        self.assertFalse(blocked.data["has_suggestion"])

        suggested = self._get_suggestion(self.related_project)
        self.assertTrue(suggested.data["has_suggestion"])
        self.assertEqual(suggested.data["meeting_db_id"], meeting.id)

    def test_dismiss_suppresses_suggestion(self):
        """After dismiss, requesting user no longer sees the suggestion."""
        fireflies_id = "ff-e2e-dismiss-001"
        participants = [
            {"name": self.client_user.name, "email": self.client_user.email},
        ]

        def _run_index(meeting_id):
            return FirefliesParticipantIndexService.index_meeting(meeting_id)

        with patch(
            "integration.tasks.index_fireflies_participants_task.delay",
            side_effect=_run_index,
        ):
            with patch("integration.tasks.extract_meeting_action_items_task.delay"):
                with patch(
                    "integration.tasks._create_intake_badges_for_meeting",
                    return_value=MagicMock(id=1),
                ):
                    with patch(
                        "integration.services.FirefliesService.fetch_transcript",
                        return_value=_transcript_payload(
                            fireflies_id=fireflies_id,
                            organizer_email=self.staff.email,
                            participants=participants,
                        ),
                    ):
                        process_fireflies_webhook_task(meeting_id=fireflies_id)

        meeting = FirefliesMeeting.objects.get(fireflies_id=fireflies_id)
        meeting.meeting_date = timezone.now() - timedelta(hours=3)
        meeting.save(update_fields=["meeting_date"])
        FirefliesMeetingParticipantIndex.objects.filter(meeting=meeting).update(
            meeting_date=meeting.meeting_date
        )

        before = self._get_suggestion(self.project)
        self.assertTrue(before.data["has_suggestion"])

        dismiss = self.api.post(
            DISMISS_URL,
            {
                "app_label": "project",
                "content_type": "project",
                "object_id": self.project.id,
                "meeting_db_id": meeting.id,
            },
            format="json",
        )
        self.assertEqual(dismiss.status_code, status.HTTP_200_OK)

        after = self._get_suggestion(self.project)
        self.assertFalse(after.data["has_suggestion"])

        # Other staff still sees it
        other = _make_staff()
        self.api.force_authenticate(user=other)
        other_view = self._get_suggestion(self.project)
        self.assertTrue(other_view.data["has_suggestion"])
