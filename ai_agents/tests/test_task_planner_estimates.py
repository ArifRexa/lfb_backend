"""A11/B15 — task planner estimate passthrough."""

from decimal import Decimal

from django.test import TestCase

from ai_agents.models import BusinessSession, WorkflowDraft
from ai_agents.services import task_planner as planner
from project.constants import TaskComplexityChoices, TaskStatusChoices, TaskTypeChoices
from project.models import Project, Task
from user.constants import UserRoleChoices
from user.models import User


class TaskPlannerEstimatePassthroughTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="tpln_client@wearelfb.com",
            username="tpln_client@wearelfb.com",
            password="Password123!",
            name="Tpl Client",
            role=UserRoleChoices.CLIENT,
        )
        self.staff = User.objects.create_user(
            email="tpln_staff@wearelfb.com",
            username="tpln_staff@wearelfb.com",
            password="Password123!",
            name="Tpl Staff",
        )
        self.project = Project.objects.create(name="Tpl Project", code="TPLN", client=self.client_user)
        self.session = BusinessSession.objects.create(
            session_id="tpln-session-001",
            user=self.staff,
        )
        init = planner.initialize_draft(session=self.session, project_id=self.project.id)
        self.draft_id = init["draft_id"]

    def test_populate_and_commit_passthrough(self):
        tasks = [
            {
                "draft_id": "t1",
                "name": "Logo design pass",
                "description": "Initial mockups",
                "estimated_hours": 6.5,
                "task_type": TaskTypeChoices.DESIGN,
                "complexity": TaskComplexityChoices.MEDIUM,
            }
        ]
        result = planner.populate_draft_tasks(self.draft_id, tasks)
        self.assertNotIn("error", result)

        commit = planner.commit_draft_task(self.draft_id)
        self.assertTrue(commit.get("success"))
        task = Task.objects.get(pk=commit["task_id"])
        self.assertEqual(task.task_type, TaskTypeChoices.DESIGN)
        self.assertEqual(task.complexity, TaskComplexityChoices.MEDIUM)
        self.assertEqual(task.estimated_hours, Decimal("6.50"))

    def test_invalid_task_type_rejected(self):
        result = planner.populate_draft_tasks(
            self.draft_id,
            [{"draft_id": "t1", "name": "Bad", "task_type": "not_valid"}],
        )
        self.assertIn("error", result)

    def test_hitl_form_args_include_estimate_fields(self):
        tasks = [
            {
                "draft_id": "t1",
                "name": "Logo design pass",
                "description": "Initial mockups",
                "estimated_hours": 6.5,
                "task_type": TaskTypeChoices.DESIGN,
                "complexity": TaskComplexityChoices.MEDIUM,
            }
        ]
        planner.populate_draft_tasks(self.draft_id, tasks)
        form = planner.get_draft_task_form_args(self.draft_id)
        self.assertEqual(form["estimated_hours"], 6.5)
        self.assertEqual(form["task_type"], TaskTypeChoices.DESIGN)
        self.assertEqual(form["complexity"], TaskComplexityChoices.MEDIUM)

    def test_apply_estimation_fields_preserves_explicit(self):
        task = Task(
            project=self.project,
            name="Explicit hours",
            task_type=TaskTypeChoices.WAREHOUSE,
            complexity=TaskComplexityChoices.SIMPLE,
            estimated_hours=Decimal("0.50"),
            status=TaskStatusChoices.AWAITING_APPROVAL,
        )
        from ai_agents.services.estimation import apply_estimation_fields

        mutated = apply_estimation_fields(task)
        self.assertEqual(mutated, [])
        self.assertEqual(task.task_type, TaskTypeChoices.WAREHOUSE)
        self.assertEqual(float(task.estimated_hours), 0.5)
