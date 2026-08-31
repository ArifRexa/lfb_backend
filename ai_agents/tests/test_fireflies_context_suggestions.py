"""
Tests for Fireflies context suggestion API (Phase 1 Day 3).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_suggestions -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from ai_agents.models import Badge, BadgeType
from client.models import ClientProfile, Order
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
from project.constants import TaskStatusChoices
from project.models import Project, Task
from quoting.models import Proposal
from user.constants import UserRoleChoices
from user.models import User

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


def _make_meeting(*, fireflies_id, meeting_date, title="Suggestion Test Meeting"):
    return FirefliesMeeting.objects.create(
        fireflies_id=fireflies_id,
        title=title,
        meeting_date=meeting_date,
        status="intake_pending",
    )


def _index_client_participant(meeting, client_user, *, name="Acme Client"):
    FirefliesMeetingParticipantIndex.objects.create(
        meeting=meeting,
        participant_name=name,
        participant_email=client_user.email,
        participant_key=client_user.email.lower(),
        matched_entity_type=MatchedEntityType.CLIENT_USER,
        matched_entity_id=client_user.id,
        match_method=ParticipantMatchMethod.EMAIL_EXACT,
        confidence=1.0,
        meeting_date=meeting.meeting_date,
    )


class FirefliesContextSuggestionsAPITests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Acme Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.api = APIClient()

    def _get(self, **params):
        return self.api.get(SUGGESTIONS_URL, params)

    def test_happy_path_returns_suggestion_for_matching_project_client(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-001",
            meeting_date=timezone.now() - timedelta(hours=24),
        )
        _index_client_participant(meeting, self.client_user)

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["has_suggestion"])
        self.assertEqual(response.data["meeting_db_id"], meeting.id)
        self.assertEqual(response.data["fireflies_id"], meeting.fireflies_id)
        self.assertEqual(response.data["title"], meeting.title)
        self.assertEqual(
            response.data["matched_participant_email"],
            self.client_user.email,
        )

    def test_meeting_older_than_48h_returns_false(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-old",
            meeting_date=timezone.now() - timedelta(hours=49),
        )
        _index_client_participant(meeting, self.client_user)

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["has_suggestion"])

    def test_existing_injection_excludes_meeting(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-injected",
            meeting_date=timezone.now() - timedelta(hours=12),
        )
        _index_client_participant(meeting, self.client_user)
        project_ct = ContentType.objects.get_for_model(Project)
        FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.CONFIRMED,
            initiation_source=FirefliesContextInitiationSource.LINK,
        )

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["has_suggestion"])

    def test_dismissal_excludes_meeting_for_requesting_user(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-dismissed",
            meeting_date=timezone.now() - timedelta(hours=6),
        )
        _index_client_participant(meeting, self.client_user)
        project_ct = ContentType.objects.get_for_model(Project)
        FirefliesContextSuggestionDismissal.objects.create(
            user=self.staff,
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
        )

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["has_suggestion"])

    def test_dismissal_does_not_affect_other_users(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-other-user",
            meeting_date=timezone.now() - timedelta(hours=6),
        )
        _index_client_participant(meeting, self.client_user)
        other_staff = _make_staff()
        project_ct = ContentType.objects.get_for_model(Project)
        FirefliesContextSuggestionDismissal.objects.create(
            user=other_staff,
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
        )

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["has_suggestion"])

    def test_unauthenticated_returns_401(self):
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_client_user_returns_403(self):
        self.api.force_authenticate(user=self.client_user)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_invalid_content_type_returns_400(self):
        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="not_a_model",
            object_id=self.project.id,
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_returns_most_recent_matching_meeting_only(self):
        older = _make_meeting(
            fireflies_id="ff-suggest-older",
            meeting_date=timezone.now() - timedelta(hours=30),
            title="Older Meeting",
        )
        newer = _make_meeting(
            fireflies_id="ff-suggest-newer",
            meeting_date=timezone.now() - timedelta(hours=10),
            title="Newer Meeting",
        )
        _index_client_participant(older, self.client_user)
        _index_client_participant(newer, self.client_user)

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["has_suggestion"])
        self.assertEqual(response.data["meeting_db_id"], newer.id)
        self.assertEqual(response.data["title"], "Newer Meeting")

    def test_pending_injection_also_excludes_meeting(self):
        meeting = _make_meeting(
            fireflies_id="ff-suggest-pending",
            meeting_date=timezone.now() - timedelta(hours=8),
        )
        _index_client_participant(meeting, self.client_user)
        project_ct = ContentType.objects.get_for_model(Project)
        FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.PENDING,
            initiation_source=FirefliesContextInitiationSource.LINK,
        )

        self.api.force_authenticate(user=self.staff)
        response = self._get(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data["has_suggestion"])


class FirefliesContextSuggestionsTargetHappyPathTests(TestCase):
    """
    HTTP happy-path coverage for each Phase 1 supported suggestion target.

    Shared fixture: one recent meeting indexed to the project's client user.
    Each test hits GET suggestions for a different target type and asserts a match.
    """

    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Target Coverage Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.task = Task.objects.create(
            name="Target Coverage Task",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        self.badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            description="Target coverage badge on project",
            rule_key="fireflies_context_suggest_coverage",
            content_type=project_ct,
            object_id=self.project.id,
            owner=self.staff,
        )
        self.order = Order.objects.create(
            client=self.client_user,
            project=self.project,
            status="pending",
        )
        self.proposal = Proposal.objects.create(
            client=self.client_user,
            client_email=self.client_user.email,
            title="Target Coverage Proposal",
        )
        self.meeting = _make_meeting(
            fireflies_id=f"ff-suggest-target-{_uid()}",
            meeting_date=timezone.now() - timedelta(hours=12),
            title="Target Coverage Meeting",
        )
        _index_client_participant(self.meeting, self.client_user)
        self.api = APIClient()
        self.api.force_authenticate(user=self.staff)

    def _assert_suggestion_for(self, *, app_label, content_type, object_id):
        response = self.api.get(
            SUGGESTIONS_URL,
            {
                "app_label": app_label,
                "content_type": content_type,
                "object_id": object_id,
            },
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["has_suggestion"])
        self.assertEqual(response.data["meeting_db_id"], self.meeting.id)
        self.assertEqual(response.data["fireflies_id"], self.meeting.fireflies_id)
        self.assertEqual(
            response.data["matched_participant_email"],
            self.client_user.email,
        )
        return response

    def test_happy_path_badge_parent_project_client(self):
        self._assert_suggestion_for(
            app_label="ai_agents",
            content_type="badge",
            object_id=self.badge.id,
        )

    def test_happy_path_task_via_project_client(self):
        self._assert_suggestion_for(
            app_label="project",
            content_type="task",
            object_id=self.task.id,
        )

    def test_happy_path_project_client(self):
        self._assert_suggestion_for(
            app_label="project",
            content_type="project",
            object_id=self.project.id,
        )

    def test_happy_path_customer_order_client(self):
        self._assert_suggestion_for(
            app_label="client",
            content_type="order",
            object_id=self.order.id,
        )

    def test_happy_path_quoting_proposal_client(self):
        self._assert_suggestion_for(
            app_label="quoting",
            content_type="proposal",
            object_id=self.proposal.id,
        )
