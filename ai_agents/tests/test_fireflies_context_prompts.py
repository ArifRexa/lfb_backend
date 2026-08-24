"""
Tests for Fireflies context extraction prompt loader (Phase 1 Day 6).

Run:
    uv run python manage.py test ai_agents.tests.test_fireflies_context_prompts -v2
"""

import os

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from ai_agents.models import Badge, BadgeType, SystemPromptTemplate
from ai_agents.services import fireflies_context_prompts as prompts_mod
from ai_agents.services.fireflies_context_prompts import (
    PROMPT_KEY_BASE,
    PROMPT_KEY_BY_MODEL,
    build_context_for_object,
    get_extraction_prompt_for_object,
)
from client.models import ClientProfile, Order
from project.constants import TaskStatusChoices
from project.models import Project, Task
from quoting.models import Proposal
from user.constants import UserRoleChoices
from user.models import User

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


class FirefliesContextPromptTests(TestCase):
    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()
        self.project = Project.objects.create(
            name="Prompt Project",
            code=f"P{_uid()}",
            client=self.client_user,
            created_by=self.staff,
        )
        self.task = Task.objects.create(
            name="Design mockups",
            project=self.project,
            status=TaskStatusChoices.IN_PROGRESS,
            assignee=self.staff,
        )
        project_ct = ContentType.objects.get_for_model(Project)
        self.badge = Badge.objects.create(
            badge_type=BadgeType.WARNING,
            description="PO-087 ThinkThreads — no confirmation in 4 days",
            rule_key="po_no_confirmation",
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
            title="Q4 Merch Engagement",
        )

        # Ensure seeded templates are present (migration may already have them)
        for model, key in PROMPT_KEY_BY_MODEL.items():
            self.assertIsNotNone(
                SystemPromptTemplate.get_active(key),
                f"Missing active template for {key}",
            )
        self.assertIsNotNone(SystemPromptTemplate.get_active(PROMPT_KEY_BASE))

    def test_badge_prompt_includes_description_and_substitutes_context(self):
        prompt = get_extraction_prompt_for_object(self.badge)
        self.assertIsNotNone(prompt)
        self.assertTrue(len(prompt) > 0)
        self.assertIn(self.badge.description, prompt)
        self.assertNotIn("{context}", prompt)
        self.assertIn("Read this transcript", prompt)
        self.assertIn("badge", prompt.lower())

    def test_task_prompt_non_empty(self):
        prompt = get_extraction_prompt_for_object(self.task)
        self.assertIsNotNone(prompt)
        self.assertIn("Design mockups", prompt)
        self.assertIn(TaskStatusChoices.IN_PROGRESS, prompt)
        self.assertNotIn("{context}", prompt)

    def test_project_prompt_includes_task_list(self):
        prompt = get_extraction_prompt_for_object(self.project)
        self.assertIsNotNone(prompt)
        self.assertIn("Prompt Project", prompt)
        self.assertIn("Design mockups", prompt)
        self.assertNotIn("{context}", prompt)

    def test_order_prompt_non_empty(self):
        prompt = get_extraction_prompt_for_object(self.order)
        self.assertIsNotNone(prompt)
        self.assertIn(str(self.order.code), prompt)
        self.assertNotIn("{context}", prompt)

    def test_proposal_prompt_non_empty(self):
        prompt = get_extraction_prompt_for_object(self.proposal)
        self.assertIsNotNone(prompt)
        self.assertIn("Q4 Merch Engagement", prompt)
        self.assertNotIn("{context}", prompt)

    def test_missing_template_returns_none(self):
        SystemPromptTemplate.objects.filter(
            key="fireflies_context_extract_badge"
        ).update(is_active=False)
        prompt = get_extraction_prompt_for_object(self.badge)
        self.assertIsNone(prompt)

    def test_unsupported_object_returns_none(self):
        self.assertIsNone(get_extraction_prompt_for_object(self.staff))

    def test_badge_context_builder_includes_description(self):
        context = build_context_for_object(self.badge)
        self.assertIn(self.badge.description, context)
        self.assertIn("description=", context)

    def test_module_does_not_import_llm(self):
        source = open(prompts_mod.__file__, encoding="utf-8").read()
        self.assertNotIn("get_llm", source)
        self.assertNotIn("openai", source.lower())
        self.assertNotIn("anthropic", source.lower())
