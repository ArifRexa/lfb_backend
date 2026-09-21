"""A15 — draft commit impact simulation and owner badge on pm_approved."""

from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.utils import timezone
from datetime import timedelta

from ai_agents.models import Badge, BusinessSession, WorkflowDraft
from ai_agents.services.badge_rules import BadgeRulesEngine
from ai_agents.services.draft_commit_impact import (
    build_owner_impact_summary,
    compute_commit_impact,
)
from project.models import Project
from user.constants import UserRoleChoices
from user.models import User


@override_settings(BADGE_EVALUATION_MODE="sync")
class DraftCommitImpactTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="a15_owner@example.com",
            username="a15_owner",
            password="Password123!",
            name="Michael Owner",
            role=UserRoleChoices.OWNER,
        )
        self.pm = User.objects.create_user(
            email="a15_pm@example.com",
            username="a15_pm",
            password="Password123!",
            name="Pat PM",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        self.designer = User.objects.create_user(
            email="a15_design@example.com",
            username="a15_design",
            password="Password123!",
            name="Dana Designer",
            role=UserRoleChoices.DESIGN_LEAD,
            is_active=True,
            weekly_capacity_hours=Decimal("40"),
        )
        self.project = Project.objects.create(name="A15 Plan", code="A15")
        self.session = BusinessSession.objects.create(
            session_id="a15-session",
            user=self.pm,
        )
        self.engine = BadgeRulesEngine()
        self.draft_ct = ContentType.objects.get_for_model(WorkflowDraft)

    def _draft(self, status=WorkflowDraft.Status.PM_APPROVED):
        return WorkflowDraft.objects.create(
            session=self.session,
            workflow_type="prepare_task_plan",
            current_step="drafted",
            status=status,
            pm_approved_by=self.pm,
            pm_approved_at=timezone.now(),
            draft_payload={
                "project": {"name": "A15 Plan"},
                "tasks": [
                    {
                        "name": "Design pass",
                        "estimated_hours": 8,
                        "role": "design lead",
                        "status": "pending",
                    }
                ],
            },
            expires_at=timezone.now() + timedelta(days=7),
            locked_entity_type="project",
            locked_entity_id=self.project.id,
        )

    def test_compute_commit_impact_includes_member_delta(self):
        draft = self._draft()
        impact = compute_commit_impact(draft)
        self.assertEqual(impact["project_name"], "A15 Plan")
        self.assertGreaterEqual(impact["total_estimated_hours"], 8)
        self.assertTrue(impact["member_deltas"])

    def test_owner_summary_mentions_pm_and_hours(self):
        draft = self._draft()
        summary = build_owner_impact_summary(draft)
        self.assertIn("Pat PM", summary)
        self.assertIn("8", summary)

    def test_badge_created_on_pm_approved(self):
        draft = self._draft()
        with self.captureOnCommitCallbacks(execute=True):
            self.engine.evaluate_object(draft, timing="real-time")
        badge = Badge.objects.filter(
            content_type=self.draft_ct,
            object_id=draft.id,
            rule_key="workflow_draft_pending_owner_commit",
            resolved_at__isnull=True,
        ).first()
        self.assertIsNotNone(badge)
        self.assertIn("A15 Plan", badge.description)

    def test_badge_resolves_when_status_leaves_pm_approved(self):
        draft = self._draft()
        with self.captureOnCommitCallbacks(execute=True):
            self.engine.evaluate_object(draft, timing="real-time")
        draft.status = WorkflowDraft.Status.OWNER_COMMITTED
        with self.captureOnCommitCallbacks(execute=True):
            draft.save()
        badge = Badge.objects.get(
            content_type=self.draft_ct,
            object_id=draft.id,
            rule_key="workflow_draft_pending_owner_commit",
        )
        self.assertIsNotNone(badge.resolved_at)
