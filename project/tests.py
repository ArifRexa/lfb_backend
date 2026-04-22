"""
Tests for proposal services: pricing, state machine, and proposal→project handoff.

Run:
    uv run python manage.py test project
"""

from decimal import Decimal

from django.test import TestCase

from project.constants import (
    OpportunityTypeChoices,
    ProjectProposalStatusChoices as S,
    ProposalVersionStatusChoices,
)
from project.models.project import Project, ProjectProposal
from project.models.proposal_version import ProposalVersion
from project.services.proposal_pricing import price_design_dev, price_merchandise
from project.services.proposal_state_machine import (
    IllegalTransitionError,
    advance,
    allowed_next,
    can_transition,
)
from project.services.proposal_to_project import handoff_proposal_to_project
from quoting.models import PricingRule, MarginTypeChoices
from user.constants import UserRoleChoices
from user.models import User


def _make_client(**overrides):
    defaults = {
        "email": "test-proposal-client@example.com",
        "username": "test-proposal-client",
        "name": "Test Client",
        "role": UserRoleChoices.CLIENT,
    }
    defaults.update(overrides)
    user = User(**defaults)
    user.set_unusable_password()
    user.save()
    return user


class DesignDevPricingTests(TestCase):
    def test_mshb_total_and_fee_schedule(self):
        """MSHB PDF example: $25k + $35k + $20k + $30k = $110k, 40/30/30."""
        result = price_design_dev(
            phases=[
                {"name": "Naming & Brand Positioning Sprint", "fee": 25000},
                {"name": "Brand Identity System", "fee": 35000},
                {"name": "Core Brand Assets", "fee": 20000},
                {"name": "Website Design & Development", "fee": 30000},
            ],
            fee_schedule_percents=[
                {"milestone": "Kickoff", "percent": 40},
                {"milestone": "Name approval", "percent": 30},
                {"milestone": "Final delivery", "percent": 30},
            ],
            hourly_rate=200,
        )
        self.assertEqual(result["total"], "110000.00")
        self.assertEqual(len(result["phases"]), 4)
        self.assertEqual(len(result["fee_schedule"]), 3)
        self.assertEqual(result["fee_schedule"][0]["amount"], "44000.00")
        self.assertEqual(result["fee_schedule"][1]["amount"], "33000.00")
        self.assertEqual(result["fee_schedule"][2]["amount"], "33000.00")
        self.assertEqual(result["hourly_rate"], "200")

    def test_empty_phases_raises(self):
        with self.assertRaises(ValueError):
            price_design_dev(phases=[])

    def test_bad_percent_sum_raises(self):
        with self.assertRaises(ValueError):
            price_design_dev(
                phases=[{"name": "P1", "fee": 1000}],
                fee_schedule_percents=[
                    {"milestone": "a", "percent": 50},
                    {"milestone": "b", "percent": 40},  # 90 != 100
                ],
            )


class MerchandisePricingTests(TestCase):
    def setUp(self):
        # Create minimal PricingRule rows so the service has something to resolve.
        PricingRule.objects.update_or_create(
            category="shirts",
            defaults=dict(
                name="Shirts",
                margin_type=MarginTypeChoices.FIXED_MARGIN,
                margin_value=Decimal("4.00"),
                cost_components=["blank_cost", "print_cost", "tagging_cost"],
                formula_display="blank + print + tag + $4",
                is_active=True,
            ),
        )
        PricingRule.objects.update_or_create(
            category="hoodies",
            defaults=dict(
                name="Hoodies",
                margin_type=MarginTypeChoices.PERCENT_MARGIN,
                margin_value=Decimal("0.40"),
                cost_components=["blank_cost", "print_cost", "tagging_cost"],
                formula_display="(blank + print + tag) × 1.40",
                is_active=True,
            ),
        )

    def test_fixed_margin_tee_math(self):
        """4.18 + 3.25 + 1.00 + 4.00 = 12.43/unit × 200 = $2,486."""
        result = price_merchandise(
            lines=[
                {
                    "category": "shirts",
                    "product": "Gildan 5000 T-shirt",
                    "source": "Blankstyle",
                    "quantity": 200,
                    "components": {
                        "blank_cost": 4.18,
                        "print_cost": 3.25,
                        "tagging_cost": 1.00,
                    },
                }
            ]
        )
        self.assertEqual(len(result["line_items"]), 1)
        self.assertEqual(result["line_items"][0]["unit_price"], "12.43")
        self.assertEqual(result["line_items"][0]["line_total"], "2486.00")
        self.assertEqual(result["subtotal"], "2486.00")
        self.assertEqual(result["total"], "2486.00")

    def test_percent_margin_hoodie_math(self):
        """(14.72 + 5.00 + 1.00) × 1.40 = 29.008 → $29.01/unit × 100 = $2,901."""
        result = price_merchandise(
            lines=[
                {
                    "category": "hoodies",
                    "product": "SF76R hoodie",
                    "quantity": 100,
                    "components": {
                        "blank_cost": 14.72,
                        "print_cost": 5.00,
                        "tagging_cost": 1.00,
                    },
                }
            ]
        )
        self.assertEqual(result["line_items"][0]["unit_price"], "29.01")
        self.assertEqual(result["line_items"][0]["line_total"], "2901.00")

    def test_labor_added_to_total(self):
        result = price_merchandise(
            lines=[
                {
                    "category": "shirts",
                    "quantity": 100,
                    "components": {"blank_cost": 4, "print_cost": 3, "tagging_cost": 1},
                }
            ],
            labor_hours=2,
            labor_rate=200,
        )
        # 100 × (4+3+1+4) = 1200; labor 2×200 = 400; total 1600
        self.assertEqual(result["subtotal"], "1200.00")
        self.assertEqual(result["labor"], "400.00")
        self.assertEqual(result["total"], "1600.00")

    def test_unknown_category_raises(self):
        with self.assertRaises(ValueError):
            price_merchandise(lines=[{"category": "quasars", "quantity": 1}])


class StateMachineTests(TestCase):
    def setUp(self):
        self.client_user = _make_client()
        self.proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Smoke test proposal",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )

    def test_illegal_transition_raises(self):
        with self.assertRaises(IllegalTransitionError):
            advance(self.proposal, S.WON)

    def test_allowed_next_lists(self):
        self.assertIn(S.READY, allowed_next(S.DRAFT))
        self.assertIn(S.SENT, allowed_next(S.READY))
        self.assertNotIn(S.WON, allowed_next(S.DRAFT))

    def test_legal_path_draft_ready_sent_won(self):
        advance(self.proposal, S.READY)
        self.assertEqual(self.proposal.status, S.READY)
        self.assertIsNotNone(self.proposal.ready_at)

        advance(self.proposal, S.SENT)
        self.assertEqual(self.proposal.status, S.SENT)
        self.assertIsNotNone(self.proposal.sent_at)

        advance(self.proposal, S.WON)
        self.assertEqual(self.proposal.status, S.WON)
        self.assertIsNotNone(self.proposal.won_at)

    def test_revision_cycle(self):
        advance(self.proposal, S.READY)
        advance(self.proposal, S.SENT)
        advance(self.proposal, S.REVISION_REQUESTED)
        advance(self.proposal, S.REVISED)
        advance(self.proposal, S.RE_SENT)
        self.assertEqual(self.proposal.status, S.RE_SENT)

    def test_can_transition_helper(self):
        self.assertTrue(can_transition(S.DRAFT, S.READY))
        self.assertFalse(can_transition(S.DRAFT, S.WON))
        self.assertTrue(can_transition(S.SENT, S.REVISION_REQUESTED))


class HandoffTests(TestCase):
    def setUp(self):
        self.client_user = _make_client()

    def _build_design_version(self, proposal):
        priced = price_design_dev(
            phases=[
                {"name": "Naming", "description": "Strategy", "fee": 25000},
                {"name": "Identity", "description": "Visual", "fee": 35000},
                {"name": "Assets", "description": "Launch", "fee": 20000},
            ],
            fee_schedule_percents=[
                {"milestone": "Kickoff", "percent": 40},
                {"milestone": "Midpoint", "percent": 30},
                {"milestone": "Delivery", "percent": 30},
            ],
            hourly_rate=200,
        )
        return ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            proposal_title=proposal.title,
            phases=priced["phases"],
            fee_schedule=priced["fee_schedule"],
            est_price=priced["total"],
            hourly_rate=priced["hourly_rate"],
            timeline_weeks=4,
            status=ProposalVersionStatusChoices.DRAFT,
        )

    def test_design_dev_handoff_creates_project_with_phase_tasks(self):
        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Design Dev Handoff",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )
        self._build_design_version(proposal)

        advance(proposal, S.READY)
        advance(proposal, S.SENT)
        advance(proposal, S.WON)

        proposal.refresh_from_db()
        self.assertIsNotNone(proposal.project_id)
        project = proposal.project
        self.assertEqual(project.client_id, self.client_user.id)
        self.assertEqual(project.name, "Design Dev Handoff")
        self.assertEqual(project.tasks.count(), 3)
        names = set(project.tasks.values_list("name", flat=True))
        self.assertEqual(names, {"Naming", "Identity", "Assets"})

    def test_merchandise_handoff_creates_tasks_per_line_item(self):
        PricingRule.objects.update_or_create(
            category="shirts",
            defaults=dict(
                name="Shirts",
                margin_type=MarginTypeChoices.FIXED_MARGIN,
                margin_value=Decimal("4.00"),
                cost_components=["blank_cost", "print_cost", "tagging_cost"],
                is_active=True,
            ),
        )
        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="SeoulSpice Q3",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.DRAFT,
        )
        priced = price_merchandise(
            lines=[
                {
                    "category": "shirts",
                    "product": "Crew Tee",
                    "quantity": 200,
                    "components": {"blank_cost": 4.18, "print_cost": 3.25, "tagging_cost": 1},
                }
            ]
        )
        ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            line_items=priced,
            est_price=priced["total"],
            status=ProposalVersionStatusChoices.DRAFT,
        )

        advance(proposal, S.READY)
        advance(proposal, S.SENT)
        advance(proposal, S.WON)

        proposal.refresh_from_db()
        self.assertIsNotNone(proposal.project_id)
        self.assertEqual(proposal.project.tasks.count(), 1)
        task = proposal.project.tasks.first()
        self.assertIn("Crew Tee", task.name)
        self.assertIn("200", task.name)

    def test_handoff_is_idempotent(self):
        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Idempotent",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )
        self._build_design_version(proposal)
        advance(proposal, S.READY)
        advance(proposal, S.SENT)
        advance(proposal, S.WON)

        proposal.refresh_from_db()
        project_id = proposal.project_id
        self.assertIsNotNone(project_id)

        # Second call should not create a new project.
        proposal2 = handoff_proposal_to_project(proposal)
        self.assertEqual(proposal2.pk, project_id)
        self.assertEqual(Project.objects.filter(client=self.client_user).count(), 1)

    def test_handoff_without_client_raises(self):
        proposal = ProjectProposal.objects.create(
            title="Orphan",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )
        self._build_design_version(proposal)
        advance(proposal, S.READY)
        advance(proposal, S.SENT)
        with self.assertRaises(ValueError):
            advance(proposal, S.WON)


class ProposalToolsTests(TestCase):
    """Coverage for the E1 closeout tools: readiness, list, details, markdown."""

    def setUp(self):
        self.client_user = _make_client(
            email="tools-test@example.com", username="tools-test"
        )
        PricingRule.objects.update_or_create(
            category="shirts",
            defaults=dict(
                name="Shirts",
                margin_type=MarginTypeChoices.FIXED_MARGIN,
                margin_value=Decimal("4.00"),
                cost_components=["blank_cost", "print_cost", "tagging_cost"],
                is_active=True,
            ),
        )

    def _design_proposal_with_v1(self):
        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Design Tools Test",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
            est_delivery_date="2026-07-01",
        )
        priced = price_design_dev(
            phases=[{"name": "P1", "fee": 5000}, {"name": "P2", "fee": 7000}],
            fee_schedule_percents=[{"milestone": "Kickoff", "percent": 100}],
            hourly_rate=200,
        )
        ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            proposal_title=proposal.title,
            intro_letter="Hi there,",
            phases=priced["phases"],
            fee_schedule=priced["fee_schedule"],
            est_price=priced["total"],
            hourly_rate=priced["hourly_rate"],
            timeline_weeks=4,
        )
        return proposal

    def test_readiness_ready_for_standalone_design(self):
        from ai_agents.tools.proposal_tools import CheckProposalReadinessTool

        proposal = self._design_proposal_with_v1()
        result = CheckProposalReadinessTool()._run(proposal_id=proposal.pk)
        self.assertEqual(result["readiness"], "ready", result)
        self.assertTrue(result["checks"]["has_phases"])
        self.assertTrue(result["checks"]["has_fee_schedule"])
        self.assertTrue(result["checks"]["has_proposal_type"])

    def test_readiness_incomplete_for_empty_proposal(self):
        from ai_agents.tools.proposal_tools import CheckProposalReadinessTool

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )
        result = CheckProposalReadinessTool()._run(proposal_id=proposal.pk)
        self.assertEqual(result["readiness"], "incomplete")
        self.assertFalse(result["checks"]["has_title"])
        self.assertFalse(result["checks"]["has_version_history"])

    def test_list_proposals_filters_and_returns(self):
        from ai_agents.tools.proposal_tools import ListProposalsTool

        self._design_proposal_with_v1()
        # Another one, different status, different type
        merch = ProjectProposal.objects.create(
            client=self.client_user,
            title="Merch one",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.READY,
        )
        ProposalVersion.objects.create(
            proposal=merch,
            version_number=1,
            line_items={"line_items": [{"product": "Tee", "quantity": 100}]},
            est_price="1000.00",
        )

        tool = ListProposalsTool()
        all_props = tool._run(limit=10)
        self.assertGreaterEqual(all_props["count"], 2)

        merch_only = tool._run(proposal_type="merchandise", limit=10)
        self.assertTrue(all(p["proposal_type"] == "merchandise" for p in merch_only["proposals"]))

        draft_only = tool._run(status=["draft"], limit=10)
        self.assertTrue(all(p["status"] == "draft" for p in draft_only["proposals"]))

    def test_details_surfaces_qwilr_and_timestamps(self):
        from ai_agents.tools.proposal_tools import GetProposalDetailsTool

        proposal = self._design_proposal_with_v1()
        proposal.qwilr_page_id = "pg_123"
        proposal.qwilr_published_url = "https://lfb.qwilr.com/p/example"
        proposal.qwilr_version = 2
        proposal.save()

        result = GetProposalDetailsTool()._run(
            proposal_identifier=str(proposal.pk), include_versions=False
        )
        self.assertEqual(result["qwilr_page_id"], "pg_123")
        self.assertEqual(result["qwilr_published_url"], "https://lfb.qwilr.com/p/example")
        self.assertEqual(result["qwilr_version"], 2)
        self.assertEqual(result["proposal_type"], "design")
        self.assertIn("timestamps", result)
        # draft_at is set on create via the model (from state machine default).
        # Not every proposal gets draft_at populated (depends on the flow), so just
        # confirm the key is present.
        self.assertIn("draft_at", result["timestamps"])

    def test_document_content_design_dev_markdown(self):
        from ai_agents.tools.proposal_tools import GetProposalDocumentContentTool

        proposal = self._design_proposal_with_v1()
        result = GetProposalDocumentContentTool()._run(proposal_id=proposal.pk)
        md = result["markdown"]
        self.assertIn("Design Tools Test", md)
        self.assertIn("Phase 1: P1", md)
        self.assertIn("$5,000", md)
        self.assertIn("Total Investment:", md)
        self.assertIn("$12,000", md)

    def test_document_content_merchandise_table(self):
        from ai_agents.tools.proposal_tools import GetProposalDocumentContentTool

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="SeoulSpice Q3",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.DRAFT,
        )
        priced = price_merchandise(
            lines=[
                {
                    "category": "shirts",
                    "product": "Crew Tee",
                    "quantity": 200,
                    "components": {
                        "blank_cost": 4.18,
                        "print_cost": 3.25,
                        "tagging_cost": 1,
                    },
                }
            ]
        )
        ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            line_items=priced,
            est_price=priced["total"],
        )
        result = GetProposalDocumentContentTool()._run(proposal_id=proposal.pk)
        md = result["markdown"]
        self.assertIn("# SeoulSpice Q3", md)
        self.assertIn("| Product | Quantity |", md)
        self.assertIn("Crew Tee", md)
        self.assertIn("$12.43", md)
        self.assertIn("$2,486", md)


class ProposalAgingTests(TestCase):
    """Phase E7 — aging badge rules + follow-up tools."""

    def setUp(self):
        self.client_user = _make_client(
            email="aging-client@example.com", username="aging-client"
        )
        # Ensure an OWNER user exists for badge owner resolution.
        if not User.objects.filter(role=UserRoleChoices.OWNER).exists():
            owner = User(
                email="owner@example.com",
                username="owner-aging",
                name="Test Owner",
                role=UserRoleChoices.OWNER,
            )
            owner.set_unusable_password()
            owner.save()

    def _sent_proposal(self, days_ago: int):
        from datetime import timedelta
        from django.utils import timezone

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Aging Test Proposal",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.SENT,
        )
        # Backdate sent_at to simulate age
        proposal.sent_at = timezone.now() - timedelta(days=days_ago)
        proposal.save(update_fields=["sent_at"])
        return proposal

    def test_proposal_age_days_short_circuits_for_non_open_statuses(self):
        from ai_agents.services.badge_rules import _proposal_age_days

        proposal = self._sent_proposal(days_ago=30)
        # Move to Won — aging clock should stop.
        proposal.status = S.WON
        proposal.save(update_fields=["status"])
        self.assertEqual(_proposal_age_days(proposal), 0)

    def test_aging_rules_fire_at_7_14_21_days(self):
        from ai_agents.services.badge_rules import BadgeRulesEngine
        from ai_agents.models import Badge

        # 7-day old: info only
        p7 = self._sent_proposal(days_ago=8)
        BadgeRulesEngine().evaluate_object(p7)
        rule_keys_7 = set(
            Badge.objects.filter(object_id=p7.pk, resolved_at__isnull=True)
            .values_list("rule_key", flat=True)
        )
        self.assertIn("proposal_aging_7d", rule_keys_7)
        self.assertNotIn("proposal_aging_14d", rule_keys_7)

        # 14-day old: info + warning
        p14 = self._sent_proposal(days_ago=15)
        BadgeRulesEngine().evaluate_object(p14)
        rule_keys_14 = set(
            Badge.objects.filter(object_id=p14.pk, resolved_at__isnull=True)
            .values_list("rule_key", flat=True)
        )
        self.assertIn("proposal_aging_7d", rule_keys_14)
        self.assertIn("proposal_aging_14d", rule_keys_14)
        self.assertNotIn("proposal_aging_21d", rule_keys_14)

        # 21-day old: all three
        p21 = self._sent_proposal(days_ago=22)
        BadgeRulesEngine().evaluate_object(p21)
        rule_keys_21 = set(
            Badge.objects.filter(object_id=p21.pk, resolved_at__isnull=True)
            .values_list("rule_key", flat=True)
        )
        self.assertEqual(
            rule_keys_21,
            {"proposal_aging_7d", "proposal_aging_14d", "proposal_aging_21d"},
        )

    def test_follow_up_resets_clock_and_auto_resolves_badges(self):
        from ai_agents.models import Badge
        from ai_agents.services.badge_rules import BadgeRulesEngine
        from ai_agents.tools.proposal_followup_tools import (
            MarkProposalFollowedUpTool,
        )

        proposal = self._sent_proposal(days_ago=16)
        BadgeRulesEngine().evaluate_object(proposal)
        initially_open = Badge.objects.filter(
            object_id=proposal.pk, resolved_at__isnull=True
        ).count()
        self.assertGreaterEqual(initially_open, 2)

        result = MarkProposalFollowedUpTool()._run(
            proposal_id=proposal.pk, note="Emailed David"
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["follow_up_count"], 1)

        proposal.refresh_from_db()
        self.assertIsNotNone(proposal.last_followup_at)

        open_now = Badge.objects.filter(
            object_id=proposal.pk, resolved_at__isnull=True
        ).count()
        self.assertEqual(open_now, 0, "All aging badges should auto-resolve after follow-up")

    def test_draft_proposal_followup_returns_subject_and_body(self):
        from ai_agents.tools.proposal_followup_tools import (
            DraftProposalFollowupTool,
        )

        proposal = self._sent_proposal(days_ago=10)
        result = DraftProposalFollowupTool()._run(proposal_id=proposal.pk, tone="casual")
        self.assertIn("Aging Test Proposal", result["subject"])
        self.assertIn("bumping", result["body"].lower())
        self.assertEqual(result["to"], "aging-client@example.com")
        self.assertIsNone(result["note"])

    def test_draft_followup_suggests_archive_after_3(self):
        from ai_agents.tools.proposal_followup_tools import (
            DraftProposalFollowupTool,
        )

        proposal = self._sent_proposal(days_ago=20)
        proposal.follow_up_count = 3
        proposal.save(update_fields=["follow_up_count"])
        result = DraftProposalFollowupTool()._run(proposal_id=proposal.pk)
        self.assertIsNotNone(result["note"])
        self.assertIn("archiving", result["note"].lower())


class ProposalSkillsTests(TestCase):
    """Phase E5 — runtime-only skills loaded from the Obsidian vault."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Ensure the singleton is reset so it re-scans with the current VAULT_PATH.
        from ai_agents.vault.loader import VaultLoader
        VaultLoader.reset()

    def test_list_skills_returns_at_least_the_seeded_four(self):
        from ai_agents.services.proposal_skills import list_skills

        skills = list_skills()
        names = {s.name for s in skills}
        seeded = {
            "domain_merchandise",
            "domain_designer",
            "length_brevity",
            "length_long_form",
        }
        # All four seeded skills should be present. If the vault is missing
        # any, the user needs to pull the latest.
        self.assertTrue(seeded.issubset(names), f"Missing seeded skills: {seeded - names}")

    def test_list_skills_filters_by_proposal_type(self):
        from ai_agents.services.proposal_skills import list_skills

        merch_skills = [s.name for s in list_skills(proposal_type="merchandise")]
        self.assertIn("domain_merchandise", merch_skills)
        # Designer skill does NOT apply to merchandise.
        self.assertNotIn("domain_designer", merch_skills)

    def test_list_skills_filters_by_category(self):
        from ai_agents.services.proposal_skills import list_skills

        domain = {s.name for s in list_skills(category="domain")}
        length = {s.name for s in list_skills(category="length")}
        self.assertEqual(domain & length, set())
        self.assertIn("domain_merchandise", domain)
        self.assertIn("length_brevity", length)

    def test_get_skill_returns_body(self):
        from ai_agents.services.proposal_skills import get_skill

        skill = get_skill("length_brevity")
        self.assertIsNotNone(skill)
        self.assertEqual(skill.category, "length")
        self.assertGreater(len(skill.body), 100)

    def test_get_skill_unknown_returns_none(self):
        from ai_agents.services.proposal_skills import get_skill

        self.assertIsNone(get_skill("not_a_real_skill"))

    def test_list_skills_tool_output_shape(self):
        from ai_agents.tools.proposal_skill_tools import ListAvailableSkillsTool

        result = ListAvailableSkillsTool()._run(proposal_type="design")
        self.assertGreaterEqual(result["count"], 2)
        for item in result["skills"]:
            self.assertIn("skill_name", item)
            self.assertIn("category", item)
            self.assertIn("body_preview", item)

    def test_get_skill_content_tool(self):
        from ai_agents.tools.proposal_skill_tools import GetSkillContentTool

        result = GetSkillContentTool()._run(skill_name="domain_merchandise")
        self.assertEqual(result["skill_name"], "domain_merchandise")
        self.assertIn("body", result)
        self.assertIn("Merchandise", result["title"])


class RevisionDetectTests(TestCase):
    """Phase E4 — find_recent_transcripts_for_proposal flow."""

    def setUp(self):
        self.client_user = _make_client(
            email="david@seoulspice.com",
            username="david-rev",
            name="David Chen",
        )

    def _make_meeting(self, **overrides):
        from django.utils import timezone
        from integration.models.fireflies import FirefliesMeeting

        defaults = dict(
            fireflies_id=f"FFR{FirefliesMeeting.objects.count()+1:03d}",
            event_type="transcription_completed",
            title="SeoulSpice call",
            meeting_date=timezone.now(),
            duration_minutes=25,
            transcript_text="David wants 150 tees instead of 200.",
            summary="Scope revision.",
            participants=[{"name": "David Chen", "email": "david@seoulspice.com"}],
            organizer_email="michael@wearelfb.com",
        )
        defaults.update(overrides)
        return FirefliesMeeting.objects.create(**defaults)

    def test_surfaces_transcripts_after_sent_at(self):
        from datetime import timedelta
        from django.utils import timezone

        from ai_agents.tools.fireflies_revision_tools import (
            FindRecentTranscriptsForProposalTool,
        )

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="P-042",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.SENT,
        )
        proposal.sent_at = timezone.now() - timedelta(days=4)
        proposal.save(update_fields=["sent_at"])

        # One before the send — should NOT surface
        m_old = self._make_meeting(title="Old call", meeting_date=timezone.now() - timedelta(days=10))
        # One after — should surface
        m_new = self._make_meeting(title="New feedback call", meeting_date=timezone.now() - timedelta(hours=2))

        result = FindRecentTranscriptsForProposalTool()._run(proposal_id=proposal.pk)
        new_ids = {m["meeting_db_id"] for m in result["high_confidence"]}
        self.assertIn(m_new.pk, new_ids)
        self.assertNotIn(m_old.pk, new_ids)

    def test_already_linked_flag(self):
        from django.utils import timezone
        from datetime import timedelta
        from ai_agents.tools.fireflies_revision_tools import (
            FindRecentTranscriptsForProposalTool,
        )

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="P-042",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.SENT,
        )
        proposal.sent_at = timezone.now() - timedelta(days=4)
        proposal.save(update_fields=["sent_at"])

        m = self._make_meeting(title="Linked call", meeting_date=timezone.now() - timedelta(hours=1))
        proposal.fireflies_meetings.add(m)

        result = FindRecentTranscriptsForProposalTool()._run(proposal_id=proposal.pk)
        linked = [x for x in result["high_confidence"] if x["meeting_db_id"] == m.pk]
        self.assertEqual(len(linked), 1)
        self.assertTrue(linked[0]["already_linked"])


class FirefliesMatchingTests(TestCase):
    """Tier classification of Fireflies meetings against a client."""

    def setUp(self):
        self.client_user = _make_client(
            email="david@seoulspice.com",
            username="david-ss",
            name="David Chen",
        )

    def _make_meeting(self, **overrides):
        from django.utils import timezone
        from integration.models.fireflies import FirefliesMeeting

        defaults = dict(
            fireflies_id=f"FF{FirefliesMeeting.objects.count()+1:03d}",
            event_type="transcription_completed",
            title="Meeting",
            meeting_date=timezone.now(),
            duration_minutes=30,
            transcript_text="",
            summary="",
            participants=[],
            organizer_email="michael@wearelfb.com",
        )
        defaults.update(overrides)
        return FirefliesMeeting.objects.create(**defaults)

    def test_participant_email_match_is_high_tier(self):
        from integration.services.fireflies_matching import (
            classify_meeting,
            MatchTier,
        )

        meeting = self._make_meeting(
            title="SeoulSpice Q3 Merch — Initial Scope",
            participants=[
                {"name": "Michael Williams", "email": "michael@wearelfb.com"},
                {"name": "David Chen", "email": "david@seoulspice.com"},
            ],
        )
        match = classify_meeting(meeting, self.client_user)
        self.assertEqual(match.tier, MatchTier.HIGH)
        self.assertTrue(
            any("david@seoulspice.com" in r.lower() for r in match.reasons),
            match.reasons,
        )

    def test_body_mention_is_possible_tier(self):
        from integration.services.fireflies_matching import (
            classify_meeting,
            MatchTier,
        )

        meeting = self._make_meeting(
            title="Tuesday Afternoon Call",
            participants=[
                {"name": "Michael Williams", "email": "michael@wearelfb.com"},
                {"name": "Unknown Caller", "email": ""},
            ],
            transcript_text="Talked about David Chen's new store opening soon.",
        )
        match = classify_meeting(meeting, self.client_user)
        self.assertEqual(match.tier, MatchTier.POSSIBLE)

    def test_no_match_is_filtered_by_default(self):
        from integration.services.fireflies_matching import (
            match_recent_meetings_for_client,
            MatchTier,
        )

        # Meeting with no participant overlap and no body mention.
        self._make_meeting(
            title="Dovetail signage review",
            participants=[{"name": "Jana", "email": "jana@wearelfb.com"}],
            transcript_text="Talked about Dovetail signage only.",
        )
        # Sanity — HIGH match present too.
        self._make_meeting(
            title="SeoulSpice Q3",
            participants=[{"email": "david@seoulspice.com", "name": "David Chen"}],
        )

        matches = match_recent_meetings_for_client(self.client_user)
        tiers = {m.tier for m in matches}
        self.assertIn(MatchTier.HIGH, tiers)
        self.assertNotIn(MatchTier.NO_MATCH, tiers)

        matches_all = match_recent_meetings_for_client(
            self.client_user, include_no_match=True
        )
        tiers_all = {m.tier for m in matches_all}
        self.assertIn(MatchTier.NO_MATCH, tiers_all)


class FirefliesProposalToolsTests(TestCase):
    def setUp(self):
        self.client_user = _make_client(
            email="david@seoulspice.com",
            username="david-tools",
            name="David Chen",
        )

    def _make_meeting(self, **overrides):
        from django.utils import timezone
        from integration.models.fireflies import FirefliesMeeting

        defaults = dict(
            fireflies_id=f"FF{FirefliesMeeting.objects.count()+1:03d}",
            event_type="transcription_completed",
            title="Meeting",
            meeting_date=timezone.now(),
            duration_minutes=30,
            transcript_text="Hello world transcript.",
            summary="Summary.",
            participants=[{"email": "david@seoulspice.com", "name": "David Chen"}],
            organizer_email="michael@wearelfb.com",
        )
        defaults.update(overrides)
        return FirefliesMeeting.objects.create(**defaults)

    def test_list_for_client_groups_by_tier(self):
        from ai_agents.tools.fireflies_proposal_tools import (
            ListFirefliesTranscriptsForClientTool,
        )

        high = self._make_meeting(title="SeoulSpice Q3 Merch")
        possible = self._make_meeting(
            title="Follow-up call",
            participants=[{"name": "Michael", "email": "michael@wearelfb.com"}],
            transcript_text="We discussed David Chen and SeoulSpice again.",
        )
        result = ListFirefliesTranscriptsForClientTool()._run(
            client_id=self.client_user.id
        )
        self.assertGreaterEqual(len(result["high_confidence"]), 1)
        self.assertGreaterEqual(len(result["possible"]), 1)
        self.assertIn("match_tier", result["high_confidence"][0])

    def test_get_transcript_text_returns_body(self):
        from ai_agents.tools.fireflies_proposal_tools import (
            GetFirefliesTranscriptTextTool,
        )

        m = self._make_meeting(transcript_text="Lorem ipsum transcript body.")
        result = GetFirefliesTranscriptTextTool()._run(meeting_db_id=m.pk)
        self.assertEqual(result["transcript_text"], "Lorem ipsum transcript body.")
        self.assertFalse(result["transcript_truncated"])

    def test_get_transcript_text_truncates(self):
        from ai_agents.tools.fireflies_proposal_tools import (
            GetFirefliesTranscriptTextTool,
        )

        m = self._make_meeting(transcript_text="X" * 100_000)
        result = GetFirefliesTranscriptTextTool()._run(
            meeting_db_id=m.pk, max_chars=5000
        )
        self.assertTrue(result["transcript_truncated"])
        self.assertEqual(len(result["transcript_text"]), 5000)

    def test_link_transcript_to_proposal(self):
        from ai_agents.tools.fireflies_proposal_tools import (
            LinkFirefliesTranscriptToProposalTool,
        )

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="SeoulSpice Q3 Merch Program",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.DRAFT,
        )
        m1 = self._make_meeting(title="Call 1")
        m2 = self._make_meeting(title="Call 2")
        result = LinkFirefliesTranscriptToProposalTool()._run(
            proposal_id=proposal.pk, meeting_db_ids=[m1.pk, m2.pk]
        )
        self.assertTrue(result["success"])
        self.assertEqual(result["total_linked_now"], 2)
        self.assertEqual(proposal.fireflies_meetings.count(), 2)


class QwilrMapperTests(TestCase):
    """Pure-function tests for the ProposalVersion → Qwilr substitutions mapper.
    No HTTP. Verifies every value is a string (per Qwilr's tokens-are-strings rule)."""

    def setUp(self):
        self.client_user = _make_client(email="qwilr-map@example.com", username="qwilr-map")

    def test_design_dev_mapping_all_strings(self):
        from integration.services.qwilr_mappers import proposal_version_to_substitutions

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="MSHB - New Brand Development",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
            est_delivery_date="2026-06-15",
        )
        priced = price_design_dev(
            phases=[
                {"name": "Naming", "description": "Strategy", "includes": ["Review"], "deliverable": "Name", "fee": 25000},
                {"name": "Identity", "description": "Visual", "fee": 35000},
            ],
            fee_schedule_percents=[
                {"milestone": "Kickoff", "percent": 50},
                {"milestone": "Delivery", "percent": 50},
            ],
            hourly_rate=200,
        )
        version = ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            proposal_title=proposal.title,
            intro_letter="Hello team,",
            opportunity_summary="Expansion into new markets.",
            approach="Lexus to MSHB's Toyota.",
            objectives=["Distinct brand", "Elevated identity"],
            phases=priced["phases"],
            fee_schedule=priced["fee_schedule"],
            est_price=priced["total"],
            hourly_rate=priced["hourly_rate"],
            timeline_weeks=4,
        )

        subs = proposal_version_to_substitutions(version, proposal)

        # Simple fields
        self.assertEqual(subs["title"], "MSHB - New Brand Development")
        self.assertEqual(subs["client_name"], self.client_user.name)
        self.assertEqual(subs["client_email"], self.client_user.email)
        self.assertEqual(subs["intro_letter"], "Hello team,")
        self.assertEqual(subs["total"], "$60,000")
        self.assertEqual(subs["hourly_rate"], "$200")
        self.assertIn("2026", subs["est_delivery_date"])

        # Repeating tokens
        self.assertEqual(len(subs["phases"]), 2)
        phase = subs["phases"][0]
        for key in ("name", "description", "includes_text", "deliverable", "fee"):
            self.assertIn(key, phase)
            self.assertIsInstance(phase[key], str)
        self.assertEqual(phase["fee"], "$25,000")
        self.assertIn("Review", phase["includes_text"])

        self.assertEqual(len(subs["fee_schedule"]), 2)
        milestone = subs["fee_schedule"][0]
        self.assertEqual(milestone["milestone"], "Kickoff")
        self.assertEqual(milestone["percent"], "50%")
        self.assertEqual(milestone["amount"], "$30,000")

        self.assertEqual(len(subs["objectives"]), 2)
        self.assertEqual(subs["objectives"][0]["text"], "Distinct brand")

    def test_merchandise_mapping_dict_payload(self):
        from integration.services.qwilr_mappers import proposal_version_to_substitutions

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="SeoulSpice Q3",
            proposal_type=OpportunityTypeChoices.MERCHANDISE,
            status=S.DRAFT,
        )
        merchandise_payload = {
            "line_items": [
                {
                    "category": "shirts",
                    "product": "Crew Tee",
                    "source": "Blankstyle",
                    "quantity": 200,
                    "unit_price": "12.43",
                    "line_total": "2486.00",
                    "formula_display": "blank + print + tag + $4",
                }
            ],
            "subtotal": "2486.00",
            "shipping": "358.50",
            "one_time_fees_total": "50.00",
            "labor": "400.00",
            "total": "3294.50",
        }
        version = ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            line_items=merchandise_payload,
            est_price=merchandise_payload["total"],
        )

        subs = proposal_version_to_substitutions(version, proposal)
        self.assertEqual(subs["total"], "$3,294.50")
        self.assertEqual(subs["subtotal"], "$2,486.00")
        self.assertEqual(subs["shipping"], "$358.50")
        self.assertEqual(len(subs["line_items"]), 1)
        line = subs["line_items"][0]
        self.assertEqual(line["product"], "Crew Tee")
        self.assertEqual(line["quantity"], "200")
        self.assertEqual(line["unit_price"], "$12.43")
        self.assertEqual(line["line_total"], "$2,486.00")
        self.assertEqual(line["source"], "Blankstyle")

    def test_every_value_is_string_or_list_of_string_dicts(self):
        """Qwilr only supports string tokens; verify no leaks."""
        from integration.services.qwilr_mappers import proposal_version_to_substitutions

        proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Schema check",
            proposal_type=OpportunityTypeChoices.DESIGN,
            status=S.DRAFT,
        )
        ProposalVersion.objects.create(
            proposal=proposal,
            version_number=1,
            phases=[{"name": "P1", "fee": 1000}],
            fee_schedule=[{"milestone": "M1", "percent": 100, "amount": 1000}],
            objectives=["One"],
            est_price="1000.00",
            hourly_rate="200",
            timeline_weeks=2,
        )

        subs = proposal_version_to_substitutions(proposal.latest_version, proposal)
        for key, value in subs.items():
            if isinstance(value, list):
                for item in value:
                    self.assertIsInstance(item, dict, f"{key} contains a non-dict repeating item")
                    for inner_key, inner_value in item.items():
                        self.assertIsInstance(
                            inner_value, str,
                            f"subs[{key!r}][…][{inner_key!r}] is {type(inner_value).__name__}, not str",
                        )
            else:
                self.assertIsInstance(
                    value, str,
                    f"subs[{key!r}] is {type(value).__name__}, not str (Qwilr tokens are strings)",
                )
