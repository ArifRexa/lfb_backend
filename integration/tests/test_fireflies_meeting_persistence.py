"""
Tests for save_meeting_from_parsed_data helper (Phase 1 Day 2).
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.test import TestCase
from django.utils import timezone

from integration.models import FirefliesMeeting
from integration.services.fireflies_meeting_persistence import save_meeting_from_parsed_data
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


class SaveMeetingFromParsedDataTests(TestCase):
    def test_applies_parsed_fields_and_recorded_by(self):
        staff = _make_user("organizer@example.com", "Organizer")
        meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-persist-001",
            title="Old title",
            meeting_date=timezone.now(),
        )
        parsed = {
            "title": "Parsed Title",
            "meeting_date": timezone.now(),
            "meeting_url": "https://fireflies.ai/view/abc",
            "duration_minutes": 42,
            "transcript_text": "Hello world",
            "transcript_json": [{"text": "Hello"}],
            "summary": "Summary text",
            "action_items": ["Do thing"],
            "questions": ["Q1"],
            "topics": ["Topic"],
            "participants": [{"name": "Organizer", "email": staff.email}],
            "organizer_email": staff.email,
            "recording_url": "https://example.com/rec",
        }

        save_meeting_from_parsed_data(meeting, parsed)

        self.assertEqual(meeting.title, "Parsed Title")
        self.assertEqual(meeting.meeting_url, parsed["meeting_url"])
        self.assertEqual(meeting.duration_minutes, 42)
        self.assertEqual(meeting.transcript_text, "Hello world")
        self.assertEqual(meeting.transcript_json, parsed["transcript_json"])
        self.assertEqual(meeting.summary, "Summary text")
        self.assertEqual(meeting.action_items, ["Do thing"])
        self.assertEqual(meeting.questions, ["Q1"])
        self.assertEqual(meeting.topics, ["Topic"])
        self.assertEqual(meeting.participants, parsed["participants"])
        self.assertEqual(meeting.organizer_email, staff.email)
        self.assertEqual(meeting.recording_url, "https://example.com/rec")
        self.assertEqual(meeting.recorded_by_id, staff.id)

    def test_does_not_clear_recorded_by_when_organizer_unmatched(self):
        staff = _make_user("existing@example.com", "Existing")
        meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-persist-002",
            title="Keep recorded_by",
            meeting_date=timezone.now(),
            recorded_by=staff,
        )

        save_meeting_from_parsed_data(
            meeting,
            {"organizer_email": "unknown@example.com"},
        )

        self.assertEqual(meeting.recorded_by_id, staff.id)
