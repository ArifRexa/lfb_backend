"""Tests for product markup-base resolution (unit_price vs unit_cost)."""

from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase

from client.constants import ClientRevenueTypeChoices
from inventory.models import Product
from quoting.models import (
    CostComponentChoices,
    MarginTypeChoices,
    PricingRule,
    Quote,
    QuoteLineItem,
)
from quoting.services.markup_basis import (
    apply_product_cost_to_components,
    resolve_client_revenue_type,
    resolve_product_markup_base,
    uses_vendor_cost_basis,
)
from user.constants import UserRoleChoices
from user.models import User


def _product(**overrides):
    defaults = {
        "unit_cost": Decimal("4.80"),
        "unit_price": Decimal("6.50"),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _client(revenue_type=ClientRevenueTypeChoices.CASH):
    return SimpleNamespace(revenue_type=revenue_type)


def _project(revenue_type=""):
    return SimpleNamespace(revenue_type=revenue_type)


class ResolveClientRevenueTypeTests(TestCase):
    def test_defaults_to_cash(self):
        self.assertEqual(resolve_client_revenue_type(), ClientRevenueTypeChoices.CASH)

    def test_uses_client(self):
        self.assertEqual(
            resolve_client_revenue_type(_client(ClientRevenueTypeChoices.BARTER)),
            ClientRevenueTypeChoices.BARTER,
        )

    def test_project_overrides_client(self):
        self.assertEqual(
            resolve_client_revenue_type(
                _client(ClientRevenueTypeChoices.CASH),
                _project(ClientRevenueTypeChoices.PRO_BONO),
            ),
            ClientRevenueTypeChoices.PRO_BONO,
        )

    def test_blank_project_falls_back_to_client(self):
        self.assertEqual(
            resolve_client_revenue_type(
                _client(ClientRevenueTypeChoices.BARTER),
                _project(""),
            ),
            ClientRevenueTypeChoices.BARTER,
        )


class ResolveProductMarkupBaseTests(TestCase):
    def test_cash_uses_unit_price(self):
        base = resolve_product_markup_base(
            _product(), client=_client(ClientRevenueTypeChoices.CASH)
        )
        self.assertEqual(base, Decimal("6.50"))

    def test_pro_bono_uses_unit_cost(self):
        base = resolve_product_markup_base(
            _product(), client=_client(ClientRevenueTypeChoices.PRO_BONO)
        )
        self.assertEqual(base, Decimal("4.80"))

    def test_barter_uses_unit_cost(self):
        base = resolve_product_markup_base(
            _product(), client=_client(ClientRevenueTypeChoices.BARTER)
        )
        self.assertEqual(base, Decimal("4.80"))

    def test_use_baseline_false_forces_unit_cost(self):
        base = resolve_product_markup_base(
            _product(),
            client=_client(ClientRevenueTypeChoices.CASH),
            use_baseline=False,
        )
        self.assertEqual(base, Decimal("4.80"))

    def test_cash_falls_back_to_unit_cost_when_price_missing(self):
        base = resolve_product_markup_base(
            _product(unit_price=None),
            client=_client(ClientRevenueTypeChoices.CASH),
        )
        self.assertEqual(base, Decimal("4.80"))

    def test_pro_bono_falls_back_to_unit_price_when_cost_missing(self):
        base = resolve_product_markup_base(
            _product(unit_cost=None),
            client=_client(ClientRevenueTypeChoices.PRO_BONO),
        )
        self.assertEqual(base, Decimal("6.50"))

    def test_uses_vendor_cost_basis_helpers(self):
        self.assertFalse(
            uses_vendor_cost_basis(_client(ClientRevenueTypeChoices.CASH))
        )
        self.assertTrue(
            uses_vendor_cost_basis(_client(ClientRevenueTypeChoices.PRO_BONO))
        )


class ApplyProductCostToComponentsTests(TestCase):
    def test_fills_blank_cost_for_shirts(self):
        components = apply_product_cost_to_components(
            {"print_cost": Decimal("3.00")},
            _product(),
            client=_client(),
            cost_components=["blank_cost", "print_cost", "tagging_cost"],
        )
        self.assertEqual(components["blank_cost"], Decimal("6.50"))
        self.assertEqual(components["print_cost"], Decimal("3.00"))

    def test_preserves_explicit_blank_cost(self):
        components = apply_product_cost_to_components(
            {"blank_cost": Decimal("7.00")},
            _product(),
            client=_client(),
            cost_components=["blank_cost"],
        )
        self.assertEqual(components["blank_cost"], Decimal("7.00"))

    def test_fills_item_cost_for_giveaways(self):
        components = apply_product_cost_to_components(
            {},
            _product(),
            client=_client(),
            cost_components=["item_cost"],
        )
        self.assertEqual(components["item_cost"], Decimal("6.50"))

    def test_pro_bono_fills_unit_cost(self):
        components = apply_product_cost_to_components(
            {},
            _product(),
            client=_client(ClientRevenueTypeChoices.PRO_BONO),
            cost_components=["blank_cost"],
        )
        self.assertEqual(components["blank_cost"], Decimal("4.80"))


class QuoteLineItemMarkupHydrationTests(TestCase):
    def setUp(self):
        self.cash_client = User(
            email="cash-markup@example.com",
            username="cash-markup",
            name="Cash Client",
            role=UserRoleChoices.CLIENT,
            revenue_type=ClientRevenueTypeChoices.CASH,
        )
        self.cash_client.set_unusable_password()
        self.cash_client.save()

        self.pro_bono_client = User(
            email="probono-markup@example.com",
            username="probono-markup",
            name="Pro Bono Client",
            role=UserRoleChoices.CLIENT,
            revenue_type=ClientRevenueTypeChoices.PRO_BONO,
        )
        self.pro_bono_client.set_unusable_password()
        self.pro_bono_client.save()

        PricingRule.objects.update_or_create(
            category="shirts",
            defaults={
                "name": "Shirts test rule",
                "cost_components": [
                    CostComponentChoices.BLANK_COST,
                    CostComponentChoices.PRINT_COST,
                    CostComponentChoices.TAGGING_COST,
                ],
                "margin_type": MarginTypeChoices.FIXED_MARGIN,
                "margin_value": Decimal("4.00"),
                "use_baseline_cost": True,
                "is_active": True,
            },
        )

        self.product = Product.objects.create(
            name="CC1717 Test Tee",
            sku="CC1717-TEST",
            category="shirts",
            unit_cost=Decimal("4.80"),
            unit_price=Decimal("6.50"),
        )

    def test_cash_quote_hydrates_blank_from_unit_price(self):
        quote = Quote.objects.create(
            client=self.cash_client,
            title="Cash quote",
        )
        line = QuoteLineItem.objects.create(
            quote=quote,
            product=self.product,
            description=self.product.name,
            category="shirts",
            quantity=10,
            print_cost=Decimal("2.00"),
            tagging_cost=Decimal("1.00"),
        )
        self.assertEqual(line.blank_cost, Decimal("6.50"))
        # 6.50 + 2 + 1 + 4 = 13.50
        self.assertEqual(line.client_unit_price, Decimal("13.5"))

    def test_pro_bono_quote_hydrates_blank_from_unit_cost(self):
        quote = Quote.objects.create(
            client=self.pro_bono_client,
            title="Pro bono quote",
        )
        line = QuoteLineItem.objects.create(
            quote=quote,
            product=self.product,
            description=self.product.name,
            category="shirts",
            quantity=10,
            print_cost=Decimal("2.00"),
            tagging_cost=Decimal("1.00"),
        )
        self.assertEqual(line.blank_cost, Decimal("4.80"))
        # 4.80 + 2 + 1 + 4 = 11.80
        self.assertEqual(line.client_unit_price, Decimal("11.8"))

    def test_explicit_blank_cost_not_overwritten(self):
        quote = Quote.objects.create(
            client=self.cash_client,
            title="Override quote",
        )
        line = QuoteLineItem.objects.create(
            quote=quote,
            product=self.product,
            description=self.product.name,
            category="shirts",
            quantity=1,
            blank_cost=Decimal("9.00"),
            print_cost=Decimal("0"),
            tagging_cost=Decimal("0"),
        )
        self.assertEqual(line.blank_cost, Decimal("9.00"))
