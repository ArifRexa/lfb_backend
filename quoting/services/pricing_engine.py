"""
Pricing Engine for LFB Scout Quoting.

This service:
1. Looks up vendor costs from product catalog or manual entry
2. Determines baseline cost (lowest commercially available)
3. Applies the correct markup rule based on product category
4. Calculates shipping markup
5. Assembles the full quote with totals

IMPORTANT PRICING POLICY (from Andy):
- Markup is calculated off the LOWEST COMMERCIALLY AVAILABLE PRICE,
  not LFB's actual vendor cost. LFB often gets discounted rates from
  vendors like S&S, but the client-facing price should reflect the
  publicly available baseline.
- The baseline source is blankstyle.com or equivalent public catalog.
- If no baseline is available, fall back to vendor cost as baseline.

MARGIN RULES:
- Standard apparel:  flat $4.00/unit on baseline cost
- Scrubs:            40% margin on vendor cost
- Tagging:           $1.00/unit flat
- Shipping:          15% of actual cost + $2.00 flat
"""

import logging
from app.utils import as_money
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from django.db import transaction, models

from inventory.models import Product
from purchase_order.models import Vendor, VendorService, VendorServicePricing

logger = logging.getLogger(__name__)


# Default markup rules — used if no PricingRule exists in DB for a category.
# These match Andy's stated rules exactly.
DEFAULT_MARKUP_RULES = {
    "apparel": {
        "method": "flat_per_unit",
        "value": Decimal("4.00"),
        "use_baseline": True,
        "description": "Standard apparel: $4.00/unit on lowest commercially available price",
    },
    "scrubs": {
        "method": "percentage",
        "value": Decimal("0.40"),
        "use_baseline": False,  # scrubs use vendor cost, not baseline
        "description": "Scrubs: 40% margin on vendor cost",
    },
    "tagging": {
        "method": "flat_per_unit",
        "value": Decimal("1.00"),
        "use_baseline": True,
        "description": "Tagging: $1.00/unit",
    },
}

DEFAULT_SHIPPING_MARKUP = {
    "percentage": Decimal("0.15"),
    "flat_fee": Decimal("2.00"),
}


class PricingEngine:
    """
    Stateless pricing calculator.

    Usage:
        engine = PricingEngine()

        # Price a single product
        result = engine.calculate_unit_price(
            category="apparel",
            vendor_unit_cost=Decimal("3.50"),
            baseline_unit_cost=Decimal("5.99"),
        )
        # result = {"client_unit_price": Decimal("9.99"), "markup_method": "flat_per_unit", ...}

        # Price shipping
        client_shipping = engine.calculate_shipping_markup(actual_cost=Decimal("50.00"))
        # client_shipping = Decimal("59.50")
    """

    def __init__(self):
        self._rules_cache = None
        self._shipping_rule_cache = None

    def _load_rules(self):
        """Load PricingRule records from DB, fall back to defaults."""
        if self._rules_cache is not None:
            return self._rules_cache

        try:
            from quoting.models import PricingRule
            db_rules = {
                r.category: {
                    "method": r.markup_method,
                    "value": r.markup_value,
                    "use_baseline": r.use_baseline_cost,
                    "description": r.description,
                }
                for r in PricingRule.objects.filter(is_active=True)
            }
            self._rules_cache = {**DEFAULT_MARKUP_RULES, **db_rules}
        except Exception:
            self._rules_cache = DEFAULT_MARKUP_RULES

        return self._rules_cache

    def _load_shipping_rule(self):
        """Load ShippingMarkupRule from DB, fall back to default."""
        if self._shipping_rule_cache is not None:
            return self._shipping_rule_cache

        try:
            from quoting.models import ShippingMarkupRule
            rule = ShippingMarkupRule.objects.filter(is_active=True).first()
            if rule:
                self._shipping_rule_cache = {
                    "percentage": rule.percentage_markup,
                    "flat_fee": rule.flat_fee,
                }
            else:
                self._shipping_rule_cache = DEFAULT_SHIPPING_MARKUP
        except Exception:
            self._shipping_rule_cache = DEFAULT_SHIPPING_MARKUP

        return self._shipping_rule_cache

    def get_rule_for_category(self, category: str) -> dict:
        """
        Get the markup rule for a product category.
        Falls back to 'apparel' if no rule exists for the category.
        """
        rules = self._load_rules()
        rule = rules.get(category.lower())
        if not rule:
            logger.warning(
                f"No pricing rule for category '{category}', falling back to 'apparel'"
            )
            rule = rules.get("apparel", DEFAULT_MARKUP_RULES["apparel"])
        return rule

    def calculate_unit_price(
        self,
        category: str,
        vendor_unit_cost: Decimal,
        baseline_unit_cost: Optional[Decimal] = None,
    ) -> dict:
        """
        Calculate the client-facing unit price for a product.

        Args:
            category: Product category (apparel, scrubs, tagging, etc.)
            vendor_unit_cost: What LFB actually pays the vendor
            baseline_unit_cost: Lowest commercially available price.
                               If None, falls back to vendor_unit_cost.

        Returns:
            dict with client_unit_price, markup_method, markup_value,
            cost_basis, margin_amount, margin_percent
        """
        rule = self.get_rule_for_category(category)

        # Determine cost basis
        if rule["use_baseline"] and baseline_unit_cost:
            cost_basis = baseline_unit_cost
        else:
            cost_basis = vendor_unit_cost

        # Apply markup
        method = rule["method"]
        value = rule["value"]

        if method == "flat_per_unit":
            client_price = cost_basis + value
        elif method == "percentage":
            client_price = as_money(cost_basis * (1 + value))
        elif method == "fixed_price":
            client_price = value
        else:
            logger.error(f"Unknown markup method: {method}")
            client_price = cost_basis

        margin_amount = client_price - vendor_unit_cost
        margin_percent = (
            (margin_amount / vendor_unit_cost * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if vendor_unit_cost > 0
            else Decimal("0.00")
        )

        return {
            "client_unit_price": client_price,
            "markup_method": method,
            "markup_value": value,
            "cost_basis": cost_basis,
            "vendor_unit_cost": vendor_unit_cost,
            "baseline_unit_cost": baseline_unit_cost or vendor_unit_cost,
            "margin_amount": margin_amount,
            "margin_percent": margin_percent,
        }

    def calculate_shipping_markup(self, actual_cost: Decimal) -> dict:
        """
        Apply shipping markup rule.

        Default rule: 15% + $2.00 flat
        $50 actual → $50 * 1.15 + $2.00 = $59.50

        Returns:
            dict with client_shipping, actual_cost, markup_amount
        """
        rule = self._load_shipping_rule()
        client_shipping = as_money(
            actual_cost * (1 + rule["percentage"]) + rule["flat_fee"]
        )

        return {
            "client_shipping": client_shipping,
            "actual_cost": actual_cost,
            "markup_amount": client_shipping - actual_cost,
            "percentage": rule["percentage"],
            "flat_fee": rule["flat_fee"],
        }

    def price_product_from_catalog(
        self,
        product: Product,
        quantity: int = 1,
        client=None,
        project=None,
    ) -> dict:
        """
        Look up a product in the catalog and return full pricing.

        Uses Product.unit_price as market baseline for cash clients and
        Product.unit_cost for pro bono / barter (see markup_basis).
        """
        from quoting.services.markup_basis import (
            resolve_product_markup_base,
            uses_vendor_cost_basis,
        )

        vendor_cost = product.unit_cost or Decimal("0.00")
        category = product.category or "apparel"
        rules = self._load_rules()
        rule = (
            rules.get(category)
            or rules.get("apparel")
            or DEFAULT_MARKUP_RULES["apparel"]
        )
        use_baseline = rule.get("use_baseline", True)
        markup_base = (
            resolve_product_markup_base(
                product,
                client=client,
                project=project,
                use_baseline=use_baseline,
            )
            or vendor_cost
        )

        if uses_vendor_cost_basis(client, project, use_baseline=use_baseline):
            pricing = self.calculate_unit_price(
                category=category,
                vendor_unit_cost=markup_base,
                baseline_unit_cost=None,
            )
        else:
            pricing = self.calculate_unit_price(
                category=category,
                vendor_unit_cost=vendor_cost,
                baseline_unit_cost=markup_base,
            )

        pricing["quantity"] = quantity
        pricing["line_total"] = as_money(pricing["client_unit_price"] * quantity)
        pricing["product_id"] = product.pk
        pricing["product_name"] = product.name
        pricing["sku"] = product.sku
        pricing["markup_base"] = markup_base

        return pricing

    def get_vendor_service_rate(
        self,
        vendor_service: VendorService,
        quantity: int,
    ) -> Optional[Decimal]:
        """
        Look up the tiered price for a vendor service at a given quantity.

        Uses VendorServicePricing tiers: finds the tier where
        min_qty <= quantity <= max_qty.
        """
        pricing = (
            VendorServicePricing.objects.filter(service=vendor_service)
            .filter(
                models.Q(min_qty__isnull=True) | models.Q(min_qty__lte=quantity),
                models.Q(max_qty__isnull=True) | models.Q(max_qty__gte=quantity),
            )
            .order_by("-min_qty")  # most specific tier first
            .first()
        )

        if pricing:
            return pricing.price
        return None


class QuoteBuilder:
    """
    High-level service for building a complete quote.

    Usage:
        builder = QuoteBuilder(client=client_user, prepared_by=jana)
        builder.add_product_line(product=product, quantity=500)
        builder.add_service_line(vendor_service=screen_print_service, quantity=500)
        builder.set_shipping(actual_cost=Decimal("85.00"))
        quote = builder.finalize()
    """

    def __init__(self, client, prepared_by=None, project=None, title=""):
        self.client = client
        self.prepared_by = prepared_by
        self.project = project
        self.title = title
        self.engine = PricingEngine()
        self._product_lines = []
        self._service_lines = []
        self._shipping_actual = Decimal("0.00")

    def add_product_line(
        self,
        product: Optional[Product] = None,
        description: str = "",
        quantity: int = 1,
        vendor_unit_cost: Optional[Decimal] = None,
        baseline_unit_cost: Optional[Decimal] = None,
        category: str = "apparel",
        sku: str = "",
        color: str = "",
        size: str = "",
        vendor: Optional[Vendor] = None,
        override_price: Optional[Decimal] = None,
    ):
        """Add a product line item to the quote."""
        from quoting.services.markup_basis import (
            resolve_product_markup_base,
            uses_vendor_cost_basis,
        )

        if product:
            v_cost = vendor_unit_cost or product.unit_cost or Decimal("0.00")
            cat = category or product.category or "apparel"
            rules = self.engine._load_rules()
            rule = rules.get(cat) or rules.get("apparel") or {}
            use_baseline = rule.get("use_baseline", True)
            resolved = resolve_product_markup_base(
                product,
                client=self.client,
                project=self.project,
                use_baseline=use_baseline,
            )
            if baseline_unit_cost is not None:
                b_cost = baseline_unit_cost
            elif uses_vendor_cost_basis(
                self.client, self.project, use_baseline=use_baseline
            ):
                b_cost = None  # force vendor_unit_cost path in engine
                v_cost = resolved or v_cost
            else:
                b_cost = resolved or v_cost
            desc = description or product.name
            sku_val = sku or product.sku
            vnd = vendor or product.supplier
        else:
            v_cost = vendor_unit_cost or Decimal("0.00")
            b_cost = baseline_unit_cost or v_cost
            cat = category
            desc = description
            sku_val = sku
            vnd = vendor

        if override_price is not None:
            pricing_result = {
                "client_unit_price": override_price,
                "markup_method": "fixed_price",
                "markup_value": override_price,
            }
            is_override = True
        else:
            pricing_result = self.engine.calculate_unit_price(
                category=cat,
                vendor_unit_cost=v_cost,
                baseline_unit_cost=b_cost,
            )
            is_override = False

        self._product_lines.append({
            "product": product,
            "vendor": vnd,
            "description": desc,
            "sku": sku_val,
            "color": color,
            "size": size,
            "category": cat,
            "quantity": quantity,
            "vendor_unit_cost": v_cost,
            "baseline_unit_cost": b_cost,
            "markup_method": pricing_result["markup_method"],
            "markup_value": pricing_result["markup_value"],
            "client_unit_price": pricing_result["client_unit_price"],
            "is_price_override": is_override,
        })

    def add_service_line(
        self,
        vendor_service: Optional[VendorService] = None,
        description: str = "",
        quantity: int = 1,
        vendor_rate: Optional[Decimal] = None,
        markup_method: str = "percentage",
        markup_value: Decimal = Decimal("0.40"),
    ):
        """Add a service line (screen printing, tagging, etc.)."""
        if vendor_service and vendor_rate is None:
            vendor_rate = self.engine.get_vendor_service_rate(vendor_service, quantity)
        vendor_rate = vendor_rate or Decimal("0.00")

        self._service_lines.append({
            "vendor_service": vendor_service,
            "description": description or (vendor_service.name if vendor_service else ""),
            "quantity": quantity,
            "vendor_rate": vendor_rate,
            "markup_method": markup_method,
            "markup_value": markup_value,
        })

    def set_shipping(self, actual_cost: Decimal):
        """Set the actual shipping cost (markup will be applied automatically)."""
        self._shipping_actual = actual_cost

    @transaction.atomic
    def finalize(self, status="draft") -> "Quote":
        """
        Build and save the Quote with all line items.
        Returns the saved Quote instance.
        """
        from quoting.models import (
            Quote,
            QuoteLineItem,
            QuoteServiceLine,
            QuoteStatusChoices,
        )

        # Calculate shipping
        shipping_result = self.engine.calculate_shipping_markup(self._shipping_actual)

        quote = Quote.objects.create(
            client=self.client,
            prepared_by=self.prepared_by,
            project=self.project,
            title=self.title,
            status=status,
            shipping_cost=self._shipping_actual,
            shipping_estimate=shipping_result["client_shipping"],
        )

        # Create product line items
        for line in self._product_lines:
            QuoteLineItem.objects.create(
                quote=quote,
                product=line["product"],
                vendor=line["vendor"],
                description=line["description"],
                sku=line["sku"],
                color=line["color"],
                size=line["size"],
                category=line["category"],
                quantity=line["quantity"],
                vendor_unit_cost=line["vendor_unit_cost"],
                baseline_unit_cost=line["baseline_unit_cost"],
                markup_method=line["markup_method"],
                markup_value=line["markup_value"],
                client_unit_price=line["client_unit_price"],
                is_price_override=line["is_price_override"],
            )

        # Create service line items
        for line in self._service_lines:
            QuoteServiceLine.objects.create(
                quote=quote,
                vendor_service=line["vendor_service"],
                description=line["description"],
                quantity=line["quantity"],
                vendor_rate=line["vendor_rate"],
                markup_method=line["markup_method"],
                markup_value=line["markup_value"],
            )

        # Recalculate totals
        quote.recalculate_totals()

        return quote


class QuoteConverter:
    """
    Converts an approved Quote into client.Order + purchase_order.Order records.

    This closes the loop: Quote → Order → PO → Fulfillment → Invoice.
    """

    @staticmethod
    @transaction.atomic
    def convert_to_order(quote) -> dict:
        """
        Convert a quote to a client Order and corresponding PO(s).
        Saves both product line items and vendor service lines.

        Returns dict with created order and PO references.
        """
        from client.models import Order as ClientOrder, OrderItem as ClientOrderItem
        from purchase_order.models import Order as PurchaseOrder, OrderItem as POItem, OrderVendorService
        from quoting.models import Proposal, QuoteStatusChoices
        from django.utils import timezone

        if quote.status != QuoteStatusChoices.APPROVED:
            raise ValueError(
                f"Cannot convert quote {quote.code}: status is '{quote.status}', must be 'approved'"
            )

        # Orders require a project — auto-create one when the quote has none
        # (common when quote was built without selecting a project, then approved).
        if not quote.project_id:
            from quoting.services.fanout import ProposalApprovalFanOut

            ProposalApprovalFanOut.ensure_project_for_quote(quote)

        # Create client order
        client_order = ClientOrder.objects.create(
            client=quote.client,
            project=quote.project,
            ship_to_address=quote.ship_to_address,
            status="confirmed",
        )

        proposal = None
        try:
            proposal = quote.proposal
        except Proposal.DoesNotExist:
            proposal = None

        approved_line_ids = (
            proposal.approved_line_item_ids
            if proposal and proposal.approved_line_item_ids is not None
            else None
        )
        approved_service_ids = (
            proposal.approved_service_line_ids
            if proposal and proposal.approved_service_line_ids is not None
            else None
        )

        line_items_qs = quote.line_items.select_related("product", "vendor").all()
        if approved_line_ids is not None:
            line_items_qs = line_items_qs.filter(id__in=approved_line_ids)

        # Create client order items from quote line items
        co_items = []
        for line in line_items_qs:
            unit_cost = line.assembled_cost or Decimal("0.00")
            co_item = ClientOrderItem.objects.create(
                order=client_order,
                product=line.product,
                unit_price=line.client_unit_price,
                quantity=line.quantity,
                color=line.color,
                unit_cost=unit_cost,
            )
            co_items.append((co_item, line))

        # Group line items by vendor for PO creation
        vendor_groups = {}
        for co_item, line in co_items:
            vendor = line.vendor
            if vendor not in vendor_groups:
                vendor_groups[vendor] = []
            vendor_groups[vendor].append((co_item, line))

        purchase_orders = []
        for vendor, items in vendor_groups.items():
            if vendor is None:
                continue
            po = PurchaseOrder.objects.create(
                vendor=vendor,
                sale_order=client_order,
                order_date=timezone.localdate(),
                status="pending",
            )
            for co_item, line in items:
                POItem.objects.create(
                    order=po,
                    product=line.product,
                    unit_cost=line.assembled_cost or Decimal("0.00"),
                    quantity=line.quantity,
                    client=quote.client,
                    client_order_item=co_item,
                    color=line.color,
                )
            purchase_orders.append(po)

        # Create OrderVendorService records from quote service lines
        service_lines = quote.service_lines.select_related("vendor_service").all()
        if approved_service_ids is not None:
            service_lines = service_lines.filter(id__in=approved_service_ids)
        
        if service_lines.exists():
            # Group service lines by vendor
            service_vendor_groups = {}
            for service_line in service_lines:
                vendor = service_line.vendor_service.vendor if service_line.vendor_service else None
                if vendor is None:
                    continue
                if vendor not in service_vendor_groups:
                    service_vendor_groups[vendor] = []
                service_vendor_groups[vendor].append(service_line)
            
            # Create OrderVendorService records for each service line
            for vendor, services in service_vendor_groups.items():
                # Find matching PO for this vendor, or create new one if needed
                po = next((p for p in purchase_orders if p.vendor_id == vendor.id), None)
                if not po:
                    # Create a new PO if one doesn't exist for this service only vendor
                    po = PurchaseOrder.objects.create(
                        vendor=vendor,
                        sale_order=client_order,
                        order_date=timezone.localdate(),
                        status="pending",
                    )
                    purchase_orders.append(po)
                
                for service_line in services:
                    service_amount = as_money(
                        service_line.client_rate * service_line.quantity
                    )
                    OrderVendorService.objects.create(
                        order=po,
                        project=quote.project,
                        vendor_service=service_line.vendor_service,
                        description=service_line.description,
                        rate=service_line.client_rate,
                        quantity=service_line.quantity,
                        amount=service_amount,
                        customer_order=client_order,
                    )

        # Update quote status
        quote.status = QuoteStatusChoices.CONVERTED
        quote.converted_order = client_order
        quote.converted_at = timezone.now()
        quote.save()

        from quoting.models import Proposal
        # mark the proposal as converted
        Proposal.mark_converted_for_quote(quote)

        return {
            "quote": quote,
            "client_order": client_order,
            "purchase_orders": purchase_orders,
        }
