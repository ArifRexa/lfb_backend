"""
Proposal pricing services.

Two strategies:
    merchandise — unit × markup line items (tees, hoodies, promo items)
                  Consumes `quoting.PricingRule` for category margins.
    design_dev  — phase-based flat fees + fee schedule percentages

Both return structured dicts ready to drop into `ProposalVersion.line_items`
(merchandise) or `ProposalVersion.phases` + `fee_schedule` (design/dev).
"""

from .merchandise import price_merchandise
from .design_dev import price_design_dev

__all__ = ["price_merchandise", "price_design_dev"]
