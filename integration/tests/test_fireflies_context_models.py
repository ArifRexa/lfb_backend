"""
Tests for Fireflies context injection models (Phase 1 Day 1).

Run:
    uv run python manage.py test integration.tests.test_fireflies_context_models -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from integration.models import (
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesContextInitiationSource,
    FirefliesContextSuggestionDismissal,
    FirefliesMeeting,
    FirefliesMeetingParticipantIndex,
    MatchedEntityType,
    ParticipantMatchMethod,
)
from project.models import Project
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


def _make_meeting(fireflies_id="ff-ctx-001", **overrides):
    defaults = {
        "fireflies_id": fireflies_id,
        "title": "Context Test Meeting",
        "meeting_date": timezone.now(),
        "status": "intake_pending",
    }
    defaults.update(overrides)
    return FirefliesMeeting.objects.create(**defaults)


class FirefliesMeetingIngestionSourceTests(TestCase):
    def test_default_ingestion_source_is_webhook(self):
        meeting = _make_meeting(fireflies_id="ff-ingest-default")
        self.assertEqual(meeting.ingestion_source, "webhook")

    def test_ingestion_source_markdown_upload(self):
        meeting = _make_meeting(
            fireflies_id="ff-ingest-md",
            ingestion_source="markdown_upload",
        )
        meeting.refresh_from_db()
        self.assertEqual(meeting.ingestion_source, "markdown_upload")

    def test_ingestion_source_link_attach(self):
        meeting = _make_meeting(
            fireflies_id="ff-ingest-link",
            ingestion_source="link_attach",
        )
        meeting.refresh_from_db()
        self.assertEqual(meeting.ingestion_source, "link_attach")


class FirefliesContextInjectionModelTests(TestCase):
    def setUp(self):
        self.user = _make_user("andy@example.com", "Andy")
        self.client_user = _make_user(
            "client@example.com", "Client", UserRoleChoices.CLIENT
        )
        self.project = Project.objects.create(
            name="Test Project", client=self.client_user, code="TP-001"
        )
        self.meeting = _make_meeting()
        self.project_ct = ContentType.objects.get_for_model(Project)

    def test_default_status_is_pending(self):
        injection = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=self.project.pk,
            initiation_source=FirefliesContextInitiationSource.LINK,
            initiated_by=self.user,
        )
        self.assertEqual(injection.status, FirefliesContextInjectionStatus.PENDING)

    def test_initiation_source_required(self):
        with self.assertRaises((ValidationError, TypeError)):
            FirefliesContextInjection.objects.create(
                meeting=self.meeting,
                content_type=self.project_ct,
                object_id=self.project.pk,
                initiated_by=self.user,
            )

    def test_initiation_source_choices(self):
        injection = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=self.project.pk,
            initiation_source=FirefliesContextInitiationSource.MARKDOWN,
            initiated_by=self.user,
        )
        self.assertEqual(
            injection.initiation_source,
            FirefliesContextInitiationSource.MARKDOWN,
        )

    def test_unique_meeting_target_constraint(self):
        FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=self.project.pk,
            initiation_source=FirefliesContextInitiationSource.LINK,
            initiated_by=self.user,
        )
        with self.assertRaises(ValidationError):
            FirefliesContextInjection.objects.create(
                meeting=self.meeting,
                content_type=self.project_ct,
                object_id=self.project.pk,
                initiation_source=FirefliesContextInitiationSource.LINK,
                initiated_by=self.user,
            )

    def test_same_meeting_different_targets_allowed(self):
        task_ct = ContentType.objects.get_by_natural_key("project", "task")
        FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=self.project.pk,
            initiation_source=FirefliesContextInitiationSource.LINK,
            initiated_by=self.user,
        )
        injection2 = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=task_ct,
            object_id=999,
            initiation_source=FirefliesContextInitiationSource.LINK,
            initiated_by=self.user,
        )
        self.assertEqual(injection2.object_id, 999)

    def test_json_fields_default_empty(self):
        injection = FirefliesContextInjection.objects.create(
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=self.project.pk,
            initiation_source=FirefliesContextInitiationSource.LINK,
        )
        self.assertEqual(injection.extracted_items, [])
        self.assertEqual(injection.confirmed_items, [])
        self.assertEqual(injection.metadata, {})


class FirefliesMeetingParticipantIndexModelTests(TestCase):
    def setUp(self):
        self.meeting = _make_meeting(fireflies_id="ff-part-index")

    def test_create_index_entry(self):
        entry = FirefliesMeetingParticipantIndex.objects.create(
            meeting=self.meeting,
            participant_name="Nicky",
            participant_email="nicky@example.com",
            participant_key="nicky@example.com",
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=42,
            match_method=ParticipantMatchMethod.EMAIL_EXACT,
            confidence=1.0,
            meeting_date=self.meeting.meeting_date,
        )
        self.assertEqual(entry.confidence, 1.0)
        self.assertEqual(entry.match_method, ParticipantMatchMethod.EMAIL_EXACT)

    def test_unique_participant_index_constraint(self):
        FirefliesMeetingParticipantIndex.objects.create(
            meeting=self.meeting,
            participant_key="nicky@example.com",
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=42,
            match_method=ParticipantMatchMethod.EMAIL_EXACT,
        )
        with self.assertRaises(ValidationError):
            FirefliesMeetingParticipantIndex.objects.create(
                meeting=self.meeting,
                participant_key="nicky@example.com",
                matched_entity_type=MatchedEntityType.CLIENT_USER,
                matched_entity_id=42,
                match_method=ParticipantMatchMethod.EMAIL_EXACT,
            )

    def test_different_entity_same_participant_allowed(self):
        FirefliesMeetingParticipantIndex.objects.create(
            meeting=self.meeting,
            participant_key="nicky@example.com",
            matched_entity_type=MatchedEntityType.CLIENT_USER,
            matched_entity_id=42,
            match_method=ParticipantMatchMethod.EMAIL_EXACT,
        )
        entry2 = FirefliesMeetingParticipantIndex.objects.create(
            meeting=self.meeting,
            participant_key="nicky@example.com",
            matched_entity_type=MatchedEntityType.USER,
            matched_entity_id=7,
            match_method=ParticipantMatchMethod.EMAIL_EXACT,
        )
        self.assertEqual(entry2.matched_entity_id, 7)


class FirefliesContextSuggestionDismissalModelTests(TestCase):
    def setUp(self):
        self.user = _make_user("andy@example.com", "Andy")
        self.meeting = _make_meeting(fireflies_id="ff-dismiss")
        self.project_ct = ContentType.objects.get_for_model(Project)

    def test_create_dismissal(self):
        dismissal = FirefliesContextSuggestionDismissal.objects.create(
            user=self.user,
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=1,
        )
        self.assertEqual(dismissal.user, self.user)

    def test_unique_dismissal_constraint(self):
        FirefliesContextSuggestionDismissal.objects.create(
            user=self.user,
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=1,
        )
        with self.assertRaises(ValidationError):
            FirefliesContextSuggestionDismissal.objects.create(
                user=self.user,
                meeting=self.meeting,
                content_type=self.project_ct,
                object_id=1,
            )

    def test_different_users_same_target_allowed(self):
        user2 = _make_user("yeamin@example.com", "Yeamin")
        FirefliesContextSuggestionDismissal.objects.create(
            user=self.user,
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=1,
        )
        dismissal2 = FirefliesContextSuggestionDismissal.objects.create(
            user=user2,
            meeting=self.meeting,
            content_type=self.project_ct,
            object_id=1,
        )
        self.assertEqual(dismissal2.user, user2)
