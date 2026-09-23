"""A9 — CreateOpportunityFromConversationTool → shared intake service."""

from django.test import TestCase, override_settings

from ai_agents.models import Badge
from ai_agents.tools.opportunity_conversation_tools import CreateOpportunityFromConversationTool
from project.constants import OpportunityTypeChoices
from project.models import Opportunity
from user.constants import UserRoleChoices
from user.models import User


@override_settings(BADGE_EVALUATION_MODE="sync")
class CreateOpportunityFromConversationToolTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="conv_client@wearelfb.com",
            username="conv_client@wearelfb.com",
            password="Password123!",
            name="Conv Client",
            role=UserRoleChoices.CLIENT,
        )
        User.objects.create_user(
            email="jana@wearelfb.com",
            username="jana@wearelfb.com",
            password="Password123!",
            name="Jana",
            role=UserRoleChoices.OWNER,
            is_active=True,
        )
        self.tool = CreateOpportunityFromConversationTool()

    def test_tool_creates_opportunity_with_context_and_intake_answers(self):
        with self.captureOnCommitCallbacks(execute=True):
            result = self.tool._run(
                client_id=self.client_user.id,
                title="Desert Sky phase 2 merch",
                conversation_text="Michael: need hoodies by fall. Rush standard.",
                opportunity_type="merchandise",
                scope_summary="Hoodies and tees",
                intake_answers={
                    "client_relationship": "existing",
                    "timeline": "standard — October delivery",
                    "scope_size": "500 units merch run",
                },
            )
        self.assertTrue(result.get("success"))
        opp = Opportunity.objects.get(pk=result["opportunity_id"])
        self.assertIn("Michael", opp.context_document)
        self.assertEqual(opp.intake_answers.get("scope_size"), "500 units merch run")
        self.assertEqual(opp.opportunity_type, OpportunityTypeChoices.MERCHANDISE)
        self.assertIsNotNone(opp.assigned_pm_id)
        self.assertTrue(
            Badge.objects.filter(
                rule_key="opportunity_pm_intake",
                owner_id=opp.assigned_pm_id,
                object_id=opp.pk,
            ).exists()
        )

    def test_missing_client_id_fails_without_create(self):
        before = Opportunity.objects.count()
        result = self.tool._run(
            client_id=0,
            title="Should fail",
            conversation_text="notes",
        )
        self.assertFalse(result.get("success"))
        self.assertEqual(Opportunity.objects.count(), before)

    def test_follow_up_questions_when_intake_incomplete(self):
        result = self.tool._run(
            client_id=self.client_user.id,
            title="Desert Sky phase 2",
            conversation_text="notes only",
            intake_answers={},
        )
        self.assertFalse(result.get("success"))
        self.assertEqual(result.get("status"), "needs_followup")
        self.assertGreaterEqual(len(result.get("follow_up_questions", [])), 2)
        self.assertLessEqual(len(result.get("follow_up_questions", [])), 3)
