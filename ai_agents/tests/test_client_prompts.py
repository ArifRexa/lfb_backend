"""
Regression tests for client-facing Bravo prompt content.

Week 3 Monday — ensures client prompts follow value framing and do not leak
internal names, tool references in examples, or vault paths to client output.
"""

from django.test import TestCase

from ai_agents.agents.client_agent import ClientAgent
from ai_agents.agents.client_team_onboarding_agent import ClientTeamOnboardingAgent
from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.prompts.vault_usage import (
    CLIENT_VAULT_USAGE_PROMPT,
    VAULT_USAGE_PROMPT,
    get_vault_usage_prompt,
)
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from client.models import ClientMembership, ClientProfile
from social.bravo_prompts import NARRATIVE_PROMPT
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _make_client_user(name="Client"):
    global _counter
    _counter += 1
    uid = _counter
    user = User.objects.create_user(
        email=f"{name.lower()}_{uid}@example.com",
        username=f"client_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
    )
    ClientProfile.objects.create(
        user=user,
        company_name=f"{name} Co",
        email=user.email,
    )
    ClientMembership.objects.get(user=user)
    return user


class ClientVoicePromptTests(TestCase):
    def test_client_persona_prompt_has_value_framing(self):
        prompt = get_voice_prompt(persona="growing_brand")
        self.assertIn("Value framing", prompt)
        self.assertIn("client's perspective", prompt)

    def test_client_persona_prompt_no_internal_staff_examples(self):
        prompt = get_voice_prompt(persona="solo_operator")
        self.assertNotIn("Mariel", prompt)
        self.assertNotIn("get_my_permissions", prompt)
        self.assertNotIn("flag_for_teammate", prompt)

    def test_client_persona_prompt_blocks_internal_leakage(self):
        prompt = get_voice_prompt(persona="hands_off")
        self.assertIn("PO numbers", prompt)
        self.assertIn("internal IDs", prompt)
        self.assertIn("tool names", prompt)

    def test_staff_voice_prompt_skips_client_house_rules(self):
        prompt = get_voice_prompt(persona=None)
        self.assertNotIn("Client-Facing Bravo — House Rules", prompt)
        self.assertIn("Reply Format — Chips on Every Turn", prompt)


class VaultUsagePromptTests(TestCase):
    def test_staff_gets_full_vault_prompt(self):
        token = set_acting_user(None)
        try:
            self.assertEqual(get_vault_usage_prompt(), VAULT_USAGE_PROMPT)
            self.assertIn("Cite the note path", get_vault_usage_prompt())
        finally:
            reset_acting_user(token)

    def test_client_gets_safe_vault_prompt(self):
        user = _make_client_user()
        token = set_acting_user(user)
        try:
            prompt = get_vault_usage_prompt()
            self.assertEqual(prompt, CLIENT_VAULT_USAGE_PROMPT)
            self.assertIn("Never expose internals", prompt)
            self.assertNotIn("Cite the note path", prompt)
        finally:
            reset_acting_user(token)


class ClientAgentPromptTests(TestCase):
    def test_client_portal_prompt_has_value_framing(self):
        agent = ClientAgent()
        prompt = agent._get_system_prompt({})
        self.assertIn("Value framing", prompt)
        self.assertIn("from their perspective", prompt)

    def test_client_portal_prompt_no_hitl_or_status_codes(self):
        agent = ClientAgent()
        prompt = agent._get_system_prompt({})
        self.assertNotIn("HITL", prompt)
        self.assertNotIn("status: REVIEW", prompt)
        self.assertIn("ready for your review", prompt)

    def test_client_portal_playbook_separates_internal_tools(self):
        agent = ClientAgent()
        prompt = agent._get_system_prompt({})
        self.assertIn("internal tool names for your use only", prompt)


class ClientOnboardingPromptTests(TestCase):
    def test_onboarding_no_internal_staff_examples(self):
        agent = ClientTeamOnboardingAgent()
        prompt = agent._get_system_prompt({})
        self.assertNotIn("Mariel", prompt)
        self.assertIn("design for review", prompt)


class ProjectIntakeOverlayTests(TestCase):
    def test_client_session_gets_portal_overlay(self):
        user = _make_client_user()
        token = set_acting_user(user)
        try:
            agent = ProfessionalProjectManagerAgent()
            overlay = agent._client_portal_overlay()
            self.assertIn("CLIENT PORTAL SESSION", overlay)
            self.assertIn("Skip Phase 4 client association", overlay)
            self.assertIn("Pickup vs ship-to", overlay)
            self.assertIn("Design file upload", overlay)
        finally:
            reset_acting_user(token)

    def test_staff_session_has_no_portal_overlay(self):
        token = set_acting_user(None)
        try:
            agent = ProfessionalProjectManagerAgent()
            self.assertEqual(agent._client_portal_overlay(), "")
        finally:
            reset_acting_user(token)


class SocialNarrativePromptTests(TestCase):
    def test_narrative_prompt_is_client_perspective(self):
        self.assertIn("your posts", NARRATIVE_PROMPT)
        self.assertIn("NEVER mention internal tools", NARRATIVE_PROMPT)
