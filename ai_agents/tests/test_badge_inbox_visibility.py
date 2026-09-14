"""Badge inbox visibility, relationship labels, and for-object scoping."""
from __future__ import annotations

from datetime import date, timedelta

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ai_agents.models import Badge, BadgeType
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
        email=f"vis_{name.lower()}{uid}@lfb.test",
        username=f"vis_{name.lower()}{uid}",
        name=name,
        password="testpass",
        role=role,
    )


def _project(owner):
    return Project.objects.create(
        name=f"Vis Project {_uid()}",
        status="pending",
        created_by=owner,
        start_date=date.today() - timedelta(days=10),
        est_end_date=date.today() + timedelta(days=30),
    )


def _badge(owner, *, routed=None, escalated_to=None, rule_key="vis_test_rule"):
    ct = ContentType.objects.get_for_model(Task)
    project = _project(owner)
    task = Task.objects.create(project=project, assignee=owner, name=f"Vis Task {_uid()}")
    badge = Badge.objects.create(
        badge_type=BadgeType.WARNING,
        content_type=ct,
        object_id=task.pk,
        description="Visibility test badge",
        rule_key=rule_key,
        owner=owner,
        escalated_to=escalated_to,
        escalated=bool(escalated_to),
    )
    users = list(routed or [owner])
    badge.routed_to.set(users)
    return badge, task


class BadgeInboxVisibilityTests(TestCase):
    def setUp(self):
        self.client_api = APIClient()
        self.jana = _user("Jana", UserRoleChoices.PRODUCTION_LEAD)
        self.katie = _user("Katie", UserRoleChoices.JR_DESIGNER)
        self.andy = _user("Andy", UserRoleChoices.OWNER)
        self.will = _user("Will", UserRoleChoices.WAREHOUSE)
        self.other = _user("Other", UserRoleChoices.JR_DESIGNER)

    def _inbox_ids(self, user):
        self.client_api.force_authenticate(user=user)
        resp = self.client_api.get("/api/v1/ai-agents/badges/?resolved=false&page_size=100")
        self.assertEqual(resp.status_code, 200, resp.content)
        return {b["id"] for b in resp.data.get("results", [])}

    def test_unrelated_user_does_not_see_others_badge(self):
        badge, _ = _badge(self.katie)
        ids = self._inbox_ids(self.jana)
        self.assertNotIn(badge.id, ids)

    def test_routed_user_sees_badge_with_label(self):
        badge, _ = _badge(self.katie, routed=[self.katie, self.jana])
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get(f"/api/v1/ai-agents/badges/{badge.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["viewer_relationship"], "routed_to")
        self.assertEqual(resp.data["viewer_relationship_label"], "Routed to you")

    def test_escalated_user_sees_label(self):
        badge, _ = _badge(self.katie, routed=[self.katie], escalated_to=self.jana)
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get(f"/api/v1/ai-agents/badges/{badge.id}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["viewer_relationship"], "escalated_to")
        self.assertEqual(resp.data["viewer_relationship_label"], "Escalated to you")

    def test_label_precedence_escalated_over_routed(self):
        """When viewer is both routed and escalated, escalated_to wins."""
        badge, _ = _badge(
            self.katie,
            routed=[self.katie, self.jana],
            escalated_to=self.jana,
            rule_key="vis_precedence_rule",
        )
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get(f"/api/v1/ai-agents/badges/{badge.id}/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["viewer_relationship"], "escalated_to")
        self.assertEqual(resp.data["viewer_relationship_label"], "Escalated to you")

    def test_owner_has_no_relationship_label(self):
        badge, _ = _badge(self.jana)
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get(f"/api/v1/ai-agents/badges/{badge.id}/")
        self.assertEqual(resp.data["viewer_relationship"], "owner")
        self.assertIsNone(resp.data["viewer_relationship_label"])

    def test_andy_does_not_see_katie_owned_badge(self):
        badge, _ = _badge(self.katie)
        ids = self._inbox_ids(self.andy)
        self.assertNotIn(badge.id, ids)

    def test_will_sees_warehouse_routed_badge(self):
        badge, _ = _badge(self.katie, routed=[self.katie, self.will])
        ids = self._inbox_ids(self.will)
        self.assertIn(badge.id, ids)

    def test_for_object_respects_inbox_scoping(self):
        badge, task = _badge(self.katie)
        ct = ContentType.objects.get_for_model(Task)
        self.client_api.force_authenticate(user=self.jana)
        resp = self.client_api.get(
            "/api/v1/ai-agents/badges/for-object/",
            {"content_type": ct.model, "app_label": ct.app_label, "object_id": task.pk},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, [])

        self.client_api.force_authenticate(user=self.katie)
        resp2 = self.client_api.get(
            "/api/v1/ai-agents/badges/for-object/",
            {"content_type": ct.model, "app_label": ct.app_label, "object_id": task.pk},
        )
        self.assertEqual(len(resp2.data), 1)
        self.assertEqual(resp2.data[0]["id"], badge.id)


class BadgeEscalatePermissionTests(TestCase):
    def setUp(self):
        self.client_api = APIClient()
        self.owner = _user("Owner", UserRoleChoices.JR_DESIGNER)
        self.target = _user("Target", UserRoleChoices.WAREHOUSE)
        self.stranger = _user("Stranger", UserRoleChoices.OWNER)
        self.badge, _ = _badge(self.owner)

    def test_owner_can_escalate(self):
        self.client_api.force_authenticate(user=self.owner)
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/escalate/",
            {"escalate_to": self.target.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIn("message", resp.data)
        self.assertEqual(resp.data["escalated_to"]["id"], self.target.id)

    def test_manager_cannot_escalate_without_relationship(self):
        self.client_api.force_authenticate(user=self.stranger)
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/escalate/",
            {"escalate_to": self.target.id},
            format="json",
        )
        # Badge not in stranger's inbox — get_object returns 404 (no existence leak)
        self.assertEqual(resp.status_code, 404)

    def test_cannot_escalate_to_self(self):
        self.client_api.force_authenticate(user=self.owner)
        resp = self.client_api.post(
            f"/api/v1/ai-agents/badges/{self.badge.id}/escalate/",
            {"escalate_to": self.owner.id},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
