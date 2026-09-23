"""B12 — POST /api/v1/project/opportunities/intake/"""

from rest_framework import status
from rest_framework.test import APITestCase
from django.test import override_settings

from ai_agents.models import Badge
from project.constants import OpportunityTypeChoices
from project.models import Opportunity
from user.models import User
from user.constants import UserRoleChoices


@override_settings(BADGE_EVALUATION_MODE="sync")
class OpportunityIntakeAPITests(APITestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="intake_client@wearelfb.com",
            username="intake_client@wearelfb.com",
            password="Password123!",
            name="Intake Client",
            role=UserRoleChoices.CLIENT,
        )
        self.owner = User.objects.create_user(
            email="intake_owner@wearelfb.com",
            username="intake_owner@wearelfb.com",
            password="Password123!",
            name="Owner",
            role=UserRoleChoices.OWNER,
        )
        self.jana = User.objects.create_user(
            email="jana@wearelfb.com",
            username="jana@wearelfb.com",
            password="Password123!",
            name="Jana",
            role=UserRoleChoices.OWNER,
            is_active=True,
        )
        self.caroline = User.objects.create_user(
            email="caroline@wearelfb.com",
            username="caroline@wearelfb.com",
            password="Password123!",
            name="Caroline",
            role=UserRoleChoices.OWNER,
            is_active=True,
        )

    def test_intake_creates_opportunity_and_routes_merch_to_jana(self):
        self.client.force_authenticate(user=self.owner)
        url = "/api/v1/project/opportunities/intake/"
        payload = {
            "client_id": self.client_user.id,
            "title": "Varsity merch phase 2",
            "opportunity_type": "merchandise",
            "scope_summary": "Hoodies and tees",
            "intake_answers": {"rush": "standard"},
            "context_document": "Michael pasted notes here",
        }
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data.get("success"))
        opp = Opportunity.objects.get(pk=response.data["opportunity_id"])
        self.assertEqual(opp.intake_answers.get("rush"), "standard")
        self.assertEqual(opp.assigned_pm_id, self.jana.id)

    def test_intake_design_routes_caroline_when_configured(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            "/api/v1/project/opportunities/intake/",
            {
                "client_id": self.client_user.id,
                "title": "Brand refresh",
                "opportunity_type": OpportunityTypeChoices.DESIGN,
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        opp = Opportunity.objects.get(pk=response.data["opportunity_id"])
        self.assertEqual(opp.assigned_pm_id, self.caroline.id)

    def test_unauthenticated_returns_401(self):
        response = self.client.post(
            "/api/v1/project/opportunities/intake/",
            {"client_id": self.client_user.id, "title": "X"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_client_role_forbidden(self):
        self.client.force_authenticate(user=self.client_user)
        response = self.client.post(
            "/api/v1/project/opportunities/intake/",
            {"client_id": self.client_user.id, "title": "X"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_missing_title_returns_400(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            "/api/v1/project/opportunities/intake/",
            {"client_id": self.client_user.id, "title": ""},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pm_intake_badge_created_for_assigned_pm(self):
        self.client.force_authenticate(user=self.owner)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/v1/project/opportunities/intake/",
                {
                    "client_id": self.client_user.id,
                    "title": "Merch drop",
                    "opportunity_type": "merchandise",
                },
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        opp = Opportunity.objects.get(pk=response.data["opportunity_id"])
        self.assertTrue(
            Badge.objects.filter(
                rule_key="opportunity_pm_intake",
                owner_id=opp.assigned_pm_id,
                object_id=opp.pk,
            ).exists()
        )
