"""A12 — periodic TaskPlanFeedback aggregation snapshots."""

from django.test import TestCase, override_settings

from ai_agents.models import TaskPlanLearningSnapshot
from ai_agents.services.task_plan_learning import (
    build_planner_learning_context,
    persist_learning_snapshots,
)
from ai_agents.tasks import aggregate_task_plan_feedback_task
from project.constants import TaskPlanFeedbackActionChoices
from project.models import Project, TaskPlanFeedback
from user.constants import UserRoleChoices
from user.models import User


class TaskPlanLearningAggregateTests(TestCase):
    def setUp(self):
        self.pm = User.objects.create_user(
            email="a12_pm@wearelfb.com",
            username="a12_pm@wearelfb.com",
            password="Password123!",
            name="PM",
            role=UserRoleChoices.PROJECT_MANAGER,
        )
        self.project = Project.objects.create(name="A12", code="A12")

    def _row(self, project_type: str):
        return TaskPlanFeedback.objects.create(
            project=self.project,
            reviewed_by=self.pm,
            action_taken=TaskPlanFeedbackActionChoices.EDITED,
            project_type=project_type,
            reason="test",
        )

    def test_celery_task_persists_snapshots(self):
        for _ in range(3):
            self._row("Apparel")
        result = aggregate_task_plan_feedback_task()
        self.assertEqual(result["upserted"], 1)
        snap = TaskPlanLearningSnapshot.objects.get(project_type="apparel")
        self.assertGreaterEqual(snap.feedback_count, 3)

    @override_settings(TASK_PLAN_LEARNING_MIN_ROWS=3)
    def test_planner_reads_snapshot(self):
        for _ in range(3):
            self._row("video")
        persist_learning_snapshots()
        ctx = build_planner_learning_context("video")
        self.assertIn("video", ctx.lower())
