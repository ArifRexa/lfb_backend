"""
Resolve the product cost used as the client markup base.

Policy (LFB pricing moat):
- Standard (cash) clients: markup on Product.unit_price — the open-market /
  Blankstyle-style baseline — not LFB's discounted vendor cost.
- Pro bono / barter clients: markup on Product.unit_cost — actual vendor cost —
  so trade/charity pricing covers cost without harvesting the volume-discount gap.
- PricingRule.use_baseline_cost=False also forces vendor cost (e.g. giveaways).

Product.unit_cost must never appear on client-facing documents.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from client.constants import ClientRevenueTypeChoices

_ZEROISH = (None, "", 0, Decimal("0"), Decimal("0.00"), Decimal("0.000"))


def resolve_client_revenue_type(client=None, project=None) -> str:
    """Prefer project.revenue_type when set; otherwise client.revenue_type."""
    if project is not None:
        project_type = getattr(project, "revenue_type", None) or ""
        if project_type:
            return project_type
    if client is not None:
        return getattr(client, "revenue_type", None) or ClientRevenueTypeChoices.CASH
    return ClientRevenueTypeChoices.CASH


def uses_vendor_cost_basis(
    client=None,
    project=None,
    *,
    use_baseline: bool = True,
) -> bool:
    """True when markup should use unit_cost instead of market unit_price."""
    if not use_baseline:
        return True
    revenue_type = resolve_client_revenue_type(client, project)
    return revenue_type in (
        ClientRevenueTypeChoices.PRO_BONO,
        ClientRevenueTypeChoices.BARTER,
    )


def resolve_product_markup_base(
    product,
    client=None,
    project=None,
    *,
    use_baseline: bool = True,
) -> Optional[Decimal]:
    """
    Return the per-unit product cost that should feed blank_cost / item_cost.

    Standard + baseline: unit_price, falling back to unit_cost if unset.
    Pro bono / barter / use_baseline=False: unit_cost, falling back to unit_price.
    """
    if product is None:
        return None

    unit_cost = getattr(product, "unit_cost", None)
    unit_price = getattr(product, "unit_price", None)

    if uses_vendor_cost_basis(client, project, use_baseline=use_baseline):
        base = unit_cost if unit_cost is not None else unit_price
    else:
        base = unit_price if unit_price is not None else unit_cost

    return base


def product_cost_component_field(cost_components: Optional[list] = None) -> str:
    """Which QuoteLineItem cost field the catalog product price maps into."""
    fields = list(cost_components or [])
    if "item_cost" in fields and "blank_cost" not in fields:
        return "item_cost"
    return "blank_cost"


def apply_product_cost_to_components(
    components: dict,
    product,
    client=None,
    project=None,
    *,
    cost_components: Optional[list] = None,
    use_baseline: bool = True,
) -> dict:
    """
    Copy of components with blank_cost/item_cost filled from product when missing.

    Explicit non-zero component values are preserved (manual override).
    """
    result = dict(components or {})
    base = resolve_product_markup_base(
        product, client=client, project=project, use_baseline=use_baseline
    )
    if base is None:
        return result

    target = product_cost_component_field(cost_components)
    if result.get(target) in _ZEROISH:
        result[target] = base
    return result
