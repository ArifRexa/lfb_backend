"""
Merchandise proposal pricing.

Uses `quoting.PricingRule.calculate_unit_price()` per line — the canonical LFB
pricing formula — and assembles a structured payload for `ProposalVersion.line_items`.

Input shape (per line)::

    {
        "category": "shirts",       # must match an active PricingRule.category
        "product": "Gildan 5000 T-shirt",
        "source": "Blankstyle",     # reference price source (display-only)
        "quantity": 200,
        "components": {             # keys match CostComponentChoices
            "blank_cost": 4.18,
            "print_cost": 3.25,
            "tagging_cost": 1.00,
        },
        # optional: only for price_range margin rules
        "range_price": 12.50,
    }
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from quoting.models import PricingRule, ShippingMarkupRule


_THREE_PLACES = Decimal("0.001")


def _as_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_THREE_PLACES, rounding=ROUND_HALF_UP)


def price_line(
    line: dict,
    client=None,
    project=None,
) -> dict:
    """Price one merchandise line using the PricingRule for its category."""
    from inventory.models import Product
    from quoting.services.markup_basis import apply_product_cost_to_components

    category = line.get("category")
    if not category:
        raise ValueError("line.category is required for merchandise pricing")
    try:
        rule = PricingRule.objects.get(category=category, is_active=True)
    except PricingRule.DoesNotExist as exc:
        raise ValueError(
            f"No active PricingRule for category '{category}'. "
            f"Seed one via Django admin or a data migration."
        ) from exc

    quantity = int(line.get("quantity") or 0)
    components = {k: _as_decimal(v) for k, v in (line.get("components") or {}).items()}
    range_price = line.get("range_price")

    product = line.get("product_obj")
    product_id = line.get("product_id")
    if product is None and product_id:
        product = Product.objects.filter(pk=product_id).first()

    line_client = line.get("client") or client
    line_project = line.get("project") or project
    if product is not None:
        components = apply_product_cost_to_components(
            components,
            product,
            client=line_client,
            project=line_project,
            cost_components=rule.cost_components,
            use_baseline=rule.use_baseline_cost,
        )

    unit_price = rule.calculate_unit_price(
        component_costs=components,
        range_price=_as_decimal(range_price) if range_price is not None else None,
    )
    line_total = _quantize(unit_price * quantity)

    return {
        "category": category,
        "product": line.get("product") or category,
        "source": line.get("source", ""),
        "quantity": quantity,
        "components": {k: str(v) for k, v in components.items()},
        "unit_price": str(unit_price),
        "line_total": str(line_total),
        "margin_type": rule.margin_type,
        "margin_value": str(rule.margin_value),
        "formula_display": rule.formula_display,
    }


def price_merchandise(
    lines: list[dict],
    shipping_actual_cost: Decimal | float | str | None = None,
    one_time_fees: list[dict] | None = None,
    labor_hours: Decimal | float | str | None = None,
    labor_rate: Decimal | float | str | None = None,
    client=None,
    project=None,
) -> dict:
    """
    Build a complete merchandise pricing payload.

    `shipping_actual_cost` is LFB's actual shipping cost before markup; the
    active `ShippingMarkupRule` applies the standard 15% + $2.00 flat.

    `one_time_fees` = `[{"name": "Screen Setup", "amount": 50.00}, ...]`.

    Returns a dict shaped for `ProposalVersion.line_items` (the `line_items`
    key) plus totals for display.
    """
    priced_lines = [
        price_line(line, client=client, project=project) for line in lines
    ]
    subtotal = sum((Decimal(li["line_total"]) for li in priced_lines), Decimal("0"))

    # Shipping
    if shipping_actual_cost is not None:
        shipping_cost = _as_decimal(shipping_actual_cost)
        shipping_rule = ShippingMarkupRule.objects.filter(is_active=True).first()
        shipping_total = (
            shipping_rule.calculate(shipping_cost)
            if shipping_rule
            else _quantize(shipping_cost)
        )
    else:
        shipping_total = Decimal("0")

    # One-time fees
    fees = one_time_fees or []
    fees_total = sum(
        (_as_decimal(f.get("amount", 0)) for f in fees), Decimal("0")
    )

    # Labor
    if labor_hours and labor_rate:
        labor_total = _quantize(_as_decimal(labor_hours) * _as_decimal(labor_rate))
    else:
        labor_total = Decimal("0")

    total = _quantize(subtotal + shipping_total + fees_total + labor_total)

    return {
        "line_items": priced_lines,
        "subtotal": str(_quantize(subtotal)),
        "shipping": str(shipping_total),
        "one_time_fees": fees,
        "one_time_fees_total": str(_quantize(fees_total)),
        "labor_hours": str(_as_decimal(labor_hours)) if labor_hours else "0",
        "labor_rate": str(_as_decimal(labor_rate)) if labor_rate else "0",
        "labor": str(labor_total),
        "total": str(total),
    }
