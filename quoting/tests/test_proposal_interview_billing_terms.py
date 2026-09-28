"""Tests for billing-model-aware proposal terms (#1430)."""

from __future__ import annotations

import os
from decimal import Decimal

os.environ.setdefault("MEILI_MASTER_KEY", "test-master-key-for-tests")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key-for-tests")

from django.test import SimpleTestCase

from quoting.services.billing_terms import build_terms_body
from quoting.services.proposal_interview import _merge_sections_with_answers


class BuildTermsBodyTests(SimpleTestCase):
    def test_project_includes_milestone_and_standard_clauses(self):
        body = build_terms_body(
            "project",
            client_name="Acme Co",
            quote_total=Decimal("10000"),
        )
        self.assertIn("Acme Co", body)
        self.assertIn("50% at kickoff", body)
        self.assertIn("50% upon final delivery", body)
        self.assertIn("$200/hr", body)
        self.assertIn("7 business days", body)
        self.assertIn("2 weeks", body)
        self.assertIn("until invoices are paid in full", body)

    def test_project_large_tier_uses_three_milestones(self):
        body = build_terms_body(
            "project",
            client_name="Big Co",
            quote_total=Decimal("30000"),
        )
        self.assertIn("30% at kickoff", body)
        self.assertIn("40% at system rollout", body)

    def test_retainer_excludes_kickoff_split(self):
        body = build_terms_body("retainer", client_name="Client")
        self.assertIn("monthly retainer", body.lower())
        self.assertIn("do not roll over", body.lower())
        self.assertNotIn("50% at kickoff", body)

    def test_hourly_excludes_kickoff_split(self):
        body = build_terms_body("hourly", client_name="Client")
        self.assertIn("time and materials", body.lower())
        self.assertNotIn("50% at kickoff", body)

    def test_hybrid_mentions_retainer_and_add_ons(self):
        body = build_terms_body("hybrid", client_name="Client")
        self.assertIn("retainer", body.lower())
        self.assertIn("add-on", body.lower())
        self.assertNotIn("50% at kickoff", body)


class MergeSectionsBillingTermsTests(SimpleTestCase):
    def test_merge_overrides_llm_terms_when_billing_model_set(self):
        llm_terms = {
            "terms": {
                "body": (
                    "Payment will be split 50% at kickoff and 50% upon final delivery."
                ),
            },
        }
        answers = {"billing_model": "retainer"}
        merged = _merge_sections_with_answers(
            llm_terms,
            answers,
            client_name="Wolf River Brewing Co.",
            contact_name="Alex",
        )
        terms_body = merged["terms"]["body"]
        self.assertIn("monthly retainer", terms_body.lower())
        self.assertNotIn("50% at kickoff", terms_body)

    def test_merge_project_terms_keep_deterministic_payment(self):
        llm_terms = {
            "terms": {"body": "Generic LLM terms without milestones."},
        }
        answers = {"billing_model": "project"}
        merged = _merge_sections_with_answers(
            llm_terms,
            answers,
            client_name="Acme",
            contact_name="Jane",
            quote_total=Decimal("9000"),
        )
        terms_body = merged["terms"]["body"]
        self.assertIn("50% at kickoff", terms_body)
        self.assertIn("$200/hr", terms_body)
