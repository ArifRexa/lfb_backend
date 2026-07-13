"""
Tenant isolation regression tests for client-facing Bravo tools.

Covers Week 1 findings N-1 through N-3:
  - scope_queryset_for_user fail-closed filtering
  - client_must / require_capability gates
  - client_owns object-level checks
  - CLIENT agent routing allowlist
  - get_proposal_details quoting-fallback ownership (N-2)

Run:
    python manage.py test ai_agents.tests.test_portal_scoping -v2
"""

from django.test import TestCase

from ai_agents.agents.supervisor_agent import AGENT_REGISTRY, get_registry_for_user
from ai_agents.tools._scope import (
    client_must,
    client_owns,
    require_capability,
    reset_acting_user,
    scope_queryset_for_user,
    set_acting_user,
)
from ai_agents.tools.client_write_tools import ClientApproveQuoteTool
from ai_agents.tools.proposal_tools import GetProposalDetailsTool
from client.models import ClientMembership, ClientProfile, ClientTeamRoleChoices
from project.models import Project
from quoting.models import Proposal as QuotingProposal
from quoting.models import Quote, QuoteStatusChoices
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_client_user(name="Client", *, approvals=True):
    uid = _uid()
    user = User.objects.create_user(
        email=f"{name.lower()}_{uid}@example.com",
        username=f"client_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.CLIENT,
    )
    profile = ClientProfile.objects.create(
        user=user,
        company_name=f"{name} Co",
        email=user.email,
    )
    membership = ClientMembership.objects.get(user=user, client=profile)
    if not approvals:
        membership.permissions = {"approvals": False}
        membership.save(update_fields=["permissions"])
    return user, profile


def _make_staff(name="PM"):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}_{uid}@example.com",
        username=f"staff_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.PROJECT_MANAGER,
    )


class ScopeQuerysetTests(TestCase):
    def setUp(self):
        self.client_a, _ = _make_client_user("Alice")
        self.client_b, _ = _make_client_user("Bob")
        self.staff = _make_staff()
        self.project_a = Project.objects.create(name="Alice Project", client=self.client_a)
        self.project_b = Project.objects.create(name="Bob Project", client=self.client_b)

    def test_client_sees_only_own_projects(self):
        token = set_acting_user(self.client_a)
        try:
            qs = scope_queryset_for_user(Project.objects.all(), client_path="client")
            ids = set(qs.values_list("id", flat=True))
            self.assertEqual(ids, {self.project_a.id})
        finally:
            reset_acting_user(token)

    def test_staff_sees_all_projects(self):
        token = set_acting_user(self.staff)
        try:
            qs = scope_queryset_for_user(Project.objects.all(), client_path="client")
            ids = set(qs.values_list("id", flat=True))
            self.assertIn(self.project_a.id, ids)
            self.assertIn(self.project_b.id, ids)
        finally:
            reset_acting_user(token)

    def test_fail_closed_on_missing_client_path(self):
        token = set_acting_user(self.client_a)
        try:
            qs = scope_queryset_for_user(Project.objects.all(), client_path=None)
            self.assertEqual(qs.count(), 0)
        finally:
            reset_acting_user(token)


class ClientMustTests(TestCase):
    def test_blocks_client_writes(self):
        client_user, _ = _make_client_user()
        self.assertIsNotNone(client_must(client_user))

    def test_allows_staff_writes(self):
        staff = _make_staff()
        self.assertIsNone(client_must(staff))


class RequireCapabilityTests(TestCase):
    def test_unknown_capability_denied(self):
        client_user, _ = _make_client_user()
        token = set_acting_user(client_user)
        try:
            denied = require_capability("not_a_real_capability")
            self.assertIsNotNone(denied)
            self.assertIn("error", denied)
        finally:
            reset_acting_user(token)

    def test_owner_with_approvals_allowed(self):
        client_user, _ = _make_client_user(approvals=True)
        token = set_acting_user(client_user)
        try:
            self.assertIsNone(require_capability("approvals"))
        finally:
            reset_acting_user(token)

    def test_viewer_without_approvals_denied(self):
        client_user, profile = _make_client_user()
        membership = ClientMembership.objects.get(user=client_user, client=profile)
        membership.role = ClientTeamRoleChoices.VIEWER
        membership.permissions = {}
        membership.save()
        token = set_acting_user(client_user)
        try:
            denied = require_capability("approvals")
            self.assertIsNotNone(denied)
        finally:
            reset_acting_user(token)


class ClientOwnsTests(TestCase):
    def setUp(self):
        self.client_a, _ = _make_client_user("Alice")
        self.client_b, _ = _make_client_user("Bob")
        self.project_a = Project.objects.create(name="Alice Project", client=self.client_a)
        self.project_b = Project.objects.create(name="Bob Project", client=self.client_b)

    def test_client_owns_own_project(self):
        token = set_acting_user(self.client_a)
        try:
            self.assertIsNone(client_owns(self.project_a, client_path="client"))
        finally:
            reset_acting_user(token)

    def test_client_denied_other_tenant_project(self):
        token = set_acting_user(self.client_a)
        try:
            denied = client_owns(self.project_b, client_path="client")
            self.assertIsNotNone(denied)
            self.assertIn("isn't yours", denied)
        finally:
            reset_acting_user(token)


class AgentRoutingTests(TestCase):
    def test_client_registry_only_allows_client_agents(self):
        client_user, _ = _make_client_user()
        registry = get_registry_for_user(client_user)
        self.assertTrue(registry)
        for name, meta in registry.items():
            self.assertTrue(meta.get("allowed_for_clients"), name)
        internal = [
            n for n in AGENT_REGISTRY if not AGENT_REGISTRY[n].get("allowed_for_clients")
        ]
        for name in internal:
            self.assertNotIn(name, registry)

    def test_staff_gets_full_registry(self):
        staff = _make_staff()
        self.assertEqual(len(get_registry_for_user(staff)), len(AGENT_REGISTRY))


class ClientApproveQuoteCapabilityTests(TestCase):
    """N-1 regression: approval tools must use valid 'approvals' capability."""

    def setUp(self):
        self.client_user, _ = _make_client_user(approvals=True)
        self.other_client, _ = _make_client_user("Other")
        self.quote = Quote.objects.create(
            client=self.client_user,
            title="Test Quote",
            status=QuoteStatusChoices.SENT,
        )

    def test_owner_can_approve_own_quote(self):
        token = set_acting_user(self.client_user)
        try:
            result = ClientApproveQuoteTool()._run(quote_id=self.quote.id)
            self.assertTrue(result.get("success"))
            self.quote.refresh_from_db()
            self.assertEqual(self.quote.status, QuoteStatusChoices.APPROVED)
        finally:
            reset_acting_user(token)


class ProposalQuotingFallbackOwnershipTests(TestCase):
    """N-2 regression: quoting.Proposal fallback must enforce ownership."""

    def setUp(self):
        self.client_a, _ = _make_client_user("Alice")
        self.client_b, _ = _make_client_user("Bob")
        self.quote_b = Quote.objects.create(
            client=self.client_b,
            title="Bob Quote",
            code="QT-OWNERSHIP-TEST",
            status=QuoteStatusChoices.SENT,
        )
        self.proposal_b = QuotingProposal.objects.create(
            quote=self.quote_b,
            client_email="bob@example.com",
        )

    def test_client_cannot_read_other_tenant_quoting_proposal_by_code(self):
        token = set_acting_user(self.client_a)
        try:
            result = GetProposalDetailsTool()._run(
                proposal_identifier=self.quote_b.code,
                include_versions=False,
            )
            self.assertIn("error", result)
            self.assertNotIn("client_name", result)
        finally:
            reset_acting_user(token)

    def test_client_can_read_own_quoting_proposal_by_code(self):
        token = set_acting_user(self.client_b)
        try:
            result = GetProposalDetailsTool()._run(
                proposal_identifier=self.quote_b.code,
                include_versions=False,
            )
            self.assertNotIn("error", result)
            self.assertEqual(result.get("client_id"), self.client_b.id)
        finally:
            reset_acting_user(token)
