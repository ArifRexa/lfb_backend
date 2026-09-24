"""Tests for design-file intake messaging and post-create upload_prompt (#1403)."""

from django.test import TestCase

from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent
from ai_agents.schemas.comprehensive_extraction import ComprehensiveProjectExtraction
from ai_agents.services.project_creator import (
    GENERIC_UPLOAD_PROMPT_MESSAGE,
    ProjectCreationService,
    build_upload_prompt_payload,
)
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


class ClientHasDesignFileNormalizationTests(TestCase):
    def setUp(self):
        self.service = ProjectCreationService(llm=None)

    def _normalize(self, conversation: str, llm_flag: bool = False):
        extracted = ComprehensiveProjectExtraction(
            project_name="Test",
            work_type_name="Apparel",
            short_description="Shirts",
            detailed_requirements="100 shirts",
            client_has_design_file=llm_flag,
        )
        return self.service._normalize_client_has_design_file(
            extracted, conversation
        )

    def test_have_design_file(self):
        result = self._normalize("User: I have a design file\n")
        self.assertTrue(result.client_has_design_file)

    def test_have_logo_ready(self):
        result = self._normalize("User: I have a logo ready for printing\n")
        self.assertTrue(result.client_has_design_file)

    def test_no_file(self):
        result = self._normalize("User: No file, please create the artwork\n")
        self.assertFalse(result.client_has_design_file)

    def test_no_mention(self):
        result = self._normalize(
            "User: I need 100 t-shirts\nAssistant: What sizes?\n"
        )
        self.assertFalse(result.client_has_design_file)


class UploadPromptPayloadTests(TestCase):
    def test_generic_when_flag_false(self):
        payload = build_upload_prompt_payload(
            42, project_code="1001", client_has_design_file=False
        )
        self.assertEqual(payload["message"], GENERIC_UPLOAD_PROMPT_MESSAGE)
        self.assertEqual(payload["project_id"], 42)
        self.assertEqual(payload["project_code"], "1001")
        self.assertEqual(payload["content_type"], "project.project")
        self.assertNotIn("purpose", payload)

    def test_design_specific_when_flag_true(self):
        payload = build_upload_prompt_payload(
            7, project_code="2002", client_has_design_file=True
        )
        self.assertIn("design file or logo", payload["message"].lower())
        self.assertEqual(payload["purpose"], "design_artwork")
        self.assertEqual(payload["project_code"], "2002")

    def test_always_includes_project_id_and_content_type(self):
        for flag in (True, False):
            payload = build_upload_prompt_payload(1, client_has_design_file=flag)
            self.assertEqual(payload["project_id"], 1)
            self.assertEqual(payload["content_type"], "project.project")
            self.assertIn("message", payload)


class DesignUploadPromptRegressionTests(TestCase):
    def test_system_prompt_includes_upload_after_confirm_guidance(self):
        agent = ProfessionalProjectManagerAgent()
        prompt = agent.get_system_prompt()
        self.assertIn(
            "You can upload your design file right after you confirm the project.",
            prompt,
        )

    def test_client_overlay_includes_design_upload_rules(self):
        user = _make_client_user()
        token = set_acting_user(user)
        try:
            agent = ProfessionalProjectManagerAgent()
            overlay = agent._client_portal_overlay()
            self.assertIn("Design file upload", overlay)
            self.assertIn(
                "You can upload your design file right after you confirm",
                overlay,
            )
            self.assertIn("optional", overlay.lower())
        finally:
            reset_acting_user(token)
