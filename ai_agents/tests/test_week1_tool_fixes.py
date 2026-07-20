"""
Week 1 tool fix verification — Monday completion tests.

Covers:
  - create_quote with omitted/None line_items (Thursday Test 30 fix)
  - get_inventory_product_details parent stock via product.quantity (Test 31 fix)
  - client_approve_proposal approvals capability (N-1 extension)

Run:
    python manage.py test ai_agents.tests.test_week1_tool_fixes --keepdb -v2
"""

from django.test import TestCase

from ai_agents.tools._scope import reset_acting_user, set_acting_user
from ai_agents.tools.client_write_tools import ClientApproveProposalTool
from ai_agents.tools.inventory_tools import GetInventoryProductDetailsTool
from ai_agents.tools.quote_tools import CreateQuoteTool, DeleteQuoteTool
from client.models import ClientMembership, ClientProfile, ClientTeamRoleChoices
from inventory.models import InventoryLocation, Location, Product
from project.constants import ProjectProposalStatusChoices
from project.models import ProjectProposal
from quoting.models import Quote
from user.constants import UserRoleChoices
from user.models import User

_counter = 0


def _uid():
    global _counter
    _counter += 1
    return _counter


def _make_client_user(name="Client"):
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
    ClientMembership.objects.get(user=user, client=profile)
    return user


def _make_staff(name="PM"):
    uid = _uid()
    return User.objects.create_user(
        email=f"{name.lower()}_{uid}@example.com",
        username=f"staff_{uid}",
        name=name,
        password="Password123",
        role=UserRoleChoices.PROJECT_MANAGER,
    )


class CreateQuoteLineItemsFixTests(TestCase):
    """Thursday Test 30 — create_quote must not crash when line_items is omitted or None."""

    def setUp(self):
        self.staff = _make_staff()
        self.client_user = _make_client_user()

    def _cleanup_quote(self, quote_id):
        if quote_id:
            DeleteQuoteTool()._run(quote_id=quote_id)

    def test_create_quote_with_line_items_none(self):
        token = set_acting_user(self.staff)
        quote_id = None
        try:
            result = CreateQuoteTool()._run(
                client_id=self.client_user.id,
                title="Monday Verify — line_items None",
                line_items=None,
                service_lines=None,
            )
            self.assertNotIn("error", result, result)
            quote_id = result.get("quote_id") or result.get("id")
            self.assertTrue(quote_id)
            quote = Quote.objects.get(pk=quote_id)
            self.assertEqual(quote.line_items.count(), 0)
        finally:
            reset_acting_user(token)
            self._cleanup_quote(quote_id)

    def test_create_quote_without_line_items_key(self):
        token = set_acting_user(self.staff)
        quote_id = None
        try:
            result = CreateQuoteTool()._run(
                client_id=self.client_user.id,
                title="Monday Verify — no line_items key",
            )
            self.assertNotIn("error", result, result)
            quote_id = result.get("quote_id") or result.get("id")
            self.assertTrue(quote_id)
        finally:
            reset_acting_user(token)
            self._cleanup_quote(quote_id)


class InventoryStockCountFixTests(TestCase):
    """Thursday Test 31 — parent product stock must use product.quantity, not empty parent locations."""

    def setUp(self):
        self.staff = _make_staff()
        self.location = Location.objects.create(name=f"WH-{_uid()}")

    def test_parent_product_total_quantity_matches_product_quantity(self):
        parent = Product.objects.create(name=f"Parent Tee {_uid()}", is_active=True)
        variant = Product.objects.create(
            name=f"Variant {_uid()}",
            parent=parent,
            is_active=True,
        )
        InventoryLocation.objects.create(
            product=variant,
            location=self.location,
            quantity=120,
        )
        InventoryLocation.objects.create(
            product=variant,
            location=self.location,
            quantity=154,
        )
        expected_qty = parent.quantity
        self.assertEqual(expected_qty, 274)

        token = set_acting_user(self.staff)
        try:
            result = GetInventoryProductDetailsTool()._run(product_id=parent.id)
        finally:
            reset_acting_user(token)

        self.assertNotIn("error", result, result)
        self.assertEqual(
            result.get("total_quantity"),
            expected_qty,
            f"tool={result.get('total_quantity')} db={expected_qty}",
        )


class ClientApproveProposalCapabilityTests(TestCase):
    """N-1 extension — client_approve_proposal must use valid approvals capability."""

    def setUp(self):
        self.client_user = _make_client_user()
        self.proposal = ProjectProposal.objects.create(
            client=self.client_user,
            title="Monday Verify Proposal",
            status=ProjectProposalStatusChoices.SENT,
        )

    def test_owner_can_approve_own_proposal(self):
        token = set_acting_user(self.client_user)
        try:
            result = ClientApproveProposalTool()._run(proposal_id=self.proposal.id)
            self.assertTrue(result.get("success"), result)
            self.proposal.refresh_from_db()
            self.assertEqual(self.proposal.status, ProjectProposalStatusChoices.APPROVED)
        finally:
            reset_acting_user(token)
