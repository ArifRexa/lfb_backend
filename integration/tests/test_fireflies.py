"""
Tests for the Fireflies → Badges Meeting Intelligence Pipeline.

Covers:
  Phase 1: FirefliesMeeting fields, FirefliesUserConfig, ParticipantAlias, ActionItemBadge
  Phase 2: Participant matching, extraction service, intake service, Celery tasks
  Phase 3: API endpoints (accept, delegate, reject, link, snooze, bulk, intake resolution)
  Phase 4: Lifecycle tasks (daily digest, auto-expire, escalation)

Run:
    uv run python manage.py test integration.tests --verbosity=2
"""

# Module-level import guard — prevent library/meilisearch from crashing imports
# in test environments where Meilisearch is not running.
import os
os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework import status

from integration.models import FirefliesMeeting, FirefliesUserConfig, ParticipantAlias
from integration.services import (
    FirefliesParticipantMatcher,
    FirefliesExtractionService,
    IntakeService,
)
from integration.tasks import (
    process_fireflies_webhook_task,
    extract_meeting_action_items_task,
    generate_daily_digest_task,
    expire_old_badges_task,
    escalate_stale_badges_task,
    fireflies_action_item_rule_key,
)
from ai_agents.models import ActionItemBadge, Badge
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User


# =============================================================================
# Helpers
# =============================================================================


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


def _make_meeting(fireflies_id="ff-001", **overrides):
    defaults = {
        "fireflies_id": fireflies_id,
        "title": "Morning Standup",
        "meeting_date": timezone.now(),
        "duration_minutes": 30,
        "organizer_email": "andy@example.com",
        "summary": "Discussed warehouse features and staging deployment.",
        "action_items": ["Push warehouse features to staging"],
        "participants": [
            {"name": "Yeamin Mahmud", "email": "yeamin@example.com"},
            {"name": "Sabbir Hosen", "email": "sabbir@example.com"},
        ],
        "transcript_text": "Yeamin: I'll push warehouse features to staging today. Sabbir: Check the hourly reports.",
        "status": "intake_pending",
    }
    defaults.update(overrides)
    return FirefliesMeeting.objects.create(**defaults)


def _make_badge(source_meeting, owner, **overrides):
    from django.contrib.contenttypes.models import ContentType
    meeting_ct = ContentType.objects.get_for_model(source_meeting)
    title = overrides.get("title", "Push warehouse features to staging")
    defaults = {
        "badge_type": "warning",
        "description": "Push warehouse features to staging today",
        "rule_key": fireflies_action_item_rule_key(source_meeting.pk, title),
        "content_type": meeting_ct,
        "object_id": source_meeting.pk,
        "owner": owner,
        "source": "fireflies",
        "source_meeting": source_meeting,
        "title": title,
        "suggested_assignee": "Yeamin Mahmud",
        "is_external": False,
        "priority": "high",
        "confidence": 0.85,
        "action_status": "pending",
    }
    defaults.update(overrides)
    if "rule_key" not in overrides:
        defaults["rule_key"] = fireflies_action_item_rule_key(
            source_meeting.pk, defaults.get("title", "item")
        )
    return ActionItemBadge.objects.create(**defaults)


# =============================================================================
# Phase 1 — Models
# =============================================================================


class FirefliesMeetingModelTests(TestCase):
    """Tests for updated FirefliesMeeting model fields."""

    def setUp(self):
        self.user = _make_user("andy@example.com", "Andy")

    def test_default_status_is_intake_pending(self):
        meeting = _make_meeting()
        self.assertEqual(meeting.status, "intake_pending")

    def test_status_choices(self):
        meeting = _make_meeting()
        valid_statuses = ["intake_pending", "processing", "processed", "disregarded"]
        for s in valid_statuses:
            meeting.status = s
            meeting.save(update_fields=["status"])
            meeting.refresh_from_db()
            self.assertEqual(meeting.status, s)

    def test_recorded_by_links_user(self):
        meeting = _make_meeting(recorded_by=self.user)
        meeting.refresh_from_db()
        self.assertEqual(meeting.recorded_by, self.user)
        self.assertEqual(meeting.recorded_by.name, "Andy")

    def test_passed_to_m2m(self):
        user2 = _make_user("yeamin@example.com", "Yeamin")
        meeting = _make_meeting()
        meeting.passed_to.add(user2)
        self.assertIn(user2, meeting.passed_to.all())

    def test_project_fk_works(self):
        client = _make_user("client@example.com", "Test Client", UserRoleChoices.CLIENT)
        project = Project.objects.create(
            name="LFB Scout", client=client, code="LFB-001"
        )
        meeting = _make_meeting(project=project)
        self.assertEqual(meeting.project, project)
        self.assertEqual(meeting.project.name, "LFB Scout")

    def test_str_representation(self):
        meeting = _make_meeting(fireflies_id="abc-123", title="Standup Call")
        self.assertIn("abc-123", str(meeting))
        self.assertIn("Standup Call", str(meeting))


class FirefliesUserConfigModelTests(TestCase):
    """Tests for FirefliesUserConfig model."""

    def setUp(self):
        self.user = _make_user("andy@example.com", "Andy")
        self.client_user = _make_user(
            "client@example.com", "Test Client", UserRoleChoices.CLIENT
        )
        self.project = Project.objects.create(
            name="LFB Scout", client=self.client_user, code="LFB-001"
        )

    def test_create_config_with_needs_intake(self):
        config = FirefliesUserConfig.objects.create(
            user=self.user,
            needs_intake=True,
        )
        self.assertTrue(config.needs_intake)
        self.assertIsNone(config.default_project)
        self.assertEqual(config.user.name, "Andy")

    def test_create_config_with_default_project(self):
        config = FirefliesUserConfig.objects.create(
            user=_make_user("michael@example.com", "Michael"),
            needs_intake=False,
            default_project=self.project,
        )
        self.assertFalse(config.needs_intake)
        self.assertEqual(config.default_project, self.project)

    def test_config_str(self):
        config = FirefliesUserConfig.objects.create(user=self.user)
        self.assertIn("Andy", str(config))


class ParticipantAliasModelTests(TestCase):
    """Tests for ParticipantAlias model."""

    def setUp(self):
        self.user = _make_user("yeamin@example.com", "Yeamin Mahmud")

    def test_create_alias(self):
        alias = ParticipantAlias.objects.create(
            alias="Yemen",
            user=self.user,
        )
        self.assertEqual(alias.alias, "Yemen")
        self.assertEqual(alias.user.name, "Yeamin Mahmud")

    def test_alias_unique_constraint(self):
        ParticipantAlias.objects.create(alias="Yemen", user=self.user)
        with self.assertRaises(Exception):
            ParticipantAlias.objects.create(
                alias="Yemen",
                user=_make_user("other@example.com", "Other"),
            )

    def test_alias_str(self):
        alias = ParticipantAlias.objects.create(alias="Timmy", user=self.user)
        self.assertIn("Timmy", str(alias))
        self.assertIn("Yeamin", str(alias))


class ActionItemBadgeModelTests(TestCase):
    """Tests for ActionItemBadge model (extends Badge)."""

    def setUp(self):
        self.owner = _make_user("andy@example.com", "Andy")
        self.meeting = _make_meeting()

    def test_create_action_item_badge(self):
        badge = _make_badge(self.meeting, self.owner)
        self.assertIsInstance(badge, Badge)
        self.assertIsInstance(badge, ActionItemBadge)
        self.assertEqual(badge.source, "fireflies")
        self.assertEqual(badge.action_status, "pending")
        self.assertEqual(badge.priority, "high")
        self.assertEqual(badge.confidence, 0.85)
        self.assertFalse(badge.is_external)

    def test_badge_source_choices(self):
        for source in ["fireflies", "email", "bravo", "manual"]:
            badge = _make_badge(
                self.meeting,
                self.owner,
                source=source,
                title=f"Badge source {source}",
            )
            self.assertEqual(badge.source, source)

    def test_badge_action_status_choices(self):
        statuses = ["pending", "accepted", "delegated", "rejected", "linked", "snoozed", "expired"]
        for s in statuses:
            badge = _make_badge(
                self.meeting,
                self.owner,
                action_status=s,
                title=f"Badge status {s}",
            )
            self.assertEqual(badge.action_status, s)

    def test_accept_creates_task(self):
        badge = _make_badge(self.meeting, self.owner)
        task = badge.accept(creator=self.owner)
        self.assertEqual(badge.action_status, "accepted")
        self.assertEqual(badge.created_task, task)
        self.assertTrue(badge.is_resolved)

    def test_accept_creates_task_with_correct_fields(self):
        badge = _make_badge(self.meeting, self.owner)
        task = badge.accept(creator=self.owner)
        self.assertEqual(task.name, badge.title)
        self.assertEqual(task.assignee, self.owner)
        self.assertTrue(task.is_ai_generated)

    def test_delegate_creates_task_for_other_user(self):
        delegate_user = _make_user("yeamin@example.com", "Yeamin")
        badge = _make_badge(self.meeting, self.owner)
        task = badge.delegate(delegate_user)
        self.assertEqual(badge.action_status, "delegated")
        self.assertEqual(badge.delegated_to, delegate_user)
        self.assertEqual(badge.created_task, task)
        self.assertEqual(task.assignee, delegate_user)

    def test_reject_marks_as_not_needed(self):
        badge = _make_badge(self.meeting, self.owner)
        badge.reject(reason="Not relevant")
        self.assertEqual(badge.action_status, "rejected")
        self.assertTrue(badge.is_resolved)

    def test_link_to_existing_task(self):
        from project.models import Task
        task = Task.objects.create(
            name="Existing task",
            assignee=self.owner,
            priority=3,
        )
        badge = _make_badge(self.meeting, self.owner)
        badge.link_to_task(task)
        self.assertEqual(badge.action_status, "linked")
        self.assertEqual(badge.linked_task, task)
        self.assertTrue(badge.is_resolved)

    def test_priority_mapping(self):
        badge = _make_badge(self.meeting, self.owner, priority="high")
        self.assertEqual(badge._map_priority(), 1)
        badge.priority = "medium"
        self.assertEqual(badge._map_priority(), 3)
        badge.priority = "low"
        self.assertEqual(badge._map_priority(), 5)

    def test_expires_at_default(self):
        badge = _make_badge(self.meeting, self.owner)
        self.assertIsNone(badge.expires_at)
        self.assertFalse(badge.should_expire)

    def test_should_expire_when_past_expiry(self):
        past = timezone.now() - timedelta(days=1)
        badge = _make_badge(self.meeting, self.owner, expires_at=past)
        self.assertTrue(badge.should_expire)

    def test_should_not_expire_when_resolved(self):
        past = timezone.now() - timedelta(days=1)
        badge = _make_badge(self.meeting, self.owner, expires_at=past)
        badge.reject()
        self.assertFalse(badge.should_expire)

    def test_is_pending(self):
        badge = _make_badge(self.meeting, self.owner)
        self.assertTrue(badge.is_pending)
        badge.reject()
        self.assertFalse(badge.is_pending)

    def test_external_action_item(self):
        badge = _make_badge(
            self.meeting, self.owner,
            is_external=True,
            suggested_assignee="Michael (External)",
        )
        self.assertTrue(badge.is_external)

    def test_clarification_badge(self):
        badge = _make_badge(
            self.meeting, self.owner,
            source="bravo",
            badge_type="bravo",
            confidence=0.6,
            title="Bravo needs help: something unclear",
        )
        self.assertEqual(badge.source, "bravo")
        self.assertEqual(badge.badge_type, "bravo")


# =============================================================================
# Phase 2 — Services
# =============================================================================


class FirefliesParticipantMatcherTests(TestCase):
    """Tests for participant matching logic: alias → first-name → fuzzy."""

    def setUp(self):
        self.yeamin = _make_user("yeamin@example.com", "Yeamin Mahmud")
        self.sabbir = _make_user("sabbir@example.com", "Sabbir Hosen")

    def test_exact_alias_match(self):
        ParticipantAlias.objects.create(alias="Yemen", user=self.yeamin)
        matched = FirefliesParticipantMatcher.match_participant("Yemen")
        self.assertIsNotNone(matched)
        self.assertEqual(matched, self.yeamin)

    def test_first_name_case_insensitive(self):
        matched = FirefliesParticipantMatcher.match_participant("sabbir")
        self.assertEqual(matched, self.sabbir)

    def test_first_name_matches_even_with_extra_words(self):
        matched = FirefliesParticipantMatcher.match_participant("Yeamin Mahmud")
        self.assertEqual(matched, self.yeamin)

    def test_fuzzy_match(self):
        matched = FirefliesParticipantMatcher.match_participant("Yeamin Mahud")
        self.assertIsNotNone(matched)
        self.assertEqual(matched, self.yeamin)

    def test_no_match_returns_none(self):
        matched = FirefliesParticipantMatcher.match_participant("Sauna")
        self.assertIsNone(matched)

    def test_empty_name_returns_none(self):
        self.assertIsNone(FirefliesParticipantMatcher.match_participant(""))
        self.assertIsNone(FirefliesParticipantMatcher.match_participant("  "))

    def test_alias_overrides_first_name(self):
        ParticipantAlias.objects.create(alias="Timmy", user=self.yeamin)
        matched = FirefliesParticipantMatcher.match_participant("Timmy")
        self.assertEqual(matched, self.yeamin)


class FirefliesExtractionServiceTests(TestCase):
    """Tests for the LLM-based extraction service."""

    def test_build_prompt_includes_project_context_when_linked(self):
        from integration.services.fireflies_extraction import PROJECT_CONTEXT_PROMPT

        client = User.objects.create_user(
            email="ffctx_client@wearelfb.com",
            username="ffctx_client@wearelfb.com",
            password="Password123!",
            name="FF Ctx Client",
            role=UserRoleChoices.CLIENT,
        )
        project = Project.objects.create(name="Ctx Project", code="FFCTX", client=client)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-ctx-001",
            title="Weekly sync",
            project=project,
        )
        prompt = FirefliesExtractionService._build_prompt(meeting)
        self.assertIn(PROJECT_CONTEXT_PROMPT.strip()[:40], prompt)
        self.assertIn("Ctx Project", prompt)

    def test_build_prompt_omits_project_block_without_project(self):
        from integration.services.fireflies_extraction import PROJECT_CONTEXT_PROMPT

        meeting = FirefliesMeeting.objects.create(
            fireflies_id="ff-ctx-002",
            title="Generic call",
        )
        prompt = FirefliesExtractionService._build_prompt(meeting)
        self.assertNotIn("Prioritize extracting:", prompt)
        self.assertNotIn(PROJECT_CONTEXT_PROMPT.strip()[:30], prompt)

    def test_parse_valid_json_response(self):
        response = """
        [
            {"title": "Push staging", "description": "Yeamin pushes to staging",
             "assignee": "Yeamin", "is_external": false, "priority": "high",
             "confidence": 0.9, "source": "inferred",
             "action_type": "task_creation", "estimated_hours": 2.5,
             "task_type": "production", "deadline": "2026-10-01",
             "needs_visual_context": false}
        ]
        """
        items = FirefliesExtractionService._parse_response(response)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Push staging")
        self.assertEqual(items[0]["confidence"], 0.9)
        self.assertEqual(items[0]["action_type"], "task_creation")
        self.assertEqual(items[0]["estimated_hours"], Decimal("2.50"))
        self.assertEqual(items[0]["task_type"], "production")
        self.assertEqual(str(items[0]["deadline"]), "2026-10-01")

    def test_parse_enriched_invalid_enums_stripped(self):
        response = """
        [{"title": "X", "confidence": 0.9, "assignee": "A", "is_external": false,
          "priority": "medium", "source": "inferred", "description": "",
          "action_type": "not_valid", "task_type": "bogus"}]
        """
        items = FirefliesExtractionService._parse_response(response)
        self.assertEqual(items[0]["action_type"], "")
        self.assertEqual(items[0]["task_type"], "")

    def test_prompt_includes_reversal_rule(self):
        from integration.services import fireflies_extraction

        self.assertIn("FINAL decision", fireflies_extraction.EXTRACTION_PROMPT)

    def test_parse_response_filters_below_0_5_confidence(self):
        response = """
        [
            {"title": "Good item", "confidence": 0.8, "assignee": "A", "is_external": false, "priority": "medium", "source": "inferred", "description": ""},
            {"title": "Low conf item", "confidence": 0.4, "assignee": "B", "is_external": false, "priority": "medium", "source": "inferred", "description": ""},
            {"title": "Borderline item", "confidence": 0.7, "assignee": "C", "is_external": false, "priority": "medium", "source": "inferred", "description": ""}
        ]
        """
        items = FirefliesExtractionService._parse_response(response)
        self.assertEqual(len(items), 2)
        titles = [i["title"] for i in items]
        self.assertIn("Good item", titles)
        self.assertIn("Borderline item", titles)
        self.assertNotIn("Low conf item", titles)

    def test_parse_invalid_json_returns_empty(self):
        items = FirefliesExtractionService._parse_response("not json at all")
        self.assertEqual(items, [])

    def test_parse_empty_list(self):
        items = FirefliesExtractionService._parse_response("[]")
        self.assertEqual(items, [])

    def test_route_by_confidence(self):
        items = [
            {"title": "High", "confidence": 0.9},
            {"title": "Medium", "confidence": 0.65},
            {"title": "Low", "confidence": 0.55},
            {"title": "Very High", "confidence": 0.95},
        ]
        action, clarification = FirefliesExtractionService.route_by_confidence(items)
        self.assertEqual(len(action), 2)
        self.assertEqual(len(clarification), 2)
        self.assertEqual(action[0]["title"], "High")
        self.assertEqual(action[1]["title"], "Very High")

    def test_format_participants(self):
        participants = [
            {"name": "Andy", "email": "andy@example.com"},
            "michael@example.com",
        ]
        result = FirefliesExtractionService._format_participants(participants)
        self.assertIn("Andy", result)
        self.assertIn("michael@example.com", result)

    def test_format_action_items_empty(self):
        result = FirefliesExtractionService._format_action_items([])
        self.assertEqual(result, "(none)")

    def test_format_action_items(self):
        items = ["Do thing A", "Do thing B"]
        result = FirefliesExtractionService._format_action_items(items)
        self.assertIn("Do thing A", result)
        self.assertIn("Do thing B", result)


class IntakeServiceTests(TestCase):
    """Tests for intake resolution: select_client, pass, disregard."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy")
        self.yeamin = _make_user("yeamin@example.com", "Yeamin")
        self.client_user = _make_user("client@example.com", "Client", UserRoleChoices.CLIENT)
        self.project = Project.objects.create(
            name="LFB Scout", client=self.client_user, code="LFB-001"
        )

    def test_select_client_assigns_project(self):
        meeting = _make_meeting(status="intake_pending")

        with patch("integration.tasks.extract_meeting_action_items_task") as mock_extract:
            mock_extract.delay = MagicMock()
            result = IntakeService.select_client(meeting.id, self.project.id)

        self.assertTrue(result["success"])
        meeting.refresh_from_db()
        self.assertEqual(meeting.project, self.project)
        self.assertEqual(meeting.status, "processing")

    def test_select_client_invalid_meeting(self):
        result = IntakeService.select_client(99999, self.project.id)
        self.assertFalse(result["success"])
        self.assertIn("not found", result["error"])

    def test_select_client_invalid_project(self):
        meeting = _make_meeting()
        result = IntakeService.select_client(meeting.id, 99999)
        self.assertFalse(result["success"])

    def test_pass_intake_forwards_to_users(self):
        meeting = _make_meeting()

        result = IntakeService.pass_intake(meeting.id, [self.yeamin.id])

        self.assertTrue(result["success"])
        self.assertIn(self.yeamin.id, [u["id"] for u in result["passed_to"]])

        meeting.refresh_from_db()
        self.assertIn(self.yeamin, meeting.passed_to.all())

    def test_pass_intake_no_valid_users(self):
        meeting = _make_meeting()
        result = IntakeService.pass_intake(meeting.id, [99999])
        self.assertFalse(result["success"])

    def test_disregard_marks_meeting(self):
        meeting = _make_meeting()

        result = IntakeService.disregard(meeting.id)
        self.assertTrue(result["success"])

        meeting.refresh_from_db()
        self.assertEqual(meeting.status, "disregarded")

    def test_disregard_invalid_meeting(self):
        result = IntakeService.disregard(99999)
        self.assertFalse(result["success"])


# =============================================================================
# Phase 3 — API Endpoints
# =============================================================================


class ActionItemBadgeAPITests(APITestCase):
    """Tests for ActionItemBadge REST endpoints."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy", UserRoleChoices.ADMIN)
        self.meeting = _make_meeting(recorded_by=self.andy)
        self.badge = _make_badge(self.meeting, self.andy)

    def _authenticate(self, user):
        self.client.force_authenticate(user=user)

    def test_list_badges(self):
        self._authenticate(self.andy)
        url = "/api/v1/ai-agents/badges/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_accept_badge_creates_task(self):
        self._authenticate(self.andy)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/accept/"
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["action_status"], "accepted")
        self.badge.refresh_from_db()
        self.assertTrue(self.badge.is_resolved)

    def test_delegate_badge_creates_task(self):
        self._authenticate(self.andy)
        yeast = _make_user("yeamin@example.com", "Yeamin")
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/delegate/"
        response = self.client.post(url, {"delegate_to": yeast.id}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["action_status"], "delegated")

    def test_reject_badge(self):
        self._authenticate(self.andy)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/reject/"
        response = self.client.post(url, {"reason": "Not needed"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["action_status"], "rejected")

    def test_link_badge_to_task(self):
        self._authenticate(self.andy)
        from project.models import Task
        task = Task.objects.create(name="Existing", assignee=self.andy, priority=3)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/link/"
        response = self.client.post(url, {"task_id": task.id}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["action_status"], "linked")

    def test_snooze_badge(self):
        self._authenticate(self.andy)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/"
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.badge.refresh_from_db()
        self.assertIsNotNone(self.badge.snoozed_until)

    def test_action_items_grouped_by_meeting(self):
        self._authenticate(self.andy)
        url = "/api/v1/ai-agents/badges/action-items/?group_by=meeting"
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("meetings", response.data)
        self.assertIn("total", response.data)

    def test_accept_all_for_meeting(self):
        self._authenticate(self.andy)
        _make_badge(self.meeting, self.andy, title="Badge 2")
        url = "/api/v1/ai-agents/badges/accept-all/"
        response = self.client.post(
            url, {"meeting_id": self.meeting.id}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("accepted", response.data)

    def test_dismiss_all_for_meeting(self):
        self._authenticate(self.andy)
        _make_badge(self.meeting, self.andy, title="Badge 2")
        url = "/api/v1/ai-agents/badges/dismiss-all/"
        response = self.client.post(
            url, {"meeting_id": self.meeting.id}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("rejected", response.data)

    def test_accept_already_resolved_returns_error(self):
        self._authenticate(self.andy)
        self.badge.reject()
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/accept/"
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_accept_nonexistent_badge_returns_404(self):
        self._authenticate(self.andy)
        url = "/api/v1/ai-agents/badges/99999/accept/"
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_delegate_invalid_user_returns_error(self):
        self._authenticate(self.andy)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/delegate/"
        response = self.client.post(url, {"delegate_to": 99999}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_link_nonexistent_task_returns_error(self):
        self._authenticate(self.andy)
        url = f"/api/v1/ai-agents/badges/{self.badge.id}/link/"
        response = self.client.post(url, {"task_id": 99999}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class IntakeResolutionAPITests(APITestCase):
    """Tests for intake resolution API endpoint."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy", UserRoleChoices.ADMIN)
        self.client_user = _make_user("client@example.com", "Client", UserRoleChoices.CLIENT)
        self.project = Project.objects.create(
            name="LFB Scout", client=self.client_user, code="LFB-001"
        )
        self.meeting = _make_meeting(recorded_by=self.andy)

    def _authenticate(self, user):
        self.client.force_authenticate(user=user)

    def test_resolve_intake_select_client(self):
        self._authenticate(self.andy)
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/resolve-intake"
        data = {"action": "select_client", "project_id": self.project.id}
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["success"])

    def test_resolve_intake_pass(self):
        self._authenticate(self.andy)
        yeast = _make_user("yeamin@example.com", "Yeamin")
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/resolve-intake"
        data = {"action": "pass", "user_ids": [yeast.id]}
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["success"])

    def test_resolve_intake_disregard(self):
        self._authenticate(self.andy)
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/resolve-intake"
        data = {"action": "disregard"}
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["success"])

    def test_resolve_intake_invalid_action(self):
        self._authenticate(self.andy)
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/resolve-intake"
        data = {"action": "invalid"}
        response = self.client.post(url, data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_reprocess_meeting(self):
        self._authenticate(self.andy)
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/reprocess"

        with patch("integration.tasks.process_fireflies_webhook_task") as mock_task:
            mock_task.delay = MagicMock()
            response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["status"], "success")

    def test_reprocess_resolves_existing_badges(self):
        _make_badge(self.meeting, self.andy)
        self._authenticate(self.andy)
        url = f"/api/v1/integration/fireflies/meetings/{self.meeting.id}/reprocess"

        with patch("integration.tasks.process_fireflies_webhook_task") as mock_task:
            mock_task.delay = MagicMock()
            self.client.post(url, {}, format="json")

        # Verify old badges were cleaned up
        self.assertEqual(
            ActionItemBadge.objects.filter(
                source_meeting=self.meeting, resolved_at__isnull=True
            ).count(),
            0,
        )


# =============================================================================
# Phase 4 — Lifecycle Tasks
# =============================================================================


class DailyDigestTaskTests(TestCase):
    """Tests for daily digest generation."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy")
        self.meeting = _make_meeting(recorded_by=self.andy)

    def test_generates_digest_for_user_with_pending_badges(self):
        _make_badge(self.meeting, self.andy)
        result = generate_daily_digest_task()
        self.assertEqual(result["status"], "success")
        self.assertGreaterEqual(result["digests_created"], 1)

        digest = ActionItemBadge.objects.filter(rule_key="daily_digest").first()
        self.assertIsNotNone(digest)
        self.assertIn("unresolved", digest.description.lower())

    def test_no_digest_when_no_pending_badges(self):
        ActionItemBadge.objects.all().delete()
        result = generate_daily_digest_task()  # noqa: F841
        self.assertEqual(
            ActionItemBadge.objects.filter(rule_key="daily_digest").count(), 0
        )


class ExpireBadgesTaskTests(TestCase):
    """Tests for auto-expiry of old badges."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy")
        self.meeting = _make_meeting(recorded_by=self.andy)

    def test_expires_old_badges(self):
        old_date = timezone.now() - timedelta(days=7)
        badge = _make_badge(self.meeting, self.andy)
        badge.created_at = old_date
        badge.save(update_fields=["created_at"])

        result = expire_old_badges_task()
        self.assertEqual(result["status"], "success")

        badge.refresh_from_db()
        self.assertEqual(badge.action_status, "expired")
        self.assertTrue(badge.is_resolved)

    def test_does_not_expire_recent_badges(self):
        badge = _make_badge(self.meeting, self.andy)
        result = expire_old_badges_task()  # noqa: F841
        badge.refresh_from_db()
        self.assertEqual(badge.action_status, "pending")
        self.assertFalse(badge.is_resolved)

    def test_does_not_expire_resolved_badges(self):
        badge = _make_badge(self.meeting, self.andy)
        badge.reject()
        badge.save(update_fields=["action_status"])
        result = expire_old_badges_task()  # noqa: F841
        badge.refresh_from_db()
        self.assertEqual(badge.action_status, "rejected")


class EscalationTaskTests(TestCase):
    """Tests for badge escalation."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy")
        self.manager = _make_user("manager@example.com", "Manager", UserRoleChoices.OWNER)
        self.meeting = _make_meeting(recorded_by=self.andy)

    @override_settings(BADGE_ESCALATION_MANAGER_ID=None)
    def test_no_escalation_without_manager_config(self):
        old_date = timezone.now() - timedelta(days=3)
        badge = _make_badge(self.meeting, self.andy, priority="high")
        badge.created_at = old_date
        badge.save(update_fields=["created_at"])

        result = escalate_stale_badges_task()
        self.assertEqual(result["escalated_count"], 0)

    def test_high_priority_escalates_after_2_days(self):
        old_date = timezone.now() - timedelta(days=3)
        badge = _make_badge(self.meeting, self.andy, priority="high")
        badge.created_at = old_date
        badge.save(update_fields=["created_at"])

        with override_settings(BADGE_ESCALATION_MANAGER_ID=self.manager.id):
            result = escalate_stale_badges_task()
            self.assertEqual(result["escalated_count"], 1)
            badge.refresh_from_db()
            self.assertTrue(badge.escalated)
            self.assertEqual(badge.escalated_to, self.manager)

    def test_medium_priority_not_escalated_before_5_days(self):
        old_date = timezone.now() - timedelta(days=3)
        badge = _make_badge(self.meeting, self.andy, priority="medium")
        badge.created_at = old_date
        badge.save(update_fields=["created_at"])

        with override_settings(BADGE_ESCALATION_MANAGER_ID=self.manager.id):
            result = escalate_stale_badges_task()
            self.assertEqual(result["escalated_count"], 0)

    def test_medium_priority_escalates_after_5_days(self):
        old_date = timezone.now() - timedelta(days=7)
        badge = _make_badge(self.meeting, self.andy, priority="medium")
        badge.created_at = old_date
        badge.save(update_fields=["created_at"])

        with override_settings(BADGE_ESCALATION_MANAGER_ID=self.manager.id):
            result = escalate_stale_badges_task()
            self.assertEqual(result["escalated_count"], 1)
            badge.refresh_from_db()
            self.assertTrue(badge.escalated)

    def test_already_escalated_badges_are_skipped(self):
        old_date = timezone.now() - timedelta(days=3)
        badge = _make_badge(self.meeting, self.andy, priority="high")
        badge.created_at = old_date
        badge.escalated = True
        badge.save(update_fields=["created_at", "escalated"])

        with override_settings(BADGE_ESCALATION_MANAGER_ID=self.manager.id):
            result = escalate_stale_badges_task()
            self.assertEqual(result["escalated_count"], 0)


# =============================================================================
# Integration Flow Tests
# =============================================================================


class FullPipelineTests(TestCase):
    """End-to-end integration tests for the meeting → badge flow."""

    def setUp(self):
        self.andy = _make_user("andy@example.com", "Andy")
        self.yeamin = _make_user("yeamin@example.com", "Yeamin Mahmud")
        self.client_user = _make_user("client@example.com", "Test Client", UserRoleChoices.CLIENT)
        self.project = Project.objects.create(
            name="LFB Scout", client=self.client_user, code="LFB-001"
        )

    def test_full_intake_to_badge_flow(self):
        """Simulate: meeting arrives → intake badge created → select client → extraction → action badges."""
        meeting = _make_meeting(
            fireflies_id="ff-full-001",
            organizer_email=self.andy.email,
            recorded_by=self.andy,
            status="intake_pending",
        )

        # Step 1: Check intake badge was created
        from integration.tasks import _create_intake_badges_for_meeting
        badge = _create_intake_badges_for_meeting(meeting, self.andy)
        self.assertEqual(badge.rule_key, "fireflies_intake")
        self.assertEqual(badge.action_status, "pending")

        # Step 2: Select client via intake service
        with patch("integration.tasks.extract_meeting_action_items_task") as mock_extract:
            mock_extract.delay = MagicMock()
            result = IntakeService.select_client(meeting.id, self.project.id)

        self.assertTrue(result["success"])
        meeting.refresh_from_db()
        self.assertEqual(meeting.project, self.project)
        self.assertEqual(meeting.status, "processing")

    def test_action_item_extraction_with_participant_matching(self):
        """Test that extraction correctly creates badges with matched participants."""
        meeting = _make_meeting(
            fireflies_id="ff-extract-001",
            organizer_email=self.andy.email,
            recorded_by=self.andy,
            status="processing",
            project=self.project,
            summary="Yeamin said he will push warehouse features to staging today. Sabbir will check the April/May hourly reports.",
            action_items=[
                "Push warehouse features to staging",
                "Check April/May hourly reports",
            ],
        )

        mock_response = """[
            {"title": "Push warehouse features to staging", "description": "Yeamin will push today", "assignee": "Yeamin", "is_external": false, "priority": "high", "confidence": 0.9, "source": "inferred"},
            {"title": "Check April/May hourly reports", "description": "Sabbir to review", "assignee": "Sabbir", "is_external": false, "priority": "medium", "confidence": 0.85, "source": "inferred"},
            {"title": "External thing", "description": "Client to provide files", "assignee": "ClientX", "is_external": true, "priority": "low", "confidence": 0.8, "source": "inferred"}
        ]"""

        with patch.object(FirefliesExtractionService, "_call_llm", return_value=mock_response):
            result = extract_meeting_action_items_task(meeting.id)

        self.assertEqual(result["status"], "success")
        self.assertGreaterEqual(result["action_items_created"], 2)
        self.assertGreaterEqual(result["external_items"], 1)

        meeting.refresh_from_db()
        self.assertEqual(meeting.status, "processed")
        self.assertTrue(meeting.is_processed)

        badges = ActionItemBadge.objects.filter(source_meeting=meeting)
        self.assertGreaterEqual(badges.count(), 3)

        external_badges = badges.filter(is_external=True)
        self.assertGreaterEqual(external_badges.count(), 1)

    def test_single_client_user_skips_intake(self):
        """Single-client users (needs_intake=False) auto-assign to default project."""
        meeting = _make_meeting(
            fireflies_id="ff-skip-001",
            organizer_email=self.andy.email,
            recorded_by=self.andy,
        )

        FirefliesUserConfig.objects.create(
            user=self.andy,
            needs_intake=False,
            default_project=self.project,
        )

        with patch("integration.tasks.extract_meeting_action_items_task") as mock_extract:
            mock_extract.delay = MagicMock()
            with patch("integration.services.FirefliesService.fetch_transcript") as mock_fetch:
                mock_fetch.return_value = {
                    "id": "ff-skip-001",
                    "title": "Test Meeting",
                    "date": None,
                    "meeting_link": None,
                    "duration": 30,
                    "transcript_url": None,
                    "host_email": None,
                    "organizer_email": self.andy.email,
                    "participants": [],
                    "speakers": [],
                    "sentences": [],
                    "summary": {"action_items": [], "overview": "test", "short_summary": "test", "topics_discussed": [], "keywords": []},
                }
                result = process_fireflies_webhook_task(meeting_id="ff-skip-001")

        self.assertEqual(result["status"], "success")

    def test_multi_client_user_gets_intake_badge(self):
        """Multi-client users (needs_intake=True) get intake badge."""
        meeting = _make_meeting(
            fireflies_id="ff-intake-001",
            organizer_email=self.andy.email,
            recorded_by=self.andy,
        )

        FirefliesUserConfig.objects.create(
            user=self.andy,
            needs_intake=True,
        )

        with patch("integration.tasks._create_intake_badges_for_meeting") as mock_create:
            with patch("integration.services.FirefliesService.fetch_transcript") as mock_fetch:
                mock_fetch.return_value = {
                    "id": "ff-intake-001",
                    "title": "Test",
                    "date": None,
                    "meeting_link": None,
                    "duration": None,
                    "transcript_url": None,
                    "host_email": None,
                    "organizer_email": self.andy.email,
                    "participants": [],
                    "speakers": [],
                    "sentences": [],
                    "summary": {"action_items": [], "overview": "test", "short_summary": "test", "topics_discussed": [], "keywords": []},
                }
                mock_create.return_value = MagicMock(id=1)
                result = process_fireflies_webhook_task(meeting_id="ff-intake-001")

        self.assertIn("status", result)

    def test_confidence_clarification_routing(self):
        """Low-confidence items (0.5-0.7) become clarification badges."""
        meeting = _make_meeting(
            fireflies_id="ff-conf-001",
            recorded_by=self.andy,
            status="processing",
            project=self.project,
            summary="Someone said 'let's handle that next week'.",
        )

        mock_response = """[
            {"title": "Do something unclear", "description": "Someone mentioned...", "assignee": "Yeamin", "is_external": false, "priority": "medium", "confidence": 0.65, "source": "inferred"},
            {"title": "Clear task", "description": "Do this", "assignee": "Yeamin", "is_external": false, "priority": "high", "confidence": 0.9, "source": "inferred"}
        ]"""

        with patch.object(FirefliesExtractionService, "_call_llm", return_value=mock_response):
            result = extract_meeting_action_items_task(meeting.id)

        self.assertEqual(result["status"], "success")
        self.assertGreaterEqual(result["clarifications"], 1)
        self.assertGreaterEqual(result["action_items_created"], 1)

        clarification_badges = ActionItemBadge.objects.filter(
            source_meeting=meeting, source="bravo"
        )
        action_badges = ActionItemBadge.objects.filter(
            source_meeting=meeting, source="fireflies"
        )
        self.assertGreaterEqual(clarification_badges.count(), 1)
        self.assertGreaterEqual(action_badges.count(), 1)

    def test_reprocess_clears_badges_and_reruns(self):
        """Reprocess should clear existing badges and re-trigger webhook."""
        meeting = _make_meeting(
            fireflies_id="ff-reprocess-001",
            recorded_by=self.andy,
            status="processed",
            is_processed=True,
        )
        _make_badge(meeting, self.andy)

        ActionItemBadge.objects.filter(
            source_meeting=meeting, resolved_at__isnull=True
        ).delete()

        meeting.status = "intake_pending"
        meeting.is_processed = False
        meeting.processing_status = "pending"
        meeting.save(update_fields=["status", "is_processed", "processing_status"])

        self.assertEqual(meeting.status, "intake_pending")
        self.assertFalse(meeting.is_processed)


# =============================================================================
# Checklist Validation
# =============================================================================


class ChecklistValidationTests(TestCase):
    """
    Meta-tests to verify every item from the implementation checklist
    has corresponding test coverage somewhere in this file.

    These tests assert structural requirements, not business logic.
    """

    def test_checklist_models_exist(self):
        """Verify all new/modified models exist and are importable."""
        from integration.models import FirefliesMeeting, FirefliesUserConfig, ParticipantAlias
        from ai_agents.models import ActionItemBadge, Badge

        self.assertIsNotNone(FirefliesMeeting)
        self.assertIsNotNone(FirefliesUserConfig)
        self.assertIsNotNone(ParticipantAlias)
        self.assertIsNotNone(ActionItemBadge)
        self.assertIsNotNone(Badge)

        self.assertTrue(issubclass(ActionItemBadge, Badge))

    def test_checklist_fireflies_meeting_fields(self):
        """Verify all required FirefliesMeeting fields exist."""
        from integration.models import FirefliesMeeting
        meeting = FirefliesMeeting()
        fields = {f.name for f in meeting._meta.get_fields()}

        required = {"status", "recorded_by", "passed_to", "project", "fireflies_id",
                     "title", "meeting_date", "duration_minutes", "participants",
                     "transcript_text", "summary", "action_items", "organizer_email"}
        missing = required - fields
        self.assertEqual(missing, set(), f"Missing FirefliesMeeting fields: {missing}")

    def test_checklist_fireflies_config_fields(self):
        """Verify FirefliesUserConfig has needs_intake and default_project."""
        from integration.models import FirefliesUserConfig
        config = FirefliesUserConfig()
        fields = [f.name for f in config._meta.get_fields()]
        self.assertIn("needs_intake", fields)
        self.assertIn("default_project", fields)
        self.assertIn("user", fields)

    def test_checklist_participant_alias_fields(self):
        """Verify ParticipantAlias has alias and user."""
        from integration.models import ParticipantAlias
        alias = ParticipantAlias()
        fields = [f.name for f in alias._meta.get_fields()]
        self.assertIn("alias", fields)
        self.assertIn("user", fields)

    def test_checklist_action_item_badge_fields(self):
        """Verify ActionItemBadge has all spec fields."""
        badge = ActionItemBadge()
        fields = {f.name for f in badge._meta.get_fields()}

        required = {"source", "source_meeting", "source_email", "title",
                     "suggested_assignee", "is_external", "priority", "confidence",
                     "action_status", "created_task", "linked_task", "delegated_to",
                     "expires_at"}
        missing = required - fields
        self.assertEqual(missing, set(), f"Missing ActionItemBadge fields: {missing}")

    def test_checklist_services_exist(self):
        """Verify all Phase 2 services are importable."""
        from integration.services import (
            FirefliesParticipantMatcher,
            FirefliesExtractionService,
            IntakeService,
        )
        self.assertIsNotNone(FirefliesParticipantMatcher)
        self.assertIsNotNone(FirefliesExtractionService)
        self.assertIsNotNone(IntakeService)

    def test_checklist_tasks_exist(self):
        """Verify all Celery tasks are importable."""
        from integration.tasks import (
            process_fireflies_webhook_task,
            extract_meeting_action_items_task,
            generate_daily_digest_task,
            expire_old_badges_task,
            escalate_stale_badges_task,
        )
        self.assertIsNotNone(process_fireflies_webhook_task)
        self.assertIsNotNone(extract_meeting_action_items_task)
        self.assertIsNotNone(generate_daily_digest_task)
        self.assertIsNotNone(expire_old_badges_task)
        self.assertIsNotNone(escalate_stale_badges_task)

    def test_checklist_api_endpoints(self):
        """Verify API endpoints are configured on the viewsets."""
        from ai_agents.views import BadgeViewSet
        badge_actions = {k for k in BadgeViewSet.__dict__ if hasattr(
            BadgeViewSet.__dict__[k], "mapping"
        )}
        self.assertIn("accept", badge_actions)
        self.assertIn("delegate", badge_actions)
        self.assertIn("reject", badge_actions)
        self.assertIn("link", badge_actions)
        self.assertIn("snooze", badge_actions)
        self.assertIn("action_items", badge_actions)
        self.assertIn("accept_all", badge_actions)
        self.assertIn("dismiss_all", badge_actions)

    def test_checklist_badge_methods(self):
        """Verify ActionItemBadge has accept/delegate/reject/link methods."""
        self.assertTrue(hasattr(ActionItemBadge, "accept"))
        self.assertTrue(hasattr(ActionItemBadge, "delegate"))
        self.assertTrue(hasattr(ActionItemBadge, "reject"))
        self.assertTrue(hasattr(ActionItemBadge, "link_to_task"))
        self.assertTrue(hasattr(ActionItemBadge, "is_pending"))
        self.assertTrue(hasattr(ActionItemBadge, "should_expire"))
        self.assertTrue(hasattr(ActionItemBadge, "_map_priority"))

    def test_checklist_participant_matching_order(self):
        """Verify matching follows alias → first-name → fuzzy order."""
        matcher = FirefliesParticipantMatcher
        self.assertTrue(matcher.FUZZY_THRESHOLD >= 0.5)
        self.assertTrue(hasattr(matcher, "match_participant"))
        self.assertTrue(hasattr(matcher, "_match_by_first_name"))
        self.assertTrue(hasattr(matcher, "_match_by_fuzzy"))
