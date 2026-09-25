"""
Regression tests for Fireflies context apply validation, upsell, and follow-up actions.
"""

import os
from datetime import timedelta

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from ai_agents.services.fireflies_context_apply_validation import (
    ApplyValidationError,
    validate_apply_selection,
)
from ai_agents.services.fireflies_context_execution import (
    FirefliesContextExecutionService,
)
from client.models import ClientProfile
from integration.models import (
    FirefliesContextInitiationSource,
    FirefliesContextInjection,
    FirefliesContextInjectionStatus,
    FirefliesMeeting,
)
from project.constants import OpportunityStatusChoices, TaskStatusChoices
from project.models import Opportunity, Project, Task
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


class FirefliesContextApplyValidationTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_apply_val_{uid}@example.com",
            username=f"staff_apply_val_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"client_apply_{uid}@example.com",
            username=f"client_apply_{uid}",
            name="Client A",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.client_profile = ClientProfile.objects.create(
            user=self.client_user,
            company_name="Client A Corp",
            email=self.client_user.email,
        )
        self.other_client = User.objects.create_user(
            email=f"client_other_{uid}@example.com",
            username=f"client_other_{uid}",
            name="Client B",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.other_client_profile = ClientProfile.objects.create(
            user=self.other_client,
            company_name="Client B Corp",
            email=self.other_client.email,
        )
        self.project = Project.objects.create(
            name="Apply Project",
            code=f"P{uid}",
            created_by=self.staff,
            client=self.client_user,
        )
        self.other_project = Project.objects.create(
            name="Other Project",
            code=f"P{uid}B",
            created_by=self.staff,
            client=self.other_client,
        )
        self.sibling_project = Project.objects.create(
            name="Sibling Apply Project",
            code=f"P{uid}S",
            created_by=self.staff,
            client=self.client_user,
        )
        self.task = Task.objects.create(
            project=self.project,
            name="Allowed Task",
            status=TaskStatusChoices.IN_PROGRESS,
        )
        self.other_task = Task.objects.create(
            project=self.other_project,
            name="Forbidden Task",
            status=TaskStatusChoices.IN_PROGRESS,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-apply-val-{uid}",
            title="Validation Meeting",
            transcript_text="task updates",
            ingestion_source="link_attach",
        )
        profile = self.client_profile
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            metadata={
                "scope": {
                    "client_profile_id": profile.id,
                    "project_id": self.project.id,
                },
            },
            extracted_items=[
                {
                    "item_id": "item-val-1",
                    "statement": "Signage is done",
                    "action_type": "status_change",
                    "routing_group": "sibling",
                    "client_scope": {
                        "client_profile_id": profile.id,
                        "client_user_id": self.client_user.id,
                        "client_label": "Client A",
                    },
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "task",
                        "object_id": self.task.id,
                        "display_name": "Allowed Task",
                        "confidence": 0.85,
                        "confidence_tier": "high",
                    },
                    "match_candidates": [
                        {
                            "app_label": "project",
                            "content_type": "task",
                            "object_id": self.task.id,
                            "display_name": "Allowed Task",
                            "confidence": 0.85,
                            "confidence_tier": "high",
                        },
                    ],
                    "proposed_actions": [
                        {
                            "action_key": "mark_task_completed",
                            "label": "Mark completed",
                            "is_default": True,
                        },
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
            ],
        )

    def test_rejects_arbitrary_matched_object_not_in_candidates(self):
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-val-1",
                    "action_key": "mark_task_completed",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "task",
                        "object_id": self.other_task.id,
                    },
                },
            ],
        )
        self.assertEqual(result["applied_count"], 0)
        self.assertEqual(result["error_count"], 1)
        self.assertIn("match_candidates", result["errors"][0]["error"])
        self.other_task.refresh_from_db()
        self.assertEqual(self.other_task.status, TaskStatusChoices.IN_PROGRESS)

    def test_rejects_unproposed_action_key(self):
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-val-1",
                    "action_key": "resolve_badge",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "task",
                        "object_id": self.task.id,
                    },
                },
            ],
        )
        self.assertEqual(result["applied_count"], 0)
        self.assertEqual(result["error_count"], 1)
        self.assertIn("was not proposed", result["errors"][0]["error"])

    def test_add_to_project_notes_without_matched_object_on_project_injection(self):
        item = {
            "item_id": "item-val-notes",
            "statement": "Budget approved",
            "proposed_actions": [
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": True,
                },
            ],
        }
        resolved = validate_apply_selection(
            self.injection,
            item,
            {"item_id": "item-val-notes", "action_key": "add_to_project_notes"},
        )
        self.assertIsNone(resolved)

        self.injection.extracted_items = [item]
        self.injection.save(update_fields=["extracted_items", "updated_at"])
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-val-notes",
                    "action_key": "add_to_project_notes",
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.project.refresh_from_db()
        self.assertIn("Budget approved", self.project.description)
        self.assertIn("Fireflies context", self.project.brief)

    def test_add_to_project_notes_requires_resolvable_project(self):
        task_ct = ContentType.objects.get_for_model(Task)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-apply-val-task-{_uid()}",
            title="Task-only meeting",
            transcript_text="note",
            ingestion_source="link_attach",
        )
        injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=task_ct,
            object_id=self.task.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "item-no-project",
                    "statement": "Orphan note",
                    "proposed_actions": [
                        {
                            "action_key": "add_to_project_notes",
                            "label": "Add note",
                            "is_default": True,
                        },
                    ],
                },
            ],
        )
        self.task.project = None
        self.task.save(update_fields=["project", "updated_at"])

        with self.assertRaises(ApplyValidationError) as ctx:
            validate_apply_selection(
                injection,
                injection.extracted_items[0],
                {"item_id": "item-no-project", "action_key": "add_to_project_notes"},
            )
        self.assertIn("matched_object is required", str(ctx.exception))

    def _notes_item_with_task_only_candidates(self, item_id: str = "item-val-notes-picker"):
        profile = self.client_profile
        return {
            "item_id": item_id,
            "statement": "Picker note body",
            "action_type": "information",
            "client_scope": {
                "client_profile_id": profile.id,
                "client_user_id": self.client_user.id,
                "client_label": "Client A",
            },
            "match_candidates": [
                {
                    "app_label": "project",
                    "content_type": "task",
                    "object_id": self.task.id,
                    "display_name": "Allowed Task",
                    "confidence": 0.85,
                    "confidence_tier": "high",
                },
            ],
            "proposed_actions": [
                {
                    "action_key": "add_to_project_notes",
                    "label": "Add to project notes",
                    "is_default": True,
                },
                {"action_key": "skip", "label": "Skip"},
            ],
        }

    def test_add_to_project_notes_accepts_project_not_in_candidates_in_scope(self):
        item = self._notes_item_with_task_only_candidates()
        matched = {
            "app_label": "project",
            "content_type": "project",
            "object_id": self.sibling_project.id,
        }
        resolved = validate_apply_selection(
            self.injection,
            item,
            {
                "item_id": item["item_id"],
                "action_key": "add_to_project_notes",
                "matched_object": matched,
            },
        )
        self.assertEqual(resolved["object_id"], self.sibling_project.id)

        self.injection.extracted_items = [item]
        self.injection.save(update_fields=["extracted_items", "updated_at"])
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": item["item_id"],
                    "action_key": "add_to_project_notes",
                    "matched_object": matched,
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        self.sibling_project.refresh_from_db()
        self.assertIn("Picker note body", self.sibling_project.description)
        self.project.refresh_from_db()
        self.assertNotIn("Picker note body", self.project.description or "")

    def test_add_to_project_notes_rejects_project_out_of_scope_not_in_candidates(self):
        item = self._notes_item_with_task_only_candidates("item-val-notes-oos")
        with self.assertRaises(ApplyValidationError) as ctx:
            validate_apply_selection(
                self.injection,
                item,
                {
                    "item_id": item["item_id"],
                    "action_key": "add_to_project_notes",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "project",
                        "object_id": self.other_project.id,
                    },
                },
            )
        self.assertIn("outside the injection scope", str(ctx.exception))
        self.assertNotIn("match_candidates", str(ctx.exception))

    def test_add_to_project_notes_rejects_nonexistent_project(self):
        item = self._notes_item_with_task_only_candidates("item-val-notes-missing")
        missing_id = 999_999_991
        with self.assertRaises(ApplyValidationError) as ctx:
            validate_apply_selection(
                self.injection,
                item,
                {
                    "item_id": item["item_id"],
                    "action_key": "add_to_project_notes",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "project",
                        "object_id": missing_id,
                    },
                },
            )
        self.assertIn("does not exist", str(ctx.exception))
        self.assertIn(str(missing_id), str(ctx.exception))


class FirefliesContextStoryActionsTests(TestCase):
    def setUp(self):
        uid = _uid()
        self.staff = User.objects.create_user(
            email=f"staff_story_{uid}@example.com",
            username=f"staff_story_{uid}",
            name="Staff",
            password="Password123",
            role=UserRoleChoices.ADMIN,
            is_active=True,
        )
        self.client_user = User.objects.create_user(
            email=f"client_story_{uid}@example.com",
            username=f"client_story_{uid}",
            name="MSB Client",
            password="Password123",
            role=UserRoleChoices.CLIENT,
            is_active=True,
        )
        self.project = Project.objects.create(
            name="MSB Q4 Engagement",
            code=f"P{uid}",
            created_by=self.staff,
            client=self.client_user,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        meeting = FirefliesMeeting.objects.create(
            fireflies_id=f"ff-story-{uid}",
            title="MSB strategy meeting",
            transcript_text="add social media management starting October",
            ingestion_source="link_attach",
        )
        self.injection = FirefliesContextInjection.objects.create(
            meeting=meeting,
            content_type=project_ct,
            object_id=self.project.id,
            status=FirefliesContextInjectionStatus.EXTRACTED,
            initiation_source=FirefliesContextInitiationSource.LINK,
            extracted_items=[
                {
                    "item_id": "item-upsell-1",
                    "statement": "Add social media management starting October",
                    "speaker": "Andy",
                    "timestamp": "12:00",
                    "action_type": "scope_change",
                    "routing_group": "current_target",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "project",
                        "object_id": self.project.id,
                        "display_name": self.project.name,
                        "confidence": 0.9,
                        "confidence_tier": "high",
                    },
                    "match_candidates": [
                        {
                            "app_label": "project",
                            "content_type": "project",
                            "object_id": self.project.id,
                            "display_name": self.project.name,
                            "confidence": 0.9,
                            "confidence_tier": "high",
                        },
                    ],
                    "proposed_actions": [
                        {
                            "action_key": "create_upsell_opportunity",
                            "label": "Create upsell opportunity",
                            "is_default": True,
                        },
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
                {
                    "item_id": "item-follow-1",
                    "statement": "Client will send the final logo file tomorrow",
                    "speaker": "Caroline",
                    "timestamp": "18:30",
                    "action_type": "follow_up",
                    "routing_group": "unmatched",
                    "matched_object": None,
                    "match_candidates": [],
                    "proposed_actions": [
                        {
                            "action_key": "create_follow_up",
                            "label": "Create follow-up reminder",
                            "is_default": True,
                        },
                        {"action_key": "skip", "label": "Skip"},
                    ],
                },
            ],
        )

    def test_story3_create_upsell_opportunity(self):
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-upsell-1",
                    "action_key": "create_upsell_opportunity",
                    "matched_object": {
                        "app_label": "project",
                        "content_type": "project",
                        "object_id": self.project.id,
                    },
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        opp = Opportunity.objects.get(client=self.client_user, project=self.project)
        self.assertEqual(opp.status, OpportunityStatusChoices.NEW)
        self.assertFalse(opp.is_net_new)
        self.assertTrue(opp.needs_proposal)
        self.assertEqual(opp.source, "fireflies_context")
        self.assertIn("social", opp.title.lower() + opp.scope_summary.lower())

    def test_story6_create_follow_up_reminder(self):
        due = timezone.now() + timedelta(days=1)
        result = FirefliesContextExecutionService.apply_injection(
            self.injection,
            user=self.staff,
            selections=[
                {
                    "item_id": "item-follow-1",
                    "action_key": "create_follow_up",
                    "due_date": due,
                },
            ],
        )
        self.assertEqual(result["applied_count"], 1)
        task = Task.objects.filter(project=self.project, name__startswith="Follow-up:").first()
        self.assertIsNotNone(task)
        self.assertEqual(task.status, TaskStatusChoices.AWAITING_APPROVAL)
        self.assertIsNotNone(task.due_at)
        self.assertTrue(result["applied"][0]["result"]["follow_up"])
