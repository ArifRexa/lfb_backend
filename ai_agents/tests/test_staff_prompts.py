"""
Regression tests for internal (staff) Bravo prompt content.

Week 3 Tuesday — ensures staff directive is present, client directive absent,
and Monday client prompt work is not regressed.
"""

from django.test import TestCase

from ai_agents.agents.project_management_agent import ProjectManagementAgent
from ai_agents.agents.supervisor_agent import SupervisorAgent
from ai_agents.prompts.voice import get_voice_prompt
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from client.models import ClientMembership, ClientProfile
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


class StaffVoicePromptTests(TestCase):
    def test_staff_voice_has_internal_directive(self):
        token = set_acting_user(None)
        try:
            prompt = get_voice_prompt()
            self.assertIn("Internal Bravo — House Rules", prompt)
            self.assertIn("CO", prompt)
            self.assertIn("PO", prompt)
            self.assertIn("vertical", prompt.lower())
            self.assertIn("finished product", prompt.lower())
            self.assertNotIn("Client-Facing Bravo — House Rules", prompt)
        finally:
            reset_acting_user(token)

    def test_client_voice_still_has_client_directive_not_staff(self):
        prompt = get_voice_prompt(persona="growing_brand")
        self.assertIn("Client-Facing Bravo — House Rules", prompt)
        self.assertNotIn("Internal Bravo — House Rules", prompt)


class SupervisorPromptTests(TestCase):
    def test_supervisor_no_misleading_client_routing(self):
        agent = SupervisorAgent()
        prompt = agent._get_system_prompt({})
        self.assertIn("staff only", prompt.lower())
        self.assertNotIn("CLIENT USER NOTE", prompt)
        self.assertNotIn("route to [ROUTE:project_management]", prompt.lower())


class ProjectManagementPromptTests(TestCase):
    def test_project_management_is_staff_focused(self):
        agent = ProjectManagementAgent()
        prompt = agent._get_system_prompt({})
        self.assertIn("Staff only", prompt)
        self.assertNotIn("CLIENT USER RULES", prompt)
        self.assertNotIn("browse_lfb_portfolio is ONLY for", prompt)
