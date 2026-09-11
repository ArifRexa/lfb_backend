"""Badge resolve persistence and snooze duration options."""
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ai_agents.models import Badge, BadgeType
from ai_agents.services.badge_rules import BadgeRulesEngine, is_manually_dismissed
from project.models.project import Project
from project.models.task import Task
from user.constants import UserRoleChoices
from user.models import User

_COUNTER = 0


def _uid():
    global _COUNTER
    _COUNTER += 1
    return _COUNTER


def _user(name, role):
    uid = _uid()
    return User.objects.create_user(
        email=f"rs_{name.lower()}{uid}@lfb.test",
        username=f"rs_{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
    )


def _task_badge(user):
    ct = ContentType.objects.get_for_model(Task)
    project = Project.objects.create(
        name=f"RS Project {_uid()}",
        status="pending",
        created_by=user,
        start_date=date.today() - timedelta(days=5),
        est_end_date=date.today() + timedelta(days=30),
    )
    task = Task.objects.create(
        project=project,
        assignee=user,
        name=f"RS Task {_uid()}",
        status="pending",
    )
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=ct,
        object_id=task.pk,
        description="Resolve/snooze test",
        rule_key="rs_test_rule",
        owner=user,
    )
    badge.routed_to.set([user])
    return badge, task


class BadgeResolvePersistenceTests(TestCase):
    def setUp(self):
        self.client_api = APIClient()
        self.user = _user("Jana", UserRoleChoices.PRODUCTION_LEAD)
        self.badge, self.task = _task_badge(self.user)
        self.client_api.force_authenticate(user=self.user)

    def test_resolve_returns_message_and_persists(self):
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/resolve/",
            {},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["message"], "Badge marked as resolved.")
        self.badge.refresh_from_db()
        self.assertIsNotNone(self.badge.resolved_at)
        self.assertTrue((self.badge.resolution_data or {}).get("manual_dismiss"))

        list_resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false")
        ids = {b["id"] for b in list_resp.data.get("results", [])}
        self.assertNotIn(self.badge.id, ids)

    def test_manual_dismiss_blocks_rules_engine_recreation(self):
        self.badge.resolve(recheck_parent=False, manual_dismiss=True)
        ct = self.badge.content_type
        self.assertTrue(is_manually_dismissed(self.badge.rule_key, ct, self.task.pk))

        created = []
        resolved = []
        rule = {
            "rule_key": self.badge.rule_key,
            "badge_type": BadgeType.WARNING,
            "owner_role": "production_manager",
            "description": "still failing",
            "check": lambda obj: True,
        }
        engine = BadgeRulesEngine()
        with patch.object(engine, "_resolve_routed_users", return_value=[self.user]):
            engine._evaluate_one_rule(self.task, ct, rule, created, resolved)
        self.assertEqual(created, [])
        self.assertFalse(
            Badge.objects.filter(
                rule_key=self.badge.rule_key,
                content_type=ct,
                object_id=self.task.pk,
                resolved_at__isnull=True,
            ).exists()
        )


class BadgeSnoozeDurationTests(TestCase):
    def setUp(self):
        self.client_api = APIClient()
        self.user = _user("Jana", UserRoleChoices.PRODUCTION_LEAD)
        self.badge, _ = _task_badge(self.user)
        self.client_api.force_authenticate(user=self.user)

    def _assert_snooze_delta(self, duration, expected_seconds):
        before = timezone.now()
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/",
            {"duration": duration},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIn("message", resp.data)
        self.badge.refresh_from_db()
        self.assertIsNotNone(self.badge.snoozed_until)
        delta = self.badge.snoozed_until - before
        self.assertGreaterEqual(delta.total_seconds(), expected_seconds - 5)
        self.assertLessEqual(delta.total_seconds(), expected_seconds + 60)

    def test_snooze_4h(self):
        self._assert_snooze_delta("4h", 4 * 3600)

    def test_snooze_24h(self):
        self._assert_snooze_delta("24h", 24 * 3600)

    def test_snooze_3d(self):
        self._assert_snooze_delta("3d", 3 * 24 * 3600)

    def test_snooze_custom_until(self):
        future = timezone.now() + timedelta(days=5)
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/",
            {"duration": "custom", "snooze_until": future.isoformat()},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.badge.refresh_from_db()
        self.assertEqual(
            self.badge.snoozed_until.replace(microsecond=0),
            future.replace(microsecond=0),
        )

    def test_third_snooze_rejected(self):
        self.badge.snooze_count = 2
        self.badge.save(update_fields=["snooze_count"])
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/",
            {"duration": "24h"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("maximum", resp.data["error"].lower())

    def test_snoozed_badge_hidden_from_open_list(self):
        self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/",
            {"duration": "24h"},
            format="json",
        )
        resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false")
        ids = {b["id"] for b in resp.data.get("results", [])}
        self.assertNotIn(self.badge.id, ids)

    def test_snooze_expires_and_badge_reappears_in_open_list(self):
        """Active snooze hides badge; after snoozed_until, open list shows it again."""
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/snooze/",
            {"duration": "4h"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.badge.refresh_from_db()
        self.assertIsNotNone(self.badge.snoozed_until)

        hidden = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false")
        self.assertEqual(hidden.status_code, 200)
        hidden_ids = {b["id"] for b in hidden.data.get("results", [])}
        self.assertNotIn(self.badge.id, hidden_ids)

        # Advance time past snoozed_until; queryset uses django.utils.timezone.now()
        after_expiry = self.badge.snoozed_until + timedelta(seconds=1)
        with patch("django.utils.timezone.now", return_value=after_expiry):
            visible = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false")
            self.assertEqual(visible.status_code, 200)
            visible_ids = {b["id"] for b in visible.data.get("results", [])}
        self.assertIn(self.badge.id, visible_ids)
