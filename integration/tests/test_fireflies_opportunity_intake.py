"""A9 — Fireflies new-prospect intake hint (no auto-create)."""

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from ai_agents.models import ActionItemBadge
from integration.models import FirefliesMeeting
from ai_agents.models import ActionItemBadge
from integration.services.fireflies_opportunity_intake import (
    PROSPECT_NOTE,
    PROSPECT_OFFER_RULE_KEY,
    build_prospect_opportunity_offer,
    enrich_intake_badge_for_prospect,
    meeting_suggests_new_opportunity,
)
from integration.tasks import _create_intake_badges_for_meeting
from project.models import Opportunity, Project
from user.constants import UserRoleChoices
from user.models import User

class FirefliesProspectIntakeTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            email="ff_staff@wearelfb.com",
            username="ff_staff@wearelfb.com",
            password="Password123!",
            name="Staff",
            role=UserRoleChoices.ADMIN,
        )
        self.client_user = User.objects.create_user(
            email="ff_client@wearelfb.com",
            username="ff_client@wearelfb.com",
            password="Password123!",
            name="Known Client",
            role=UserRoleChoices.CLIENT,
        )
        self.project = Project.objects.create(
            name="Linked", code="FFLK", client=self.client_user
        )

    def _meeting(self, **kwargs):
        fid = kwargs.pop("fireflies_id", None) or f"ff-prospect-{FirefliesMeeting.objects.count() + 1}"
        defaults = {
            "fireflies_id": fid,
            "title": "Discovery call",
            "meeting_date": timezone.now(),
            "organizer_email": self.staff.email,
            "recorded_by": self.staff,
            "participants": [{"name": "Stranger", "email": "stranger@unknown.com"}],
            "summary": "New brand exploring merch.",
        }
        defaults.update(kwargs)
        return FirefliesMeeting.objects.create(**defaults)

    def test_no_project_no_client_match_suggests_opportunity(self):
        meeting = self._meeting()
        self.assertTrue(meeting_suggests_new_opportunity(meeting))

    def test_linked_project_not_suggested(self):
        meeting = self._meeting(project=self.project)
        self.assertFalse(meeting_suggests_new_opportunity(meeting))

    def test_intake_badge_enriched_no_opportunity_created(self):
        meeting = self._meeting()
        before = Opportunity.objects.count()
        badge = _create_intake_badges_for_meeting(meeting, self.staff)
        self.assertIsNotNone(badge)
        badge.refresh_from_db()
        self.assertIn(PROSPECT_NOTE, badge.description)
        self.assertEqual(Opportunity.objects.count(), before)

    def test_structured_offer_payload(self):
        meeting = self._meeting()
        offer = build_prospect_opportunity_offer(meeting)
        self.assertEqual(offer["offer_type"], "create_opportunity_from_meeting")
        self.assertEqual(len(offer["follow_up_questions"]), 3)

    def test_intake_badge_uses_prospect_offer_rule(self):
        meeting = self._meeting()
        badge = _create_intake_badges_for_meeting(meeting, self.staff)
        badge.refresh_from_db()
        self.assertEqual(badge.rule_key, "fireflies_intake")
        offer_badge = ActionItemBadge.objects.get(
            rule_key=PROSPECT_OFFER_RULE_KEY,
            object_id=meeting.pk,
            resolved_at__isnull=True,
        )
        self.assertIn("prospect_opportunity_offer", offer_badge.resolution_data)

    def test_enrich_idempotent(self):
        meeting = self._meeting()
        ct = ContentType.objects.get_for_model(meeting)
        badge = ActionItemBadge.objects.create(
            badge_type="warning",
            description="Intake pending",
            rule_key="fireflies_intake",
            content_type=ct,
            object_id=meeting.pk,
            owner=self.staff,
            source="fireflies",
            source_meeting=meeting,
            title="Intake",
            action_status="pending",
        )
        enrich_intake_badge_for_prospect(meeting, badge)
        desc = badge.description
        offer_count = ActionItemBadge.objects.filter(
            rule_key=PROSPECT_OFFER_RULE_KEY, object_id=meeting.pk
        ).count()
        enrich_intake_badge_for_prospect(meeting, badge)
        badge.refresh_from_db()
        self.assertEqual(badge.description.count(PROSPECT_NOTE), 1)
        self.assertEqual(len(badge.description), len(desc))
        self.assertEqual(
            ActionItemBadge.objects.filter(
                rule_key=PROSPECT_OFFER_RULE_KEY, object_id=meeting.pk
            ).count(),
            offer_count,
        )
