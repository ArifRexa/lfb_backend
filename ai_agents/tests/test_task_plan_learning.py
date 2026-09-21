"""A12 — task plan learning aggregation and MIN_ROWS gate."""

from django.test import TestCase, override_settings

from ai_agents.services.task_plan_learning import (
    MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE,
    aggregate_feedback_by_project_type,
    build_planner_learning_context,
)
from project.constants import TaskPlanFeedbackActionChoices
from project.models import Project, TaskPlanFeedback
from user.models import User


class TaskPlanLearningTests(TestCase):
    def setUp(self):
        self.pm = User.objects.create_user(
            email="a12_pm@example.com",
            username="a12_pm",
            password="Password123!",
            name="A12 PM",
        )
        self.project = Project.objects.create(name="A12 Project", code="A12")

    def _feedback(self, project_type: str, action=TaskPlanFeedbackActionChoices.EDITED):
        return TaskPlanFeedback.objects.create(
            project=self.project,
            action_taken=action,
            project_type=project_type,
            reason="Prefer design before dev",
            reviewed_by=self.pm,
        )

    def test_aggregate_groups_by_normalized_project_type(self):
        self._feedback("Merch", TaskPlanFeedbackActionChoices.EDITED)
        self._feedback("merch", TaskPlanFeedbackActionChoices.REORDERED)
        agg = aggregate_feedback_by_project_type()
        self.assertEqual(agg["merch"]["count"], 2)
        self.assertEqual(agg["merch"]["actions"][TaskPlanFeedbackActionChoices.EDITED], 1)

    def test_build_context_empty_below_min_rows(self):
        for _ in range(MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE - 1):
            self._feedback("video")
        self.assertEqual(build_planner_learning_context("video"), "")

    def test_build_context_includes_snippet_at_min_rows(self):
        for _ in range(MIN_FEEDBACK_ROWS_PER_PROJECT_TYPE):
            self._feedback("video", TaskPlanFeedbackActionChoices.REORDERED)
        ctx = build_planner_learning_context("video")
        self.assertIn("video", ctx.lower())
        self.assertIn("reorder", ctx.lower())

    @override_settings(TASK_PLAN_LEARNING_MIN_ROWS=2)
    def test_min_rows_from_settings(self):
        self._feedback("print")
        self.assertEqual(build_planner_learning_context("print"), "")
        self._feedback("print")
        self.assertTrue(build_planner_learning_context("print"))
