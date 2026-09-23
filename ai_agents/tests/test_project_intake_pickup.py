"""Tests for pickup vs ship-to handling in project intake (#1402)."""

from django.test import TestCase

from ai_agents.agents.professional_project_manager import ProfessionalProjectManagerAgent
from ai_agents.schemas.comprehensive_extraction import ComprehensiveProjectExtraction
from ai_agents.services.project_creator import ProjectCreationService
from ai_agents.tools._scope import reset_acting_user, set_acting_user
from client.models import ClientMembership, ClientProfile
from project.models import DeliveryMethod
from project.pdf_branding import LFB_COMPANY_ADDRESS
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


class PickupPromptTests(TestCase):
    def test_system_prompt_includes_pickup_rules_and_address(self):
        agent = ProfessionalProjectManagerAgent()
        prompt = agent.get_system_prompt()
        self.assertIn("requires_address", prompt)
        self.assertIn(LFB_COMPANY_ADDRESS, prompt)
        self.assertIn("never", prompt.lower())

    def test_client_overlay_includes_pickup_location(self):
        user = _make_client_user()
        token = set_acting_user(user)
        try:
            agent = ProfessionalProjectManagerAgent()
            overlay = agent._client_portal_overlay()
            self.assertIn("Pickup vs ship-to", overlay)
            self.assertIn(LFB_COMPANY_ADDRESS, overlay)
        finally:
            reset_acting_user(token)


class NormalizeDeliveryFieldsTests(TestCase):
    def setUp(self):
        self.pickup_dm, _ = DeliveryMethod.objects.get_or_create(
            name="I will pickup",
            defaults={"requires_address": False},
        )
        self.pickup_dm.requires_address = False
        self.pickup_dm.save(update_fields=["requires_address"])

        self.ship_dm, _ = DeliveryMethod.objects.get_or_create(
            name="Deliver to Me",
            defaults={"requires_address": True},
        )
        self.ship_dm.requires_address = True
        self.ship_dm.save(update_fields=["requires_address"])

        self.service = ProjectCreationService(llm=None)

    def _minimal_extraction(self, **overrides):
        base = {
            "project_name": "Test",
            "work_type_name": "Apparel",
            "short_description": "T-shirts",
            "detailed_requirements": "100 shirts",
        }
        base.update(overrides)
        return ComprehensiveProjectExtraction(**base)

    def test_pickup_clears_shipping_flags(self):
        extracted = self._minimal_extraction(
            delivery_method_mentioned="I will like to pick up",
            needs_shipping_address=True,
            shipping_address="123 Main St",
            shipping_city="Memphis",
        )
        normalized = self.service._normalize_delivery_fields(extracted)
        self.assertFalse(normalized.needs_shipping_address)
        self.assertIsNone(normalized.shipping_address)
        self.assertIsNone(normalized.shipping_city)

    def test_delivery_section_includes_pickup_location(self):
        extracted = self._minimal_extraction(
            delivery_method_id=self.pickup_dm.id,
            delivery_method_mentioned=self.pickup_dm.name,
            needs_shipping_address=False,
        )
        section = self.service._build_delivery_section(extracted)
        self.assertIn("Pickup location:", section)
        self.assertIn(LFB_COMPANY_ADDRESS, section)
        self.assertNotIn("Recipient:", section)
